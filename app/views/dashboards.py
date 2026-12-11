"""HTML view routes for the governance dashboard."""

from __future__ import annotations

import asyncio
import os
import time
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import structlog
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.exceptions import ServiceUnavailable

from app.auth.rbac import require_role
from app.integrations import graph_configured, zendesk_configured
from app.permissoes import primeira_pagina
from app.services.aprovacoes import requer_aprovacao
from app.services.metrics_aggregator import MetricsAggregator

if TYPE_CHECKING:
    from app.models.pentest import PentestRun
    from app.models.unidade import DvrUnidade

log = structlog.get_logger(__name__)


def _resumo_gravador_unidade() -> str:
    from app.models.unidade import Unidade

    raw = request.form.get("unidade_id", "").strip()
    unidade = db_get(Unidade, int(raw)) if raw.isdigit() else None
    destino = unidade.caminho if unidade else "sem unidade"
    return f"CFTV: gravador {request.form.get('gravador', '')} → {destino}"


def _resumo_unidade(unidade_id: int | None = None) -> str:
    from app.models.unidade import Unidade

    atual = db_get(Unidade, unidade_id) if unidade_id else None
    if atual and request.form.get("action") == "delete":
        return f"Unidades: excluir {atual.caminho}"
    nome = request.form.get("nome", "").strip()
    return f"Unidades: editar {atual.caminho} (nome: {nome})" if atual else f"Unidades: criar {nome}"


def _resumo_link(link_id: int | None = None) -> str:
    acao = request.form.get("action", "save")
    alvo = request.form.get("name", "").strip() or request.form.get("ip", "").strip() or f"#{link_id}"
    if acao == "delete":
        return f"Links WAN: remover link #{link_id}"
    return f"Links WAN: {'editar' if link_id else 'criar'} {alvo}"


def db_get(model: type, ident: int) -> object | None:
    """``db.session.get`` sem importar ``db`` no topo do módulo."""
    from app.extensions import db

    return db.session.get(model, ident)


_TZ_LOCAL = ZoneInfo("America/Sao_Paulo")

bp = Blueprint("dashboards", __name__, template_folder="../templates")


@bp.context_processor
def _inject_globals() -> dict:
    """Provide app_version and environment when running inside legacy app.py."""
    from flask import current_app

    return {
        "app_version": current_app.config.get("APP_VERSION", "0.0.0"),
        "app_name": current_app.config.get("APP_NAME", "Governança de TI 360"),
        "environment": current_app.config.get("APP_ENVIRONMENT", "production"),
    }


_VALID_PILLAR_IDS = {
    "strategic_alignment",
    "value_delivery",
    "risk_management",
    "resource_management",
    "performance_measure",
}


def _last_data_update(pillars: list[dict]) -> str | None:
    """Return the newest real collection time among pillars, in local time.

    ``computed_at`` is always "now" (the score is recomputed per request), so it
    says nothing about data freshness; ``last_collected`` is the ``_time`` of
    the newest InfluxDB point feeding each pillar.

    Args:
        pillars: Serialized ``PillarScore`` dicts.

    Returns:
        ``"dd/mm/aaaa hh:mm"`` in America/Sao_Paulo, or ``None`` when no pillar
        has live data.
    """
    stamps: list[datetime] = []
    for p in pillars:
        raw = p.get("last_collected")
        if not raw:
            continue
        try:
            stamps.append(datetime.fromisoformat(str(raw).replace("Z", "+00:00")))
        except ValueError:
            log.warning("last_collected_invalido", pillar=p.get("id"), value=raw)
    if not stamps:
        return None
    return max(stamps).astimezone(_TZ_LOCAL).strftime("%d/%m/%Y %H:%M")


def _get_governance() -> dict:
    aggregator = MetricsAggregator()
    governance = asyncio.run(aggregator.calculate_full_score())
    data = governance.model_dump(mode="json")
    data["provider_name"] = aggregator.provider_name
    data["last_data_update"] = _last_data_update(data["pillars"])
    return data


@bp.route("/dashboard")
@login_required
@require_role("admin", "gestor", "visualizador", pagina="visao_geral")
def dashboard_redirect():
    from flask import redirect, url_for

    return redirect(url_for("dashboards.overview"))


@bp.route("/")
@login_required
def overview() -> str | Response:
    """Render governance overview dashboard.

    ``?atualizar=1`` (botão "Atualizar") confere as fontes na hora e volta para
    a página limpa — recarregar depois não força a checagem de novo. Quem não
    vê a Visão Geral (é a página de entrada após o login) vai para a primeira
    página do menu que pode ver.
    """
    from app.services import fontes_status

    if not current_user.pode("visao_geral", "ver", ("admin", "gestor", "visualizador")):
        return redirect(url_for(primeira_pagina(current_user)))

    if request.args.get("atualizar"):
        fontes_status.atualizar_agora()
        return redirect(url_for("dashboards.overview"))

    data = _get_governance()
    return render_template(
        "dashboards/overview.html",
        governance=data,
        fontes=fontes_status.status_fontes(),
        pagina_atualizada=datetime.now(_TZ_LOCAL).strftime("%d/%m/%Y %H:%M:%S"),
    )


@bp.route("/pillars")
@login_required
@require_role("admin", "gestor", "visualizador", pagina="pilares")
def pillars() -> str:
    """Render all pillars detail page."""
    from app.services.plano_melhoria import montar_plano

    data = _get_governance()
    # Ações sem os itens concretos (rápido); os itens ficam na página do pilar.
    planos = {p["id"]: montar_plano(p, com_itens=False) for p in data["pillars"]}
    proxima = {pid: next(iter(acoes), None) for pid, acoes in planos.items()}
    return render_template("dashboards/pillars.html", governance=data, proxima=proxima, planos=planos)


@bp.route("/pilares")
@login_required
def pilares_redirect():
    """Alias em português de /pillars (G-03) — mesma página, mesma rota nomeada."""
    return redirect(url_for("dashboards.pillars"))


@bp.route("/sla")
@login_required
@require_role("admin", "gestor", pagina="sla")
def sla_chamados() -> str:
    """Render painel SLA / Chamados (Zendesk)."""
    from itgov.api.v1.zendesk import get_cached_historico, get_cached_sla_detail

    if not zendesk_configured():
        abort(404)

    data = get_cached_sla_detail()
    return render_template("dashboards/sla_chamados.html", data=data, historico=get_cached_historico())


@bp.route("/zendesk")
@login_required
@require_role("admin", "gestor", pagina="zendesk")
def zendesk_mttr() -> str:
    """Render Zendesk MTTR / suporte dashboard."""
    from itgov.api.v1.zendesk import get_cached_historico, get_cached_mttr_summary, get_cached_volume_by_status

    if not zendesk_configured():
        abort(404)

    mttr = get_cached_mttr_summary()
    volume = get_cached_volume_by_status()

    return render_template(
        "dashboards/zendesk_mttr.html",
        mttr=mttr,
        volume=volume,
        historico=get_cached_historico(),
    )


@bp.route("/governance/devices")
@login_required
@require_role("admin", "gestor", pagina="dispositivos")
def governance_devices() -> str:
    """Render pilar Dispositivos (Governança M365)."""
    from app.config import get_settings
    from itgov.api.v1.governance_devices import get_cached_device_summary

    if not graph_configured():
        abort(404)

    try:
        summary = get_cached_device_summary()
    except RuntimeError:
        abort(503)

    stale_days = get_settings().graph.device_stale_days
    return render_template("dashboards/governance_devices.html", summary=summary, stale_days=stale_days)


@bp.route("/governance/apps")
@login_required
@require_role("admin", "gestor", pagina="aplicativos")
def governance_apps() -> str:
    """Render pilar Aplicativos (Governança M365)."""
    from itgov.api.v1.governance_apps import get_cached_app_summary
    from itgov.services.m365_uso import obter_uso

    if not graph_configured():
        abort(404)

    try:
        summary = get_cached_app_summary()
    except RuntimeError as exc:
        raise ServiceUnavailable() from exc

    return render_template("dashboards/governance_apps.html", summary=summary, uso_apps=obter_uso())


@bp.route("/governance/compliance")
@login_required
@require_role("admin", "gestor", pagina="compliance")
def governance_compliance() -> str:
    """Render pilar Compliance (Secure Score) — Governança M365."""
    from itgov.api.v1.governance_compliance import get_cached_compliance_summary
    from itgov.services.dns_check_service import _get_domain, get_email_security_summary

    if not graph_configured():
        abort(404)

    summary = get_cached_compliance_summary()

    domain = _get_domain()
    email_security = get_email_security_summary(domain) if domain else None

    return render_template(
        "dashboards/governance_compliance.html",
        summary=summary,
        email_security=email_security,
    )


@bp.route("/governance/data")
@login_required
@require_role("admin", "gestor", pagina="dados")
def governance_data() -> str:
    """Render pilar Dados (Sensitivity Labels) — Governança M365."""
    from itgov.api.v1.governance_data import get_cached_data_summary

    if not graph_configured():
        abort(404)

    summary = get_cached_data_summary()
    return render_template("dashboards/governance_data.html", summary=summary)


@bp.route("/governance/security-alerts")
@login_required
@require_role("admin", "gestor", pagina="alertas_defender")
def governance_security_alerts() -> str:
    """Render pilar Endpoint — Alertas de Segurança (Defender, KPI-END-01)."""
    from itgov.api.v1.governance_security_alerts import get_cached_security_alerts_summary

    if not graph_configured():
        abort(404)

    summary = get_cached_security_alerts_summary()
    return render_template("dashboards/governance_security_alerts.html", summary=summary)


@bp.route("/governance/service-health")
@login_required
@require_role("admin", "gestor", pagina="m365")
def governance_service_health() -> str:
    """Render Service Health M365 — status dos serviços do tenant."""
    from itgov.api.v1.governance_service_health import get_cached_service_health_summary

    if not graph_configured():
        abort(404)

    summary = get_cached_service_health_summary()
    return render_template("dashboards/governance_service_health.html", summary=summary)


@bp.route("/backup")
def backup_redirect() -> Response:
    """Endereço antigo: a página passou a se chamar Cybersegurança."""
    return redirect(url_for("dashboards.acronis_backup"), code=301)


@bp.route("/ciberseguranca")
def ciberseguranca_redirect() -> Response:
    """Endereço antigo: a página passou a se chamar Cybersegurança (/gov/cyberseguranca)."""
    return redirect(url_for("dashboards.acronis_backup"), code=301)


@bp.route("/cyberseguranca")
@login_required
@require_role("admin", "gestor", pagina="cyberseguranca")
def acronis_backup() -> str:
    """Render painel de Cybersegurança (proteção/backup Acronis)."""
    from itgov.api.v1.acronis_backup import get_cached_acronis_summary

    if not os.getenv("ACRONIS_BASE_URL"):
        abort(404)

    data = get_cached_acronis_summary()
    return render_template("dashboards/acronis_backup.html", data=data)


def _contexto_cyber() -> dict[str, Any]:
    """Contexto compartilhado pelas páginas do módulo Cyber.

    Reúne o que o template ``cyber.html`` precisa em qualquer página (KPIs, NOC,
    estado do phishing e da investigação ao vivo). As views acrescentam só o que é
    específico da sua página (ex.: os incidentes filtrados). Depende do Acronis
    (mesma fonte da Cybersegurança); sem ``ACRONIS_BASE_URL`` o módulo não é exposto.
    """
    from itgov.api.v1.cyber import get_cached_cyber
    from itgov.services import acronis_cyber, gophish, phishing_material

    if not os.getenv("ACRONIS_BASE_URL"):
        abort(404)

    pode_phishing = bool(current_user.pode_gerenciar_phishing)
    perfis_smtp: list[str] = []
    if pode_phishing and gophish.configurado():
        try:
            perfis_smtp = gophish.listar_smtp()
        except httpx.HTTPError:
            log.warning("cyber.phishing.smtp_indisponivel")

    dados = get_cached_cyber()
    return {
        "dados": dados,
        "kpis": dados["kpis"],
        "noc": dados["noc"],
        "total_incidentes": len(dados["incidentes"]),
        "investigacao_ativa": acronis_cyber.configurado(),
        "pode_gerenciar_phishing": pode_phishing,
        "perfis_smtp": perfis_smtp,
        "iscas_phishing": phishing_material.opcoes(),
        "isca_phishing_padrao": phishing_material.ISCA_PADRAO,
        "landing_phishing_padrao": _landing_phishing_padrao(),
    }


def _landing_phishing_padrao() -> str:
    """Endereço da landing do GoPhish que vai no link do e-mail (``GOPHISH_LANDING_URL``)."""
    return os.getenv("GOPHISH_LANDING_URL", "https://noc.grupogadens.com.br/acesso").strip()


@bp.route("/cyber")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber() -> Response:
    """Endereço do módulo: abre a primeira página (Incidentes)."""
    return redirect(url_for("dashboards.cyber_incidentes"), code=301)


@bp.route("/cyber/incidentes")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_incidentes() -> str:
    """Página Incidentes: lista filtrável dos incidentes do Acronis (InfluxDB)."""
    from itgov.api.v1.cyber import filtrar_incidentes

    ctx = _contexto_cyber()
    incidentes_raw = ctx["dados"]["incidentes"]
    severidade = request.args.get("severidade") or None
    tipo = request.args.get("tipo") or None
    busca = request.args.get("q") or None
    incidentes = filtrar_incidentes(incidentes_raw, severidade=severidade, tipo=tipo, busca=busca)
    from itgov.services import usuario_maquina

    buscar = usuario_maquina.busca_atual()
    usuarios = {i.get("resource_name"): buscar(str(i.get("resource_name") or ""), "") for i in incidentes}
    severidades = sorted({str(i.get("severity", "")).strip() for i in incidentes_raw if i.get("severity")})
    return render_template(
        "dashboards/cyber.html",
        pagina="incidentes",
        incidentes=incidentes,
        usuarios=usuarios,
        severidades=severidades,
        filtro={"severidade": severidade or "", "tipo": tipo or "", "q": busca or ""},
        **ctx,
    )


@bp.route("/cyber/noc")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_noc() -> str:
    """Página NOC de Segurança: visão correlacionada Acronis + Zabbix + FortiGate."""
    from app.services import acronis_triggers
    from itgov.services import acronis_permissoes

    return render_template(
        "dashboards/cyber.html",
        pagina="noc",
        acronis_triggers=acronis_triggers.painel(),
        perm=acronis_permissoes.obter(),
        **_contexto_cyber(),
    )


@bp.route("/cyber/programas")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_programas() -> str:
    """Página Programas: o que foi instalado nas máquinas, pelos avisos do monitoramento do Acronis."""
    from itgov.services import acronis_programas

    painel = acronis_programas.obter()
    busca = (request.args.get("q") or "").strip()[:60]
    so_remoto = request.args.get("ver") == "remoto"
    itens = (painel.acesso_remoto if so_remoto else painel.instalacoes) if painel else []
    if busca:
        termo = busca.lower()
        itens = [i for i in itens if termo in i.maquina.lower() or termo in i.programa.lower()]

    def hora_local(valor: datetime | None) -> str:
        return valor.astimezone(_TZ_LOCAL).strftime("%d/%m/%Y %H:%M") if valor else "—"

    return render_template(
        "dashboards/cyber.html",
        pagina="programas",
        prog=painel,
        prog_itens=itens[:500],
        prog_total=len(itens),
        prog_busca=busca,
        prog_remoto=so_remoto,
        prog_carregando=acronis_programas.carregando(),
        hora_local=hora_local,
        **_contexto_cyber(),
    )


@bp.route("/cyber/permissoes")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_permissoes() -> str:
    """Página Permissões: o que os planos do Acronis liberam e bloqueiam, e de onde veio cada item."""
    from itgov.services import acronis_permissoes

    painel = acronis_permissoes.obter()
    filtro = request.args.get("ver", "")
    if filtro not in ("permitidos", "bloqueados", "arriscados"):
        filtro = ""
    itens = (getattr(painel, filtro) if filtro else painel.itens) if painel else []
    return render_template(
        "dashboards/cyber.html",
        pagina="permissoes",
        perm=painel,
        perm_itens=sorted(itens, key=lambda i: (not i.risco, i.permitido is False, i.plano, i.lista, i.valor.lower())),
        perm_filtro=filtro,
        perm_carregando=acronis_permissoes.carregando(),
        perm_lido=painel.atualizado_em.astimezone(_TZ_LOCAL).strftime("%d/%m %H:%M") if painel else "",
        **_contexto_cyber(),
    )


@bp.route("/cyber/live")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_live() -> str:
    """Página Investigação ao vivo: incidentes consultados direto na API Acronis."""
    return render_template("dashboards/cyber.html", pagina="live", **_contexto_cyber())


@bp.route("/cyber/siem")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_siem() -> str:
    """Página Agente SIEM: leitura/análise dos logs dos FortiGate."""
    return render_template("dashboards/cyber.html", pagina="siem", **_contexto_cyber())


@bp.route("/cyber/agentes")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_agentes() -> str:
    """Página Agente de incidentes: propostas do agente e máquinas isoladas."""
    return render_template("dashboards/cyber.html", pagina="agente", **_contexto_cyber())


@bp.route("/cyber/vulnerabilidades")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_vulnerabilidades() -> str:
    """Página Vulnerabilidades: programas vulneráveis e patches pendentes por máquina (varreduras do Acronis)."""
    from itgov.services import acronis_vulnerabilidades

    painel = acronis_vulnerabilidades.obter_painel()
    busca = (request.args.get("q") or "").strip()[:60]
    maquinas = painel.maquinas if painel else []
    if busca:
        termo = busca.lower()
        maquinas = [
            m
            for m in maquinas
            if termo in m.nome.lower()
            or any(termo in p.lower() for p in m.programas)
            or any(termo in p.lower() for p in m.patches)
        ]

    def hora_local(valor: datetime | None) -> str:
        return valor.astimezone(_TZ_LOCAL).strftime("%d/%m %H:%M") if valor else "—"

    return render_template(
        "dashboards/cyber.html",
        pagina="vulnerabilidades",
        vuln=painel,
        vuln_maquinas=maquinas,
        vuln_busca=busca,
        vuln_carregando=acronis_vulnerabilidades.carregando(),
        hora_local=hora_local,
        **_contexto_cyber(),
    )


@bp.route("/cyber/phishing")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_phishing() -> str:
    """Página Phishing: simulações do GoPhish (clique × reporte)."""
    return render_template("dashboards/cyber.html", pagina="phishing", **_contexto_cyber())


@bp.route("/cyber/pentest")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_pentest() -> str:
    """Página Pentest: lança e acompanha varreduras do Strix contra alvos da allowlist.

    ``?unidade=<id>`` mostra a prévia dos alvos daquela unidade (pentest da unidade).
    """
    from app.services import pentest_strix, pentest_unidade

    ctx = _contexto_cyber()
    runs = pentest_strix.listar()
    unidade_escolhida = request.args.get("unidade", type=int)
    previa: dict[str, Any] | None = None
    if unidade_escolhida:
        try:
            unidade, alvos = pentest_unidade.resolver(unidade_escolhida)
        except LookupError:
            flash("Unidade não encontrada.", "error")
        else:
            teto = pentest_unidade.max_alvos_lote()
            previa = {
                "unidade_id": unidade.id,
                "unidade": unidade.caminho,
                "alvos": [a._asdict() | {"tipo_rotulo": pentest_unidade.TIPOS[a.tipo]} for a in alvos],
                "teto": teto,
                "entram": min(teto, len(alvos)),
                "horas_max": round(min(teto, len(alvos)) * pentest_unidade.timeout_minutos() / 60, 1),
            }
    return render_template(
        "dashboards/cyber.html",
        pagina="pentest",
        pentest_alvos=pentest_strix.alvos(),
        pentest_runs=runs,
        pentest_lotes=pentest_unidade.resumo_lotes(runs),
        pentest_unidades=[(u.id, u.caminho) for u in pentest_unidade.unidades_ativas()],
        pentest_unidade_escolhida=unidade_escolhida,
        pentest_previa=previa,
        pentest_timeout_min=pentest_unidade.timeout_minutos(),
        pentest_amostra_cameras=pentest_unidade.amostra_cameras(),
        pode_pentest=current_user.role == "admin",
        **ctx,
    )


def _proposta_ou_404(proposta_id: int) -> Any:
    from app.extensions import db
    from app.models.incidente_agente import PropostaIncidente

    proposta = db.session.get(PropostaIncidente, proposta_id)
    if proposta is None:
        abort(404)
    return proposta


def _quem_decide() -> str:
    """Quem aprovou: o super admin (direto ou pela fila) e, pela fila, também quem pediu."""
    from flask import g

    if g.get("_aprovando"):
        aprovador = g.get("_aprovador")
        return f"{getattr(aprovador, 'email', 'super admin')} (pedido de {current_user.email})"
    return str(current_user.email)


def _resumo_proposta(proposta_id: int) -> str:
    p = _proposta_ou_404(proposta_id)
    alvo = p.acao if p.decisao == "acao" else p.decisao
    return f"Cyber: {alvo} no incidente da máquina {p.maquina}{_ultimo_usuario_txt(p.maquina)}"


def _ultimo_usuario_txt(maquina: str, ip: str = "") -> str:
    """`` (último usuário: Fulano)`` para o resumo da fila de aprovação ("" sem dado)."""
    from itgov.services import usuario_maquina

    u = usuario_maquina.busca_atual()(maquina, ip)
    return f" (último usuário: {u.rotulo})" if u else ""


@bp.route("/cyber/incidentes/propostas/<int:proposta_id>/aprovar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_proposta)
def cyber_aprovar_proposta(proposta_id: int) -> object:
    """Executa no Acronis a proposta do agente de incidentes.

    Quem não é super admin só pede: o pedido vai para a fila de aprovação.
    """
    from flask import jsonify

    from app.services import incidentes_agente

    proposta = _proposta_ou_404(proposta_id)
    try:
        incidentes_agente.executar(proposta, _quem_decide())
    except incidentes_agente.PropostaNaoExecutavelError:
        return jsonify({"ok": False, "error": "Esta proposta já foi decidida ou é só para investigar."}), 409
    return jsonify(
        {"ok": proposta.status == "executada", "proposta": proposta.para_dict(), "error": proposta.resultado}
    )


def _resumo_desisolar(proposta_id: int) -> str:
    return f"Cyber: desisolar a máquina {_proposta_ou_404(proposta_id).maquina}"


@bp.route("/cyber/incidentes/propostas/<int:proposta_id>/desisolar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_desisolar)
def cyber_desisolar(proposta_id: int) -> object:
    """Desisola no Acronis a máquina que a proposta isolou.

    Quem não é super admin só pede: o pedido vai para a fila de aprovação.
    """
    from flask import jsonify

    from app.services import incidentes_agente

    proposta = _proposta_ou_404(proposta_id)
    try:
        incidentes_agente.desisolar(proposta, _quem_decide())
    except incidentes_agente.PropostaNaoExecutavelError:
        return jsonify({"ok": False, "error": "Esta máquina não está isolada ou já está sendo desisolada."}), 409
    return jsonify(
        {
            "ok": proposta.desisolar_status != "FAILED",
            "proposta": proposta.para_dict(),
            "error": proposta.desisolar_resultado,
        }
    )


def _resumo_reisolar(proposta_id: int) -> str:
    return f"Cyber: isolar de novo a máquina {_proposta_ou_404(proposta_id).maquina} (timeout)"


@bp.route("/cyber/incidentes/propostas/<int:proposta_id>/reisolar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_reisolar)
def cyber_reisolar(proposta_id: int) -> object:
    """Dispara de novo o isolamento que deu timeout no Acronis.

    Quem não é super admin só pede: o pedido vai para a fila de aprovação.
    """
    from flask import jsonify

    from app.services import incidentes_agente

    proposta = _proposta_ou_404(proposta_id)
    try:
        incidentes_agente.reisolar(proposta, _quem_decide())
    except incidentes_agente.PropostaNaoExecutavelError:
        return jsonify({"ok": False, "error": "Este isolamento não está em timeout para refazer."}), 409
    return jsonify(
        {
            "ok": proposta.acao_status != "FAILED",
            "proposta": proposta.para_dict(),
            "error": proposta.resultado,
        }
    )


def _resumo_isolar() -> str:
    corpo = request.get_json(silent=True) or {}
    alvo = str(corpo.get("alvo") or "")[:120]
    motivo = str(corpo.get("motivo") or "")[:120]
    return f"Cyber: isolar a máquina {alvo}{_ultimo_usuario_txt(alvo)}" + (f" — {motivo}" if motivo else "")


@bp.route("/cyber/usuario-maquina")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_usuario_maquina() -> object:
    """Último usuário logado da máquina (``?alvo=nome ou IP``), para confirmar antes de isolar."""
    from flask import jsonify

    from itgov.services import usuario_maquina

    alvo = (request.args.get("alvo") or "").strip()[:200]
    u = usuario_maquina.busca_atual()(alvo, "") if alvo else None
    return jsonify({"usuario": u.model_dump() if u else None})


@bp.route("/cyber/isolamentos", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_isolar)
def cyber_isolar_maquina() -> object:
    """Isola qualquer máquina (corpo ``{"alvo": nome ou IP, "motivo": "..."}``).

    Só pelo Acronis, a partir de incidente da máquina que permita isolar. Quem
    não é super admin só pede: vai para a fila de aprovação.
    """
    from flask import jsonify

    from app.services import isolamento_maquina

    corpo = request.get_json(silent=True) or {}
    r, erro = isolamento_maquina.isolar(str(corpo.get("alvo") or ""), str(corpo.get("motivo") or ""), _quem_decide())
    if r is None:
        return jsonify({"ok": False, "error": erro}), 400
    return jsonify({"ok": r.status == "isolada", "isolamento": r.para_dict(), "error": r.resultado})


def _isolamento_ou_404(isolamento_id: int) -> Any:
    from app.extensions import db
    from app.models.isolamento import IsolamentoMaquina

    r = db.session.get(IsolamentoMaquina, isolamento_id)
    if r is None:
        abort(404)
    return r


def _resumo_liberar(isolamento_id: int) -> str:
    r = _isolamento_ou_404(isolamento_id)
    return f"Cyber: liberar a rede da máquina {r.maquina or r.ip}"


@bp.route("/cyber/isolamentos/<int:isolamento_id>/liberar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_liberar)
def cyber_liberar_maquina(isolamento_id: int) -> object:
    """Devolve a rede à máquina isolada pelo "Isolar máquina" (com aprovação)."""
    from flask import jsonify

    from app.services import isolamento_maquina

    r = _isolamento_ou_404(isolamento_id)
    erro = isolamento_maquina.liberar(r, _quem_decide())
    if erro:
        return jsonify({"ok": False, "error": erro}), 409
    ok = r.status == "liberada" or r.liberar_status == "QUEUED"
    return jsonify({"ok": ok, "isolamento": r.para_dict(), "error": r.resultado})


def _resumo_lote() -> str:
    corpo = request.get_json(silent=True) or {}
    return f"Cyber: encerrar/falso positivo em lote ({len(corpo.get('ids') or [])} incidentes)"


@bp.route("/cyber/incidentes/propostas/aprovar-lote", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_lote)
def cyber_aprovar_lote() -> object:
    """Executa em lote as propostas de encerrar/falso positivo escolhidas (corpo ``{"ids": [...]}``)."""
    from flask import jsonify

    from app.models.incidente_agente import PropostaIncidente
    from app.services import incidentes_agente

    ids = [int(i) for i in (request.get_json(silent=True) or {}).get("ids") or [] if str(i).isdigit()][:500]
    if not ids:
        return jsonify({"ok": False, "error": "nenhuma proposta escolhida"}), 400
    propostas = PropostaIncidente.query.filter(PropostaIncidente.id.in_(ids)).all()
    contagem = incidentes_agente.executar_lote(propostas, _quem_decide())
    return jsonify({"ok": contagem["falhas"] == 0, **contagem})


@bp.route("/cyber/incidentes/propostas/<int:proposta_id>/rejeitar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_rejeitar_proposta(proposta_id: int) -> object:
    """Descarta a proposta do agente (nada é feito no Acronis)."""
    from flask import jsonify

    from app.services import incidentes_agente

    proposta = _proposta_ou_404(proposta_id)
    try:
        incidentes_agente.rejeitar(proposta, str(current_user.email))
    except incidentes_agente.PropostaNaoExecutavelError:
        return jsonify({"ok": False, "error": "Esta proposta já foi decidida ou é só para investigar."}), 409
    return jsonify({"ok": True, "proposta": proposta.para_dict()})


# ── Pentest (Strix): lançar, cancelar e acompanhar ──────────────────────────


@bp.route("/cyber/pentest/lancar", methods=["POST"])
@login_required
@require_role("admin", pagina="cyber")
@requer_aprovacao(lambda: f"Cyber: pentest (Strix) no alvo {request.form.get('alvo', '')}")
def cyber_pentest_lancar() -> object:
    """Enfileira um pentest contra um alvo da allowlist (passa pela fila de aprovação).

    O alvo é validado contra ``PENTEST_ALVOS``: chave fora da allowlist → 400. Só o
    worker ``itgov-strix`` executa; aqui apenas a linha é criada.
    """
    from app.services import pentest_strix

    chave = request.form.get("alvo", "").strip()
    if pentest_strix.alvo_valido(chave) is None:
        abort(400)
    run = pentest_strix.lancar(chave, solicitado_por=str(current_user.email), aprovado_por=_quem_decide())
    flash(f"Pentest enfileirado para {run.alvo_label}. Acompanhe o andamento aqui.", "success")
    return redirect(url_for("dashboards.cyber_pentest"))


def _resumo_pentest_unidade() -> str:
    """Texto da fila de aprovação: unidade e quantos alvos entram no lote."""
    from app.services import pentest_unidade

    unidade_id = request.form.get("unidade", type=int) or 0
    try:
        unidade, alvos = pentest_unidade.resolver(unidade_id)
    except LookupError:
        return f"Cyber: pentest (Strix) da unidade {unidade_id} (não encontrada)"
    entram = min(len(alvos), pentest_unidade.max_alvos_lote())
    return f"Cyber: pentest (Strix) da unidade {unidade.caminho}: {entram} alvo(s) de {len(alvos)}"


@bp.route("/cyber/pentest/unidade/lancar", methods=["POST"])
@login_required
@require_role("admin", pagina="cyber")
@requer_aprovacao(_resumo_pentest_unidade)
def cyber_pentest_unidade_lancar() -> object:
    """Enfileira o pentest de todos os ativos web da unidade (uma aprovação para o lote).

    O formulário manda só o id da unidade; os alvos são resolvidos aqui, pelos
    ativos cadastrados, e cada um vira um run para o worker ``itgov-strix``.
    """
    from app.services import pentest_unidade

    unidade_id = request.form.get("unidade", type=int)
    if not unidade_id:
        abort(400)
    runs: list[PentestRun] = []
    try:
        runs = pentest_unidade.lancar_lote(
            unidade_id, solicitado_por=str(current_user.email), aprovado_por=_quem_decide()
        )
    except LookupError:
        abort(404)
    except pentest_unidade.UnidadeSemAlvosError:
        flash("Essa unidade não tem nenhum ativo com interface web para varrer.", "error")
        return redirect(url_for("dashboards.cyber_pentest", unidade=unidade_id))
    flash(
        f"Pentest da unidade {runs[0].unidade} enfileirado: {len(runs)} alvo(s), um de cada vez.",
        "success",
    )
    return redirect(url_for("dashboards.cyber_pentest"))


@bp.route("/cyber/pentest/lote/<string:lote>/cancelar", methods=["POST"])
@login_required
@require_role("admin", pagina="cyber")
def cyber_pentest_lote_cancelar(lote: str) -> object:
    """Cancela os runs do pentest da unidade que ainda não terminaram."""
    from app.services import pentest_unidade

    n = pentest_unidade.cancelar_lote(lote)
    if n:
        flash(f"{n} pentest(s) do lote cancelado(s).", "success")
    else:
        flash("Nada para cancelar: o lote já terminou.", "error")
    return redirect(url_for("dashboards.cyber_pentest"))


@bp.route("/cyber/pentest/<int:run_id>/cancelar", methods=["POST"])
@login_required
@require_role("admin", pagina="cyber")
def cyber_pentest_cancelar(run_id: int) -> object:
    """Cancela um pentest ainda pendente/na fila/rodando."""
    from app.services import pentest_strix

    if pentest_strix.cancelar(run_id):
        flash("Pentest cancelado.", "success")
    else:
        flash("Não foi possível cancelar (o pentest já terminou).", "error")
    return redirect(url_for("dashboards.cyber_pentest"))


@bp.route("/cyber/pentest/status")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_pentest_status() -> object:
    """Lista os runs em JSON, para o polling da página."""
    from flask import jsonify

    from app.services import pentest_strix, pentest_unidade

    if not os.getenv("ACRONIS_BASE_URL"):
        abort(404)
    runs = pentest_strix.listar()
    return jsonify({"runs": runs, "lotes": pentest_unidade.resumo_lotes(runs)})


# ── Phishing: gestão das campanhas (quem pode é liberado em Usuários) ────────


def _exige_gestao_phishing() -> None:
    if not current_user.pode_gerenciar_phishing:
        abort(403)


@bp.route("/cyber/phishing/smtp", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_smtp() -> object:
    """Cria um perfil de envio (SMTP) no GoPhish."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    f = request.get_json(silent=True) or {}
    try:
        gophish.criar_smtp(
            str(f.get("nome", "")).strip(),
            str(f.get("host", "")).strip(),
            str(f.get("usuario", "")).strip(),
            str(f.get("senha", "")),
            str(f.get("remetente", "")).strip(),
        )
    except gophish.PhishingError as exc:
        log.info("cyber.phishing.smtp_invalido", erro=str(exc))
        msg = (
            "Informe um e-mail de remetente válido (ex.: avisos-ti@empresa.com)."
            if "e-mail" in str(exc).lower()
            else "Preencha nome, servidor e remetente."
        )
        return jsonify({"ok": False, "error": msg}), 400
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para criar o perfil no GoPhish."}), 502
    log.info("cyber.phishing.smtp_criado", por=current_user.email)
    return jsonify({"ok": True})


@bp.route("/cyber/phishing/smtp/lista")
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_smtp_lista() -> object:
    """Perfis de envio com host, usuário e remetente (sem a senha), para editar e excluir."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    if not gophish.configurado():
        return jsonify({"ok": False, "error": "O GoPhish não está configurado."}), 404
    try:
        perfis = gophish.listar_smtp_detalhado()
    except httpx.HTTPError:
        log.warning("cyber.phishing.smtp_indisponivel")
        return jsonify({"ok": False, "error": "Não deu para ler os perfis no GoPhish."}), 502
    return jsonify({"ok": True, "perfis": [p.model_dump() for p in perfis]})


@bp.route("/cyber/phishing/smtp/<int:perfil_id>", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_smtp_editar(perfil_id: int) -> object:
    """Atualiza um perfil de envio (senha em branco mantém a atual)."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    f = request.get_json(silent=True) or {}
    try:
        gophish.atualizar_smtp(
            perfil_id,
            str(f.get("nome", "")).strip(),
            str(f.get("host", "")).strip(),
            str(f.get("usuario", "")).strip(),
            str(f.get("senha", "")),
            str(f.get("remetente", "")).strip(),
        )
    except gophish.PhishingError as exc:
        log.info("cyber.phishing.smtp_invalido", erro=str(exc), id=perfil_id)
        msg = (
            "Informe um e-mail de remetente válido (ex.: avisos-ti@empresa.com)."
            if "e-mail" in str(exc).lower()
            else "Perfil não encontrado ou faltou nome, servidor ou remetente."
        )
        return jsonify({"ok": False, "error": msg}), 400
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para salvar o perfil no GoPhish."}), 502
    log.info("cyber.phishing.smtp_atualizado", id=perfil_id, por=current_user.email)
    return jsonify({"ok": True})


@bp.route("/cyber/phishing/smtp/<int:perfil_id>/excluir", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_smtp_excluir(perfil_id: int) -> object:
    """Apaga um perfil de envio."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    try:
        gophish.excluir_smtp(perfil_id)
    except gophish.PhishingError:
        return jsonify({"ok": False, "error": "Perfil de envio não encontrado."}), 404
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para excluir o perfil no GoPhish."}), 502
    log.info("cyber.phishing.smtp_excluido", id=perfil_id, por=current_user.email)
    return jsonify({"ok": True})


@bp.route("/cyber/phishing/smtp/<int:perfil_id>/teste", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_smtp_teste(perfil_id: int) -> object:
    """Manda um e-mail de teste pelo perfil; o erro do servidor de e-mail volta na resposta."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    f = request.get_json(silent=True) or {}
    destino = str(f.get("destino", "")).strip() or str(current_user.email or "")
    try:
        motivo = gophish.testar_smtp(perfil_id, destino)
    except gophish.PhishingError:
        return jsonify({"ok": False, "error": "Perfil não encontrado ou e-mail de destino inválido."}), 400
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para falar com o GoPhish."}), 502
    if motivo is not None:
        return jsonify({"ok": False, "error": f"O servidor de e-mail recusou: {motivo}"}), 400
    log.info("cyber.phishing.smtp_testado", id=perfil_id, por=current_user.email)
    return jsonify({"ok": True, "destino": destino})


@bp.route("/cyber/phishing/campanhas/<int:campanha_id>/encerrar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_encerrar(campanha_id: int) -> object:
    """Encerra a campanha: para de registrar cliques e mantém os resultados."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    try:
        gophish.encerrar_campanha(campanha_id)
    except gophish.PhishingError:
        return jsonify({"ok": False, "error": "Campanha não encontrada."}), 404
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para encerrar a campanha no GoPhish."}), 502
    log.info("cyber.phishing.encerrada", campanha=campanha_id, por=current_user.email)
    return jsonify({"ok": True})


def _resumo_excluir_campanha(campanha_id: int) -> str:
    return f"Phishing: excluir a campanha #{campanha_id} e todos os resultados dela"


@bp.route("/cyber/phishing/campanhas/<int:campanha_id>/excluir", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_excluir_campanha)
def cyber_phishing_excluir_campanha(campanha_id: int) -> object:
    """Apaga a campanha e os resultados (passa pela fila de aprovação)."""
    from flask import jsonify

    from itgov.services import gophish

    _exige_gestao_phishing()
    try:
        gophish.excluir_campanha(campanha_id)
    except gophish.PhishingError:
        return jsonify({"ok": False, "error": "Campanha não encontrada."}), 404
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para excluir a campanha no GoPhish."}), 502
    log.info("cyber.phishing.campanha_excluida", campanha=campanha_id, por=_quem_decide())
    return jsonify({"ok": True})


def _emails_do_pedido(corpo: dict[str, Any]) -> list[str]:
    """E-mails do pedido: lista JSON ou texto separado por vírgula, ``;`` ou linha. Sem repetir."""
    bruto = corpo.get("emails", "")
    partes = bruto if isinstance(bruto, list) else str(bruto).replace(";", ",").replace("\n", ",").split(",")
    return list(dict.fromkeys(str(e).strip().lower() for e in partes if "@" in str(e)))


def _grupos_do_pedido(corpo: dict[str, Any]) -> list[str]:
    """Ids dos grupos de e-mail escolhidos no assistente (lista JSON). Sem repetir."""
    bruto = corpo.get("grupos") or []
    if not isinstance(bruto, list):
        return []
    return list(dict.fromkeys(str(g).strip() for g in bruto if str(g).strip()))


def _quando_do_pedido(corpo: dict[str, Any]) -> datetime | None:
    """``"2026-12-10T09:00"`` (hora de Brasília, do campo da tela) → datetime com fuso; vazio → None.

    Raises:
        ValueError: Data em formato inválido.
    """
    texto = str(corpo.get("quando") or "").strip()
    if not texto:
        return None
    return datetime.fromisoformat(texto).replace(tzinfo=_TZ_LOCAL)


def _resumo_disparo() -> str:
    from itgov.services import phishing_material

    corpo = request.get_json(silent=True) or {}
    emails = _emails_do_pedido(corpo)
    isca = phishing_material.obter(str(corpo.get("isca", "")).strip())
    rotulo = isca.rotulo if isca else "?"
    publico = str(corpo.get("publico", "")).strip()[:200]
    try:
        quando = _quando_do_pedido(corpo)
    except ValueError:
        quando = None
    return (
        f"Phishing: disparar campanha '{str(corpo.get('nome', '')).strip()}' "
        f"(isca: {rotulo}) para {len(emails)} alvo(s)"
        + (f" — {publico}" if publico else "")
        + (f", envio em {quando.strftime('%d/%m/%Y %H:%M')}" if quando else "")
    )


@bp.route("/cyber/phishing/disparar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
@requer_aprovacao(_resumo_disparo)
def cyber_phishing_disparar() -> object:
    """Monta o grupo e dispara a campanha de phishing (passa pela fila de aprovação)."""
    from flask import jsonify

    from itgov.services import gophish, phishing_alvos

    _exige_gestao_phishing()
    f = request.get_json(silent=True) or {}
    nome = str(f.get("nome", "")).strip()
    smtp = str(f.get("smtp", "")).strip()
    url = str(f.get("url", "")).strip() or _landing_phishing_padrao()
    if not gophish.landing_valida(url, _landing_phishing_padrao()):
        log.info("cyber.phishing.landing_invalida", url=url[:200])
        return jsonify(
            {"ok": False, "error": f"O link precisa apontar para a landing do GoPhish ({_landing_phishing_padrao()})."}
        ), 400
    isca = str(f.get("isca", "")).strip()
    emails = _emails_do_pedido(f)
    try:
        quando = _quando_do_pedido(f)
    except ValueError:
        return jsonify({"ok": False, "error": "Data de envio inválida."}), 400
    if quando is not None and quando < datetime.now(UTC):
        quando = None  # aprovada depois da hora marcada: envia já
    indice = phishing_alvos.obter_indice()
    pessoas = indice.pessoas if indice else []
    grupos_escolhidos = _grupos_do_pedido(f)
    grupos_m365 = indice.grupos if indice else []
    # position: grupo(s) escolhido(s) pelo qual a pessoa entrou, para o resultado
    # mostrar por grupo; sem grupo, o departamento (como nas campanhas antigas).
    detalhes = {
        p.email: (p.nome, phishing_alvos.rotulo_grupos(p, grupos_escolhidos, grupos_m365) or p.departamento)
        for p in pessoas
    }
    # {{.FirstName}} é trocado pelo GoPhish no redirecionamento, para a saudação da educativa.
    educativa = (
        request.url_root.rstrip("/") + url_for("dashboards.phishing_educativo", isca=isca) + "?nome={{.FirstName}}"
    )
    try:
        gophish.garantir_material(isca, educativa)
        grupo = f"{nome} — alvos"
        gophish.criar_grupo(grupo, emails, detalhes)
        cid = gophish.disparar_campanha(nome, grupo, smtp, url, isca, quando)
    except gophish.PhishingError as exc:
        log.info("cyber.phishing.disparo_invalido", erro=str(exc))
        return jsonify({"ok": False, "error": "Informe nome, perfil de envio, URL e ao menos um e-mail válido."}), 400
    except httpx.HTTPError:
        return jsonify({"ok": False, "error": "Não deu para disparar a campanha no GoPhish."}), 502
    log.info("cyber.phishing.disparada", por=_quem_decide(), campanha=cid)
    return jsonify({"ok": True, "campanha_id": cid})


@bp.route("/cyber/phishing/alvos")
@login_required
@require_role("admin", "gestor", pagina="cyber", nivel="ver")
def cyber_phishing_alvos() -> object:
    """Grupos de e-mail e departamentos do M365 e, com filtro, a prévia de quem recebe.

    Query: ``grupo`` (id do grupo de e-mail) e ``departamento`` (podem repetir).
    Cada pessoa da prévia traz ``grupo``: os grupos escolhidos de que ela é
    membro. Só leitura do M365.
    """
    from flask import jsonify

    from itgov.services import phishing_alvos

    _exige_gestao_phishing()
    if not phishing_alvos.configurado():
        return jsonify({"configurado": False, "carregando": False, "opcoes": None, "pessoas": []})
    indice = phishing_alvos.obter_indice()
    if indice is None:
        return jsonify({"configurado": True, "carregando": phishing_alvos.carregando(), "opcoes": None, "pessoas": []})
    grupos = request.args.getlist("grupo")
    departamentos = request.args.getlist("departamento")
    escolhidas = phishing_alvos.selecionar(indice.pessoas, grupos, departamentos)
    prefixo = len(phishing_alvos.PREFIXO_GRUPO)
    # As opções (centenas de grupos) só vão na primeira leitura, sem filtro; a
    # tela guarda as que já tem.
    filtrado = bool(grupos or departamentos)
    return jsonify(
        {
            "configurado": True,
            "carregando": False,
            "opcoes": None if filtrado else phishing_alvos.opcoes(indice.pessoas, indice.grupos).model_dump(),
            "pessoas": [
                p.model_dump(exclude={"grupos"})
                | {"grupo": phishing_alvos.rotulo_grupos(p, grupos, indice.grupos)[prefixo:]}
                for p in escolhidas
            ],
        }
    )


def _resultado_detalhado(campanha_id: int) -> Any:
    """Resultado por pessoa cruzado com o M365, ou a resposta de erro pronta (tupla)."""
    from flask import jsonify

    from itgov.services import gophish, phishing_alvos, phishing_resultados

    if not gophish.configurado():
        return jsonify({"ok": False, "error": "O GoPhish não está configurado."}), 404
    try:
        resultados = gophish.resultados_campanha(campanha_id)
    except gophish.PhishingError:
        return jsonify({"ok": False, "error": "Campanha não encontrada."}), 404
    except httpx.HTTPError:
        log.warning("cyber.phishing.resultado_falhou", campanha=campanha_id)
        return jsonify({"ok": False, "error": "Não deu para ler a campanha no GoPhish."}), 502
    pessoas = phishing_alvos.obter()
    mapa = phishing_alvos.por_email(pessoas) if pessoas is not None else None
    return phishing_resultados.detalhar(resultados, mapa)


@bp.route("/cyber/phishing/campanhas/<int:campanha_id>/resultados")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_phishing_resultados(campanha_id: int) -> object:
    """Resultado de uma campanha por pessoa, unidade e departamento (JSON)."""
    from flask import jsonify

    detalhe = _resultado_detalhado(campanha_id)
    if isinstance(detalhe, tuple):
        return detalhe
    return jsonify({"ok": True} | detalhe.model_dump())


@bp.route("/cyber/phishing/campanhas/<int:campanha_id>/resultados.csv")
@login_required
@require_role("admin", "gestor", pagina="cyber")
def cyber_phishing_resultados_csv(campanha_id: int) -> object:
    """Resultado por pessoa em CSV (``;``, UTF-8 com BOM para o Excel abrir os acentos)."""
    from itgov.services import phishing_resultados

    detalhe = _resultado_detalhado(campanha_id)
    if isinstance(detalhe, tuple):
        return detalhe
    corpo = "﻿" + phishing_resultados.para_csv(detalhe)
    log.info("cyber.phishing.csv_exportado", campanha=campanha_id, por=current_user.email)
    return Response(
        corpo,
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="phishing-campanha-{campanha_id}.csv"'},
    )


@bp.route("/phishing/educativo")
@bp.route("/phishing/educativo/<isca>")
def phishing_educativo(isca: str | None = None) -> str:
    """Página aberta a quem cai na simulação (sem login): explica que era um teste.

    O GoPhish, ao redirecionar após o envio do formulário, troca ``{{.FirstName}}``
    no ``?nome=`` pelo primeiro nome da pessoa, usado aqui só na saudação.

    Args:
        isca: Id da isca; se vazio ou desconhecido, usa a página educativa padrão.
    """
    from itgov.services import phishing_material

    return phishing_material.educativa_html(isca, request.args.get("nome", ""))


@bp.route("/zabbix")
@login_required
@require_role("admin", "gestor", "operador", pagina="zabbix")
def zabbix_monitoring() -> str:
    """Render painel de monitoramento Zabbix."""
    from itgov.api.v1.zabbix_monitoring import get_cached_hosts_por_tipo, get_cached_problems, get_cached_zabbix_summary
    from itgov.services import acronis_inventario, m365_pessoas

    if not os.getenv("ZABBIX_URL"):
        abort(404)

    summary = get_cached_zabbix_summary()
    problems = get_cached_problems()
    inventario = acronis_inventario.obter_inventario()
    tipo = request.args.get("tipo", "")
    if tipo not in acronis_inventario.TIPOS_COMPUTADOR:
        tipo = ""
    busca = (request.args.get("q") or "").strip().lower()
    pessoas = m365_pessoas.obter()
    pessoa = {
        c.nome: pessoas.de(c.usuario) if pessoas else None for c in (inventario.computadores if inventario else [])
    }
    conta = request.args.get("conta", "")
    if conta not in ("desativada", "sem_conta"):
        conta = ""

    def _conta_bate(c: Any) -> bool:
        p = pessoa.get(c.nome)
        if conta == "desativada":
            return p is not None and not p.ativa
        if conta == "sem_conta":
            return bool(c.usuario) and pessoas is not None and p is None
        return True

    def _quem(c: Any) -> str:
        p = pessoa.get(c.nome)
        return f"{p.nome} {p.email}" if p else ""

    computadores = [
        c
        for c in (inventario.computadores if inventario else [])
        if (not tipo or c.tipo == tipo)
        and _conta_bate(c)
        and (not busca or busca in f"{c.nome} {c.usuario} {c.modelo} {c.fabricante} {c.cpu} {c.so} {_quem(c)}".lower())
    ]
    todos = inventario.computadores if inventario else []
    contas_resumo = {
        "desativada": sum(1 for c in todos if (p := pessoa.get(c.nome)) is not None and not p.ativa),
        "sem_conta": sum(1 for c in todos if c.usuario and pessoas is not None and pessoa.get(c.nome) is None),
    }
    return render_template(
        "dashboards/zabbix_monitoring.html",
        summary=summary,
        problems=problems,
        hosts_tipo=get_cached_hosts_por_tipo(),
        inventario=inventario,
        inventario_lido_em=inventario.atualizado_em.astimezone(_TZ_LOCAL).strftime("%d/%m %H:%M") if inventario else "",
        inventario_carregando=acronis_inventario.carregando(),
        inventario_configurado=acronis_inventario.configurado(),
        tipos_computador=acronis_inventario.TIPOS_COMPUTADOR,
        computadores=computadores,
        tipo=tipo,
        busca=request.args.get("q", ""),
        pessoa=pessoa,
        pessoas_lidas=pessoas is not None,
        conta=conta,
        contas_resumo=contas_resumo,
    )


@bp.route("/infra")
@login_required
@require_role("admin", "gestor", "operador", pagina="infra")
def infra_monitoring() -> str:
    """Render painel de Infraestrutura (servidores, VMs, firewall, etc.)."""
    from itgov.api.v1.infra_monitoring import get_cached_infra_summary

    if not os.getenv("ZABBIX_URL"):
        abort(404)

    data = get_cached_infra_summary()
    return render_template("dashboards/infra_monitoring.html", data=data)


@bp.route("/infra/temperatura-diaria.json")
@login_required
@require_role("admin", "gestor", "operador", pagina="infra")
def infra_temperatura_diaria():
    """Resumo diário da temperatura do datacenter (JSON, carregado pela página /infra)."""
    from flask import jsonify

    from itgov.api.v1.datacenter_temp_diario import get_cached_temp_diaria

    dias = min(max(request.args.get("dias", 30, type=int), 1), 90)
    return jsonify(get_cached_temp_diaria(dias))


class _VisaoCftv(NamedTuple):
    todas: list
    unidades: list
    nomes: dict[int, str]
    filtro: set[int] | str | None
    vinculos: list
    data: dict
    visao: dict


def _visao_cftv(filtro_raw: str, disparar_leitura: bool = True) -> _VisaoCftv:
    """Monta a visão do CFTV (cards por gravador, canais e inventário) para um filtro de unidade.

    Args:
        filtro_raw: Valor de ``?unidade=`` (id, ``sem`` ou vazio).
        disparar_leitura: Dispara a leitura dos gravadores em segundo plano
            (o agente ``cftv_ip_sync`` lê ele mesmo, na hora).

    Returns:
        Unidades, filtro, vínculos, resumo do Zabbix e a visão montada.
    """
    from app.models.unidade import DvrUnidade, Unidade
    from itgov.api.v1.cftv_monitoring import (
        SEM_UNIDADE,
        get_cached_cftv_summary,
        get_cached_historico_quedas,
        montar_visao,
    )

    todas = Unidade.query.all()
    unidades = [u for u in todas if u.ativo]
    nomes = {u.id: u.caminho for u in todas}
    filtro = _filtro_unidade(filtro_raw, unidades, SEM_UNIDADE)

    data = get_cached_cftv_summary()
    vinculos = DvrUnidade.query.all()
    # Sede = unidade raiz; o 1º nível do drill-down soma câmeras por sede
    sede_por_unidade = {u.id: (u.parent_id or u.id) for u in todas}
    visao = montar_visao(
        data,
        unidade_por_gravador={v.dvr: v.unidade_id for v in vinculos},
        unidades=nomes,
        unidade_por_loja={u.nome.lower(): u.id for u in unidades},
        filtro=filtro,
        apelidos={v.dvr: v.apelido for v in vinculos if v.apelido},
        duplicado_de={v.dvr: v.duplicado_de for v in vinculos if v.duplicado_de},
        sede_por_unidade=sede_por_unidade,
        quedas=get_cached_historico_quedas(),
    )
    # Inclui gravadores cadastrados em dvr_unidades que não possuem host no Zabbix.
    # Compara por nome normalizado (sem acento, caixa, espaço ou "_") contra nome,
    # título e apelido dos cards existentes: um registro com o nome da planilha
    # (ex.: "Shopping_Novo" para o gravador "Shopping novo") não vira card duplicado.
    gravadores_existentes = {
        _nome_normalizado(nome)
        for c in visao["cards"]
        if c["gravador"]
        for nome in (c["gravador"], c.get("titulo"), c.get("apelido"), c.get("nome_zabbix"))
        if nome
    }
    for v in vinculos:
        if (
            v.acesso != ACESSO_NUVEM
            and not v.duplicado_de
            and _nome_normalizado(v.dvr) not in gravadores_existentes
            and (
                filtro is None
                or (filtro == SEM_UNIDADE and v.unidade_id is None)
                or (isinstance(filtro, set) and v.unidade_id in filtro)
            )
        ):
            visao["cards"].append(
                {
                    "gravador": v.dvr,
                    "titulo": v.apelido or v.dvr,
                    "nome_zabbix": v.dvr,
                    "apelido": v.apelido or "",
                    "unidos": [],
                    "gravador_host": None,
                    "unidade_id": v.unidade_id,
                    "unidade": nomes.get(v.unidade_id, "") if v.unidade_id is not None else "",
                    "vendors": [v.modelo.split()[0]] if v.modelo else [],
                    "dispositivos": [],
                    "total": 0,
                    "up": 0,
                    "down": 0,
                    "nodata": 0,
                    "maint": 0,
                    "disabled": 0,
                    "up_pct": 0,
                    "modelo": v.modelo or "",
                    "serie": v.serie or "",
                    "canais_capacidade": v.canais,
                    "canais": None,
                    "inventario": [],
                }
            )
    _canais_dos_gravadores(visao, vinculos, nomes, sede_por_unidade, disparar_leitura)
    mapa = {u.id: u.nome_mapa or u.nome for u in todas}
    for c in visao["cards"]:
        c["mapa_unidade"] = mapa.get(c["unidade_id"], "") if c["unidade_id"] is not None else ""
    return _VisaoCftv(todas, unidades, nomes, filtro, vinculos, data, visao)


@bp.route("/cftv")
@login_required
@require_role("admin", "gestor", "operador", pagina="cftv")
def cftv_monitoring() -> str:
    """Render painel CFTV: cards por gravador (DVR/NVR), filtro por unidade."""
    from app.models.cftv_ip import ultimas_correcoes
    from itgov.api.v1.cftv_monitoring import DIAS_HISTORICO, SEM_UNIDADE, formatar_duracao
    from itgov.services.cftv_snmp import AUTH_PROTOCOLOS, NIVEIS, PRIV_PROTOCOLOS

    if not os.getenv("ZABBIX_URL"):
        abort(404)

    filtro_raw = request.args.get("unidade", "")
    todas, unidades, nomes, filtro, vinculos, data, visao = _visao_cftv(filtro_raw)
    nuvem = [
        {
            "dvr": v.dvr,
            "unidade": nomes.get(v.unidade_id, ""),
            "modelo": v.modelo,
            "serie": v.serie,
            "canais": v.canais,
        }
        for v in sorted(vinculos, key=lambda v: v.dvr.lower())
        if v.acesso == ACESSO_NUVEM
        and (
            filtro is None
            or (filtro == SEM_UNIDADE and v.unidade_id is None)
            or (isinstance(filtro, set) and v.unidade_id in filtro)
        )
    ]
    selecionada = next((u for u in todas if filtro_raw == str(u.id)), None)
    sede = (selecionada.parent or selecionada) if selecionada else None
    # Sem filtro: só os cards de sede, a não ser que peça todos os gravadores
    ver_gravadores = filtro is not None or request.args.get("ver") == "gravadores"
    return render_template(
        "dashboards/cftv_monitoring.html",
        data=data,
        visao=visao,
        unidades=sorted(unidades, key=lambda u: u.caminho),
        sedes=sorted((u for u in unidades if u.parent_id is None), key=lambda u: u.nome),
        sede=sede,
        filhas=sorted((f for f in sede.filhas if f.ativo), key=lambda u: u.nome) if sede else [],
        selecionada=selecionada,
        ver_gravadores=ver_gravadores,
        niveis_snmp=NIVEIS,
        auth_snmp=AUTH_PROTOCOLOS,
        priv_snmp=PRIV_PROTOCOLOS,
        gravadores=sorted(
            {c["gravador"] for c in visao["cards"] if c["gravador"]}
            | {v.dvr for v in vinculos if v.acesso != ACESSO_NUVEM}
        ),
        nuvem=nuvem,
        correcoes_ip=ultimas_correcoes() if ver_gravadores else [],
        filtro=filtro_raw if filtro is not None else "",
        dias_historico=DIAS_HISTORICO,
        agora=time.time(),
        duracao=formatar_duracao,
        tz=ZoneInfo("America/Sao_Paulo"),
    )


def _canais_dos_gravadores(
    visao: dict,
    vinculos: list[DvrUnidade],
    nomes: dict[int, str],
    sede_por_unidade: dict[int, int],
    disparar_leitura: bool = True,
) -> None:
    """Põe em cada card ``canais`` (capacidade, livres, sem vídeo) e ``inventario`` (câmeras por canal).

    Nas sedes, os canais livres; na visão, o total de câmeras analógicas.

    Dispara a leitura dos gravadores pela API Intelbras em segundo plano; a tela
    usa a última leitura guardada.
    """
    from flask import current_app

    from app.services import cftv_gravadores, cftv_verificacao
    from itgov.api.v1.cftv_monitoring import MAPA_IP_DVR

    manual = {v.dvr: v.canais for v in vinculos if v.canais}
    modelos = {v.dvr: v.modelo for v in vinculos if v.modelo}
    series = {v.dvr: v.serie for v in vinculos if v.serie}
    for v in vinculos:
        if v.apelido:
            if v.canais and v.apelido not in manual:
                manual[v.apelido] = v.canais
            if v.modelo and v.apelido not in modelos:
                modelos[v.apelido] = v.modelo
            if v.serie and v.apelido not in series:
                series[v.apelido] = v.serie

    if disparar_leitura:
        alvos = cftv_gravadores.alvos_dos_cards(visao["cards"])
        cftv_gravadores.disparar(current_app._get_current_object(), alvos)  # type: ignore[attr-defined]
    acessos = cftv_gravadores.leituras()
    cadastro = cftv_gravadores.cadastro_canais()
    verificacao = cftv_verificacao.por_gravador()
    livres_por_sede: dict[int | None, int] = {}
    for c in visao["cards"]:
        ip = (c.get("gravador_host") or {}).get("ip", "")
        dvr_key = c.get("gravador") or ""
        alvo_dvr = dvr_key
        if alvo_dvr not in modelos and ip in MAPA_IP_DVR:
            alvo_dvr = MAPA_IP_DVR[ip]

        c["modelo"] = modelos.get(alvo_dvr) or (c.get("gravador_host") or {}).get("model") or ""
        c["serie"] = series.get(alvo_dvr) or ""
        c["canais_capacidade"] = manual.get(alvo_dvr)
        c["canais"] = cftv_gravadores.canais_do_card(c, acessos.get(ip), manual.get(alvo_dvr), cadastro.get(ip))
        c["inventario"] = cftv_gravadores.inventario_do_card(c, acessos.get(ip), cadastro.get(ip), verificacao.get(ip))
        # Sem leitura nem conferência, os livres são desconhecidos: não entram na soma
        if c["canais"] and c["canais"]["livres"] is not None:
            sede = sede_por_unidade.get(c["unidade_id"], c["unidade_id"]) if c["unidade_id"] is not None else None
            livres_por_sede[sede] = livres_por_sede.get(sede, 0) + c["canais"]["livres"]
    for s in visao["sedes"]:
        s["canais_livres"] = livres_por_sede.get(s["id"])
    visao["canais_livres"] = sum(livres_por_sede.values()) if livres_por_sede else None
    visao["canais_sem_video"] = sum(len(c["canais"]["sem_video"]) for c in visao["cards"] if c.get("canais"))
    analogicas = [x for c in visao["cards"] for x in c["inventario"] if x["tipo"] == "analogica"]
    visao["analogicas"] = len(analogicas)
    visao["analogicas_sem_video"] = sum(1 for x in analogicas if x["sem_video"])


ACESSO_NUVEM = "nuvem"
INVENTARIO_COLUNAS = (
    "Unidade",
    "Gravador",
    "Canal",
    "Nome",
    "Tipo",
    "Modelo",
    "IP",
    "MAC",
    "Vídeo",
    "Imagem",
    "Gravação",
    "Status",
)
_TIPO_CAMERA = {"ip": "IP", "analogica": "Analógica", "outro": "Outro equipamento"}
_IMAGEM_CSV = {
    "ok": "ok",
    "indisponivel": "foto indisponível (gravando normalmente)",
    "sem_resposta": "sem imagem (não responde)",
    "chapada": "sem imagem (tela chapada)",
}
_GRAVACAO_CSV = {"ok": "gravando", "parada": "sem gravar", "desligada": "gravação desligada"}
_STATUS_CAMERA = {"up": "online", "down": "offline", "nodata": "sem dados", "maint": "manutenção"}


def _celula_csv(valor: object) -> object:
    """Texto que o Excel leria como fórmula (``=``, ``+``, ``-``, ``@``) ganha um apóstrofo na frente."""
    if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + valor
    return valor


@bp.route("/cftv/miniatura/<ip>/<int:canal>")
@login_required
@require_role("admin", "gestor", "operador", pagina="cftv")
def cftv_miniatura(ip: str, canal: int) -> Response:
    """Foto reduzida do canal com problema de imagem (guardada pela verificação automática)."""
    from app.models.unidade import VerificacaoCanal

    v = VerificacaoCanal.query.filter_by(ip_gravador=ip, canal=canal).first()
    if v is None or v.miniatura is None:
        abort(404)
    return Response(v.miniatura, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@bp.route("/cftv/inventario.csv")
@login_required
@require_role("admin", "gestor", "operador", pagina="cftv")
def cftv_inventario_csv() -> Response:
    """Inventário das câmeras (canal, modelo, IP, MAC) em CSV, com o mesmo filtro de unidade da página."""
    import csv
    import io

    if not os.getenv("ZABBIX_URL"):
        abort(404)
    visao = _visao_cftv(request.args.get("unidade", "")).visao
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(INVENTARIO_COLUNAS)
    for c in visao["cards"]:
        for linha in c.get("inventario") or []:
            escritor.writerow(
                _celula_csv(v)
                for v in (
                    c.get("unidade") or "",
                    c.get("titulo") or "",
                    linha["canal"],
                    linha["nome"],
                    _TIPO_CAMERA.get(linha["tipo"], ""),
                    linha["modelo"],
                    linha["ip"],
                    linha["mac"],
                    "sem vídeo" if linha["sem_video"] else ("ok" if linha["video"] == "ok" else ""),
                    _IMAGEM_CSV.get(linha["imagem"], "") or ("sem imagem (conferência)" if linha["sem_imagem"] else ""),
                    _GRAVACAO_CSV.get(linha["gravacao"], ""),
                    _STATUS_CAMERA.get(linha["status"], ""),
                )
            )
    # BOM: o Excel abre o CSV em UTF-8 com acentos
    return Response(
        "\ufeff" + saida.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=inventario-cameras.csv"},
    )


def _resumo_gravador_nuvem() -> str:
    f = request.form
    nome = f.get("nome", "").strip()
    if f.get("remover"):
        return f"CFTV: remover gravador pela nuvem {nome}"
    return f"CFTV: gravador pela nuvem {nome} ({f.get('modelo', '').strip() or 'sem modelo'}, série {f.get('serie', '').strip() or '—'})"


@bp.route("/cftv/gravador/nuvem", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
@requer_aprovacao(_resumo_gravador_nuvem)
def cftv_gravador_nuvem() -> object:
    """Cadastra, altera ou remove um gravador acessado pelo Intelbras Cloud (fora das faixas de rede)."""
    from app.extensions import db
    from app.models.unidade import DvrUnidade, Unidade

    f = request.form
    nome = " ".join(f.get("nome", "").split())
    if not nome or len(nome) > 120:
        abort(400)
    vinculo = DvrUnidade.query.filter_by(dvr=nome).first()
    if f.get("remover"):
        if vinculo is None or vinculo.acesso != ACESSO_NUVEM:
            abort(404)
        db.session.delete(vinculo)
        db.session.commit()
        log.info("cftv.gravador_nuvem_removido", gravador=nome, user=current_user.email)
        flash(f"{nome} removido.", "success")
        return _voltar_cftv()
    unidade_raw = f.get("unidade_id", "").strip()
    unidade_id = int(unidade_raw) if unidade_raw.isdigit() else None
    if unidade_id is not None:
        alvo = db.session.get(Unidade, unidade_id)
        if alvo is None or not alvo.ativo:
            abort(400)
    if vinculo is not None and vinculo.acesso != ACESSO_NUVEM:
        flash(f"{nome} já é um gravador da rede (com host no Zabbix).", "error")
        return _voltar_cftv()
    if vinculo is None:
        vinculo = DvrUnidade(dvr=nome, acesso=ACESSO_NUVEM)
        db.session.add(vinculo)
    vinculo.unidade_id = unidade_id
    vinculo.modelo = f.get("modelo", "").strip()[:80]
    vinculo.serie = f.get("serie", "").strip()[:40]
    canais_raw = f.get("canais", "").strip()
    vinculo.canais = int(canais_raw) if canais_raw.isdigit() else None
    db.session.commit()
    log.info("cftv.gravador_nuvem", gravador=nome, unidade_id=unidade_id, user=current_user.email)
    flash(f"{nome} salvo como gravador pela nuvem.", "success")
    return _voltar_cftv()


def _voltar_cftv() -> object:
    """Redireciona de volta para /cftv mantendo o filtro do formulário."""
    return redirect(url_for("dashboards.cftv_monitoring", unidade=request.form.get("filtro") or None))


def _vinculo_dvr(gravador: str) -> DvrUnidade:
    """Vínculo do gravador, criado (sem unidade) se ainda não existir."""
    from app.extensions import db
    from app.models.unidade import DvrUnidade

    vinculo = DvrUnidade.query.filter_by(dvr=gravador).first()
    if vinculo is None:
        vinculo = DvrUnidade(dvr=gravador)
        db.session.add(vinculo)
    return vinculo


@bp.route("/cftv/gravador/nome", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
@requer_aprovacao(
    lambda: (
        f"CFTV: renomear gravador {request.form.get('gravador', '')} para “{request.form.get('apelido', '').strip() or 'nome do Zabbix'}”"
    )
)
def cftv_gravador_nome() -> object:
    """Renomeia um gravador na página /cftv (só admin; vazio volta ao nome do Zabbix)."""
    from app.extensions import db

    gravador = request.form.get("gravador", "").strip()
    apelido = " ".join(request.form.get("apelido", "").split())
    if not gravador or len(apelido) > 120:
        abort(400)
    vinculo = _vinculo_dvr(gravador)
    vinculo.apelido = apelido
    db.session.commit()
    log.info("cftv.gravador_nome", gravador=gravador, apelido=apelido, user=current_user.email)
    flash(
        f"{gravador} agora aparece como “{apelido}”." if apelido else f"{gravador} voltou ao nome do Zabbix.", "success"
    )
    return _voltar_cftv()


@bp.route("/cftv/padronizar-senha", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
@requer_aprovacao(lambda: f"CFTV: padronizar a senha de {request.form.get('host', '')} ({request.form.get('ip', '')})")
def cftv_padronizar_senha() -> object:
    """Troca a senha de um equipamento CFTV para a padrão (só admin; passa pela fila de aprovação).

    Só age onde já temos acesso (credencial aceita, tag ``cftv_cred``); em ``recusada``
    não há como trocar remotamente — precisa reset físico/console.
    """
    from app.services.cftv_credencial import padronizar_senha

    host = request.form.get("host", "").strip()
    ip = request.form.get("ip", "").strip()
    vendor = request.form.get("vendor", "").strip()
    cred_atual = request.form.get("cred_atual", "").strip()
    if not host or not ip:
        abort(400)
    resultado = padronizar_senha(host=host, ip=ip, vendor=vendor, cred_atual=cred_atual)
    flash(f"{host}: {resultado['detalhe']}", "success" if resultado["status"] == "ok" else "error")
    return _voltar_cftv()


@bp.route("/cftv/retestar-senha", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
def cftv_retestar_senha() -> object:
    """Depois do reset físico/console, testa a senha padrão uma vez e libera o equipamento.

    Sem fila de aprovação: só faz um login de leitura (nada muda no equipamento).
    """
    from app.services.cftv_credencial import retestar_padrao

    host = request.form.get("host", "").strip()
    ip = request.form.get("ip", "").strip()
    if not host or not ip:
        abort(400)
    resultado = retestar_padrao(host=host, ip=ip, vendor=request.form.get("vendor", "").strip())
    flash(f"{host}: {resultado['detalhe']}", "success" if resultado["status"] == "ok" else "error")
    return _voltar_cftv()


@bp.route("/cftv/gravador/canais", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
@requer_aprovacao(
    lambda: (
        f"CFTV: gravador {request.form.get('gravador', '')} com {request.form.get('canais', '').strip() or 'canais lidos do gravador'}"
    )
)
def cftv_gravador_canais() -> object:
    """Informa à mão quantos canais o gravador tem (vazio volta a ler do gravador)."""
    from app.extensions import db

    gravador = request.form.get("gravador", "").strip()
    bruto = request.form.get("canais", "").strip()
    if not gravador or (bruto and (not bruto.isdigit() or not 0 < int(bruto) <= 256)):
        abort(400)
    vinculo = _vinculo_dvr(gravador)
    vinculo.canais = int(bruto) if bruto else None
    db.session.commit()
    log.info("cftv.gravador_canais", gravador=gravador, canais=vinculo.canais, user=current_user.email)
    flash(f"{gravador}: {bruto} canais." if bruto else f"{gravador}: canais voltam a ser lidos do gravador.", "success")
    return _voltar_cftv()


def _resumo_snmp() -> str:
    f = request.form
    versao = "v2c" if f.get("snmp_versao") == "2" else "v3"
    if f.get("novo"):
        return f"CFTV: cadastrar gravador novo {f.get('gravador', '')} — {f.get('snmp_ip', '')}, {versao}"
    return f"CFTV: SNMP do gravador {f.get('gravador', '')} — {f.get('snmp_ip', '')}, {versao}"


@bp.route("/cftv/gravador/snmp", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
@requer_aprovacao(_resumo_snmp)
def cftv_gravador_snmp() -> object:
    """Grava IP e SNMP (v2c/v3) de um gravador no Zabbix; cria o host se não existir (só admin).

    As senhas vão direto para macros secretas do host no Zabbix; em branco,
    mantém as que já estão lá. Com ``novo`` (formulário "Cadastrar novo
    gravador"), recusa nome que já existe e grava a unidade escolhida.
    """
    import requests
    from pydantic import ValidationError

    from app.extensions import db
    from app.models.unidade import Unidade
    from itgov.api.v1.cftv_monitoring import invalidar_cache_cftv
    from itgov.services.cftv_snmp import ConfigSnmp, GravadorJaExisteError, aplicar

    f = request.form
    gravador = f.get("gravador", "").strip()
    novo = bool(f.get("novo"))
    if novo and not gravador:
        flash("Informe o nome do gravador novo.", "error")
        return _voltar_cftv()
    if not gravador or len(gravador) > 120:
        abort(400)
    unidade_raw = f.get("unidade_id", "").strip()
    unidade_id = int(unidade_raw) if novo and unidade_raw.isdigit() else None
    if unidade_id is not None:
        alvo = db.session.get(Unidade, unidade_id)
        if alvo is None or not alvo.ativo:
            abort(400)
    try:
        cfg = ConfigSnmp(
            ip=f.get("snmp_ip", "").strip(),
            porta=f.get("snmp_porta") or 161,
            versao=f.get("snmp_versao", ""),
            community=f.get("snmp_community", ""),
            usuario=f.get("snmp_usuario", ""),
            nivel=f.get("snmp_nivel") or 2,
            auth_protocolo=f.get("snmp_auth_protocolo") or 1,
            auth_senha=f.get("snmp_auth_senha", ""),
            priv_protocolo=f.get("snmp_priv_protocolo") or 1,
            priv_senha=f.get("snmp_priv_senha", ""),
        )
    except ValidationError as exc:
        motivos = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
        flash(f"SNMP de {gravador} não foi salvo: {motivos}.", "error")
        return _voltar_cftv()
    try:
        res = aplicar(gravador, cfg, so_criar=novo)
    except GravadorJaExisteError:
        flash(f"Já existe um gravador {gravador} no Zabbix: ajuste o SNMP no card dele.", "error")
        return _voltar_cftv()
    except (RuntimeError, requests.RequestException) as exc:
        log.warning("cftv.gravador_snmp_falhou", gravador=gravador, erro=str(exc)[:200])
        flash(f"O Zabbix recusou o SNMP de {gravador}: {exc}", "error")
        return _voltar_cftv()
    if unidade_id is not None:
        _vinculo_dvr(gravador).unidade_id = unidade_id
        db.session.commit()
    invalidar_cache_cftv()
    log.info("cftv.gravador_snmp", gravador=gravador, criado=res.criado, versao=cfg.versao, user=current_user.email)
    msg = f"{gravador} {'cadastrado no Zabbix' if res.criado else 'atualizado no Zabbix'} ({cfg.ip}, SNMP v{'2c' if cfg.versao == '2' else '3'})."
    if res.itens_verificados:
        msg += f" Pedi a checagem de {res.itens_verificados} itens SNMP agora; o status aparece em até 1 minuto."
    flash(msg, "success")
    if res.senhas_faltando:
        flash(f"Falta informar: {', '.join(res.senhas_faltando)} — sem isso o Zabbix usa a credencial global.", "info")
    return _voltar_cftv()


@bp.route("/cftv/gravador/duplicado", methods=["POST"])
@login_required
@require_role("admin", pagina="cftv")
@requer_aprovacao(
    lambda: (
        f"CFTV: unir gravador {request.form.get('gravador', '')} a {request.form.get('duplicado_de')}"
        if request.form.get("duplicado_de")
        else f"CFTV: separar gravador {request.form.get('gravador', '')}"
    )
)
def cftv_gravador_duplicado() -> object:
    """Marca um gravador como duplicado de outro (só admin; vazio desfaz).

    O duplicado deixa de ter card próprio: seus dispositivos entram no card do
    principal. Nada é apagado no Zabbix.
    """
    from app.extensions import db
    from app.models.unidade import DvrUnidade
    from itgov.api.v1.cftv_monitoring import resolver_principal

    gravador = request.form.get("gravador", "").strip()
    principal = request.form.get("duplicado_de", "").strip()
    if not gravador or len(principal) > 120:
        abort(400)
    if principal:
        mapa = {v.dvr: v.duplicado_de for v in DvrUnidade.query.all() if v.duplicado_de}
        mapa[gravador] = principal
        # Recusa A→A e ciclos (A→B→A): o principal não pode levar de volta a este
        if resolver_principal(principal, mapa) == gravador or principal == gravador:
            flash("Não dá para unir: o principal escolhido já é duplicado deste gravador.", "error")
            return _voltar_cftv()
    vinculo = _vinculo_dvr(gravador)
    vinculo.duplicado_de = principal
    db.session.commit()
    log.info("cftv.gravador_duplicado", gravador=gravador, duplicado_de=principal, user=current_user.email)
    if principal:
        flash(f"{gravador} foi unido a {principal}.", "success")
    else:
        flash(f"{gravador} voltou a ter card próprio.", "success")
    return _voltar_cftv()


@bp.route("/cftv/gravador", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="cftv")
@requer_aprovacao(_resumo_gravador_unidade)
def cftv_gravador_unidade() -> object:
    """Define a unidade de um gravador (DVR/NVR) a partir do card na página /cftv."""
    from app.extensions import db
    from app.models.unidade import DvrUnidade, Unidade

    gravador = request.form.get("gravador", "").strip()
    unidade_raw = request.form.get("unidade_id", "").strip()
    if not gravador:
        abort(400)
    unidade_id = int(unidade_raw) if unidade_raw.isdigit() else None
    if unidade_id is not None:
        alvo = db.session.get(Unidade, unidade_id)
        # Inativa não aparece no seletor do card: o próximo "Salvar" apagaria o vínculo
        if alvo is None or not alvo.ativo:
            abort(400)

    vinculo = DvrUnidade.query.filter_by(dvr=gravador).first()
    if vinculo is None:
        vinculo = DvrUnidade(dvr=gravador)
        db.session.add(vinculo)
    vinculo.unidade_id = unidade_id
    db.session.commit()
    log.info("cftv.gravador_unidade", gravador=gravador, unidade_id=unidade_id, user=current_user.email)
    flash(f"Unidade de {gravador} atualizada.", "success")
    return redirect(url_for("dashboards.cftv_monitoring", unidade=request.form.get("filtro") or None))


@bp.route("/unidades")
@login_required
@require_role("admin", "gestor", "operador", pagina="unidades")
def unidades_list() -> str:
    """Lista as unidades (sites) em árvore, com CNPJ, endereço e faixas de IP."""
    from app.models.unidade import Unidade

    raizes = Unidade.query.filter_by(parent_id=None).order_by(Unidade.nome).all()
    return render_template("dashboards/unidades.html", raizes=raizes)


@bp.route("/unidades/nova", methods=["GET", "POST"])
@bp.route("/unidades/<int:unidade_id>/editar", methods=["GET", "POST"])
@login_required
@require_role("admin", "gestor", pagina="unidades", nivel="alterar")
@requer_aprovacao(_resumo_unidade)
def unidade_form(unidade_id: int | None = None) -> object:
    """Formulário de criação/edição de unidade (nome, pai, faixas de IP, endereço e logo)."""
    from app.extensions import db
    from app.models.unidade import (
        LOGO_MAX_BYTES,
        UFS,
        DvrUnidade,
        Unidade,
        normalizar_cep,
        normalizar_cnpj,
        normalizar_uf,
        parse_faixas,
        tipo_logo,
    )

    unidade = db.session.get(Unidade, unidade_id) if unidade_id else None
    if unidade_id and unidade is None:
        abort(404)
    # Hierarquia de dois níveis: só raízes podem ser pai, e nunca a própria unidade
    pais = [
        u for u in Unidade.query.filter_by(parent_id=None).order_by(Unidade.nome) if not unidade or u.id != unidade.id
    ]

    def _render() -> str:
        return render_template("dashboards/unidade_form.html", unidade=unidade, pais=pais, ufs=sorted(UFS))

    if request.method == "GET":
        return _render()

    if request.form.get("action") == "delete" and unidade:
        if unidade.filhas:
            flash("Remova ou mova as unidades filhas antes de excluir.", "error")
            return _render()
        DvrUnidade.query.filter_by(unidade_id=unidade.id).update({"unidade_id": None})
        db.session.delete(unidade)
        db.session.commit()
        log.info("unidade.removida", unidade=unidade.nome, user=current_user.email)
        flash("Unidade removida.", "success")
        return redirect(url_for("dashboards.unidades_list"))

    nome = request.form.get("nome", "").strip()
    parent_raw = request.form.get("parent_id", "").strip()
    parent_id = int(parent_raw) if parent_raw.isdigit() else None
    if not nome:
        flash("Nome é obrigatório.", "error")
        return _render()
    if parent_id is not None and parent_id not in {p.id for p in pais}:
        flash("Unidade pai inválida.", "error")
        return _render()
    if unidade and parent_id is not None and unidade.filhas:
        flash("Uma unidade com filhas não pode virar filha de outra.", "error")
        return _render()
    arquivo = request.files.get("logo")
    try:
        faixas = parse_faixas(request.form.get("faixas_ip", ""))
        cnpj = normalizar_cnpj(request.form.get("cnpj", ""))
        cep = normalizar_cep(request.form.get("cep", ""))
        uf = normalizar_uf(request.form.get("uf", ""))
        # Um byte além do limite basta para tipo_logo() recusar o arquivo.
        logo = arquivo.read(LOGO_MAX_BYTES + 1) if arquivo and arquivo.filename else None
        logo_mime = tipo_logo(logo) if logo is not None else None
    except ValueError as exc:
        flash(str(exc), "error")
        return _render()
    duplicada = Unidade.query.filter_by(nome=nome, parent_id=parent_id).first()
    if duplicada and (not unidade or duplicada.id != unidade.id):
        flash(f"Já existe a unidade {nome} neste nível.", "error")
        return _render()

    if unidade is None:
        unidade = Unidade(nome=nome)
        db.session.add(unidade)
    unidade.nome = nome
    unidade.parent_id = parent_id
    unidade.faixas_ip = "\n".join(faixas)
    unidade.cnpj = cnpj
    unidade.endereco = request.form.get("endereco", "").strip()[:200]
    unidade.cep = cep
    unidade.cidade = request.form.get("cidade", "").strip()[:120]
    unidade.uf = uf
    unidade.nome_mapa = " ".join(request.form.get("nome_mapa", "").split())[:120]
    if logo is not None:
        unidade.logo, unidade.logo_mime = logo, logo_mime
    elif "remover_logo" in request.form:
        unidade.logo, unidade.logo_mime = None, None
    unidade.ativo = "ativo" in request.form or unidade_id is None
    db.session.commit()
    log.info("unidade.salva", unidade=unidade.caminho, faixas=len(faixas), user=current_user.email)
    flash("Unidade salva.", "success")
    return redirect(url_for("dashboards.unidades_list"))


@bp.route("/unidades/<int:unidade_id>/logo")
@login_required
@require_role("admin", "gestor", "operador", pagina="unidades")
def unidade_logo(unidade_id: int) -> Response:
    """Serve o logo da unidade guardado no banco (404 quando não há)."""
    from app.extensions import db
    from app.models.unidade import Unidade

    unidade = db.session.get(Unidade, unidade_id)
    if unidade is None or not unidade.logo or not unidade.logo_mime:
        abort(404)
    resp = Response(unidade.logo, mimetype=unidade.logo_mime)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


# Mapa de Câmeras (serviço nativo mapa-cameras.service, porta 8080) é servido
# pelo nginx em /mapa-cameras/, protegido por auth_request contra a rota abaixo.
MAPA_CAMERAS_ROLES: tuple[str, ...] = ("admin", "gestor")
MAPA_CAMERAS_PROXY_PATH = "/mapa-cameras/"


@bp.route("/cameras")
@login_required
@require_role(*MAPA_CAMERAS_ROLES, pagina="mapa_cameras")
def mapa_cameras() -> str:
    """Render o Mapa de Câmeras embutido (iframe) na dashboard.

    ``?unidade=<nome>`` abre o mapa já filtrado na unidade (nome como está no MapaCameras).
    """
    from urllib.parse import urlencode

    unidade = request.args.get("unidade", "").strip()[:120]
    url = f"{MAPA_CAMERAS_PROXY_PATH}?{urlencode({'unidade': unidade})}" if unidade else MAPA_CAMERAS_PROXY_PATH
    return render_template("dashboards/mapa_cameras.html", mapa_url=url)


@bp.route("/cameras/auth")
def mapa_cameras_auth() -> tuple[str, int]:
    """Subrequest do nginx (auth_request) que libera o proxy do Mapa de Câmeras.

    Não usa ``login_required``/``require_role``: o handler global de 401
    responde 302 para /login, e auth_request só aceita 2xx/401/403 (o resto
    vira 500 no nginx). Por isso o status é devolvido direto.

    Returns:
        204 quando o usuário logado pode ver o Mapa de Câmeras (perfil ou
        ajuste de permissão), 401 sem sessão, 403 sem permissão.
    """
    if not current_user.is_authenticated:
        return "", 401
    if not current_user.pode("mapa_cameras", "ver", MAPA_CAMERAS_ROLES):
        log.warning("mapa_cameras_access_denied", user_id=current_user.get_id(), role=current_user.role)
        return "", 403
    return "", 204


@bp.route("/cameras/dispositivos-rede")
@login_required
@require_role(*MAPA_CAMERAS_ROLES, pagina="mapa_cameras")
def mapa_cameras_dispositivos() -> object:
    """Dispositivos de rede da unidade (sem celulares) para o botão do Mapa de Câmeras.

    ``?unidade=<nome>``: nome da unidade no MapaCameras (``nome_mapa``) ou o nome dela.

    Returns:
        JSON ``{unidade, dispositivos, celulares, analogicas}``; 404 se a unidade não existe.
        Câmera analógica vem sem IP, com ``analogica`` e ``chave`` (``<ip do gravador>#<canal>``).
    """
    from flask import jsonify

    from app.models.unidade import CanalCftv, Unidade
    from app.services import cftv_gravadores, classificacoes
    from app.services.inventario_rede import inventario
    from app.services.mapa_dispositivos import CanalConferido, analogicas_dos_gravadores, dispositivos_da_unidade
    from itgov.api.v1.rede_descoberta import aplicar_classificacoes
    from itgov.api.v1.rede_monitoring import get_cached_rede_summary

    nome = " ".join(request.args.get("unidade", "").split()).lower()
    todas = Unidade.query.all()
    unidades = [u for u in todas if u.ativo]
    unidade = next((u for u in unidades if (u.nome_mapa or "").lower() == nome), None) or next(
        (u for u in unidades if u.nome.lower() == nome), None
    )
    if unidade is None:
        return jsonify({"erro": "unidade não encontrada no dashboard"}), 404
    classes = classificacoes.carregar()
    hosts = aplicar_classificacoes(get_cached_rede_summary().get("hosts", []), classificacoes.regras(classes))
    # Todos os canais marcam o gravador; só o canal com câmera traz o IP dela
    canais = [
        CanalConferido(c.ip_gravador, c.canal, c.ip_camera if c.situacao == "ativo" else "")
        for c in CanalCftv.query.all()
    ]
    leituras = cftv_gravadores.leituras()
    dados = dispositivos_da_unidade(
        hosts,
        faixas=[(u.id, f) for u in unidades for f in u.faixas],
        ids_unidade=unidade.ids_subarvore(),
        canais=canais,
        inventario=inventario(leituras, hosts),
        analogicas=analogicas_dos_gravadores(leituras, cftv_gravadores.cadastro_canais()),
    )
    log.info(
        "mapa_cameras.dispositivos",
        unidade=unidade.nome,
        total=len(dados["dispositivos"]),
        analogicas=dados["analogicas"],
        user=current_user.email,
    )
    return jsonify({"unidade": unidade.nome_mapa or unidade.nome, **dados})


@bp.route("/network")
@login_required
def network_redirect():
    return redirect(url_for("dashboards.rede_monitoring"))


def _nome_normalizado(nome: str) -> str:
    """Reduz um nome de gravador às letras e dígitos, sem acento e em minúsculas.

    Args:
        nome: nome como está no Zabbix, na planilha ou em ``dvr_unidades``.

    Returns:
        A chave de comparação (``"Shopping_praça cancelas"`` → ``"shoppingpracacancelas"``).
    """
    sem_acento = unicodedata.normalize("NFKD", nome or "").encode("ascii", "ignore").decode()
    return "".join(ch for ch in sem_acento.lower() if ch.isalnum())


def _filtro_unidade(raw: str, unidades: list, sem_unidade: str) -> set[int] | str | None:
    """Converte ``?unidade=`` em ids aceitos (unidade + filhas), ``sem_unidade`` ou None."""
    if raw == sem_unidade:
        return sem_unidade
    if raw.isdigit():
        selecionada = next((u for u in unidades if u.id == int(raw)), None)
        return selecionada.ids_subarvore() if selecionada else None
    return None


def _listar_ativos() -> list[dict]:
    """Ativos vivos do inventário como dicts (sessão fechada ao retornar).

    Falha no banco de ativos não derruba as páginas de rede: devolve lista vazia.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from itgov.db.session import get_session
    from itgov.services.ativo_service import AtivoService

    try:
        with get_session() as session:
            return [
                {
                    "id": str(a.id),
                    "nome": a.nome,
                    "tipo": a.tipo,
                    "criticidade": a.criticidade,
                    "ambiente": a.ambiente,
                    "owner": a.owner,
                    "metadata": a.metadata_ or {},
                    "created_at": a.created_at,
                }
                for a in AtivoService(session).list(limit=10000)
            ]
    except SQLAlchemyError as exc:
        log.warning("ativos.listagem_falhou", erro=str(exc))
        return []


@bp.route("/rede")
@login_required
@require_role("admin", "gestor", "operador", pagina="rede")
def rede_monitoring() -> str:
    """Render painel de rede: fila de revisão dos hosts descobertos pelo nmap."""
    from app.models.unidade import Unidade
    from app.services import classificacoes
    from itgov.api.v1.rede_descoberta import (
        SIGLA_TIPO,
        aplicar_classificacoes,
        faixas_fora_da_varredura,
        resumo_por_unidade,
        sigla_unidade,
    )
    from itgov.api.v1.rede_monitoring import (
        SEM_UNIDADE,
        STATUS_CADASTRADO,
        STATUS_NOVO,
        STATUS_RECENTE,
        get_cached_rede_summary,
        get_latencia,
        montar_descobertos,
    )
    from itgov.models.ativo import rotulos_tipo
    from itgov.services import m365_pessoas

    if not os.getenv("ZABBIX_URL"):
        abort(404)

    todas = Unidade.query.all()
    unidades = [u for u in todas if u.ativo]
    filtro_raw = request.args.get("unidade", "")
    filtro = _filtro_unidade(filtro_raw, unidades, SEM_UNIDADE)
    status = request.args.get("status", "")
    if status not in (STATUS_NOVO, STATUS_CADASTRADO, STATUS_RECENTE):
        status = ""
    classes = classificacoes.carregar()
    labels = rotulos_tipo()
    tipo = request.args.get("tipo", "")
    if tipo not in labels:
        tipo = ""

    data = get_cached_rede_summary()
    hosts = aplicar_classificacoes(data.get("hosts", []), classificacoes.regras(classes))
    ativos_por_ip = {a["metadata"]["ip"]: a for a in _listar_ativos() if a["metadata"].get("ip")}
    faixas = [(u.id, f) for u in unidades for f in u.faixas]
    nomes = {u.id: u.caminho for u in todas}
    revisao = montar_descobertos(
        hosts,
        faixas=faixas,
        ativos_por_ip=ativos_por_ip,
        unidades=nomes,
        filtro_unidade=filtro,
        filtro_status=status,
        filtro_tipo=tipo,
    )
    from collections import Counter

    from app.services import rede_zabbix
    from app.services.inventario_rede import GRUPOS, casa_busca, rotulo_equipamento
    from itgov.services.zabbix_templates import templates_disponiveis

    feitas = rede_zabbix.decisoes()
    zbx = {h["ip"]: rede_zabbix.situacao(h, feitas.get(h["ip"])) for h in revisao["hosts"]}
    estados = [z["estado"] for z in zbx.values()]
    por_zabbix = {chave: sum(1 for e in estados if e in aceitos) for chave, (_, aceitos) in FILTROS_ZABBIX.items()}
    zfiltro = request.args.get("zabbix", "")
    if zfiltro in FILTROS_ZABBIX:
        aceitos = FILTROS_ZABBIX[zfiltro][1]
        revisao["hosts"] = [h for h in revisao["hosts"] if zbx[h["ip"]]["estado"] in aceitos]
        revisao["total"] = len(revisao["hosts"])
        revisao["novos"] = sum(1 for h in revisao["hosts"] if not h["ativo"])
        revisao["cadastrados"] = revisao["total"] - revisao["novos"]
        revisao["recentes"] = sum(1 for h in revisao["hosts"] if h.get("recente"))
    else:
        zfiltro = ""
    inv, grupos = _inventario_da_pagina(hosts)
    q = request.args.get("q", "").strip()[:60]
    if q:
        revisao["hosts"] = [
            h for h in revisao["hosts"] if casa_busca(h, inv.get(h["ip"]), q, labels.get(h["tipo_sugerido"], ""))
        ]
    por_grupo = Counter(grupos(h) for h in revisao["hosts"])
    aba = request.args.get("grupo", "")
    if aba in GRUPOS:
        revisao["hosts"] = [h for h in revisao["hosts"] if grupos(h) == aba]
    else:
        aba = ""
    if q or aba:
        revisao["total"] = len(revisao["hosts"])
        revisao["novos"] = sum(1 for h in revisao["hosts"] if not h["ativo"])
        revisao["cadastrados"] = revisao["total"] - revisao["novos"]
        revisao["recentes"] = sum(1 for h in revisao["hosts"] if h.get("recente"))
    return render_template(
        "dashboards/rede_monitoring.html",
        data=data,
        pessoas=m365_pessoas.obter(),
        revisao=revisao,
        inv=inv,
        q=q,
        aba=aba,
        grupos=GRUPOS,
        por_grupo=por_grupo,
        equipamento={
            h["ip"]: rotulo_equipamento(h, inv.get(h["ip"])) for h in revisao["hosts"] if grupos(h) == "gravadores"
        },
        zbx=zbx,
        zbx_auto=rede_zabbix.auto_ligado(),
        zfiltro=zfiltro,
        filtros_zabbix={chave: rotulo for chave, (rotulo, _) in FILTROS_ZABBIX.items()},
        por_zabbix=por_zabbix,
        remocoes_pendentes=_remocoes_pendentes(),
        zbx_contagem={"auto": estados.count("auto"), "sugestao": estados.count("sugestao")},
        zbx_templates=templates_disponiveis()
        if any(e != "monitorado" and e != "nao_se_aplica" for e in estados)
        else [],
        cards=resumo_por_unidade(hosts, faixas, nomes, set(ativos_por_ip)),
        latencia=get_latencia(faixas, nomes),
        faixas_fora=faixas_fora_da_varredura(
            [(u.caminho, f) for u in unidades for f in u.faixas],
            [r for dr in data.get("active_drules", []) for r in dr["ranges"]],
        ),
        siglas=[(u.nome, sigla_unidade(u.nome)) for u in unidades if u.parent_id is None],
        sigla_tipo={**SIGLA_TIPO, **classificacoes.siglas(classes)},
        unidades=sorted(unidades, key=lambda u: u.caminho),
        filtro=filtro_raw if filtro is not None else "",
        status=status,
        tipo=tipo,
        tipo_labels=labels,
        classificacoes=classes,
        sem_faixas=not any(u.faixas for u in unidades),
    )


def _inventario_da_pagina(hosts: list[dict[str, Any]]) -> tuple[dict[str, Any], Any]:
    """Inventário por IP e a função que diz a aba (gravadores, câmeras, outros) de cada host.

    Gravadores e câmeras vêm do que os gravadores Intelbras informam e da
    conferência do CFTV; o resto, da classificação da descoberta.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from app.models.unidade import CanalCftv
    from app.services import cftv_gravadores
    from app.services.inventario_rede import grupo, inventario
    from itgov.services import acronis_inventario

    leituras = cftv_gravadores.leituras()
    computadores = acronis_inventario.obter_inventario()
    inv = inventario(leituras, hosts, computadores.computadores if computadores else None)
    try:
        canais = CanalCftv.query.all()
    except SQLAlchemyError as exc:
        log.warning("rede.canais_cftv_falhou", erro=str(exc)[:200])
        canais = []
    gravadores = set(leituras) | {c.ip_gravador for c in canais}
    cameras = {c.ip_camera for c in canais if c.ip_camera} | {ip for ip, i in inv.items() if i.gravador_ip}
    return inv, lambda h: grupo(h, inv.get(h["ip"]), gravadores, cameras)


@bp.route("/rede/cadastrar", methods=["GET", "POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(lambda: f"Rede: cadastrar ativo {request.form.get('ip') or request.args.get('ip', '')}")
def rede_cadastrar_ativo() -> object:
    """Cadastra um host descoberto como ativo de rede, já com tipo e unidade sugeridos."""
    from sqlalchemy import select

    from app.models.unidade import Unidade
    from app.services import classificacoes
    from itgov.api.v1.rede_descoberta import aplicar_classificacoes, sigla_unidade, sugerir_nome
    from itgov.api.v1.rede_monitoring import host_descoberto, unidade_do_ip
    from itgov.db.session import get_session
    from itgov.models.ativo import AMBIENTES_VALIDOS, CRITICIDADES_VALIDAS, rotulos_tipo
    from itgov.models.db.ativo import AtivoDB
    from itgov.services.ativo_service import AtivoDuplicateError, AtivoService

    ip = (request.values.get("ip") or "").strip()
    host = host_descoberto(ip) if ip else None
    if host is None:
        abort(404)
    classes = classificacoes.carregar()
    host = aplicar_classificacoes([host], classificacoes.regras(classes))[0]
    labels = rotulos_tipo()
    ativos = _listar_ativos()
    if any(a["metadata"].get("ip") == ip for a in ativos):
        flash(f"{ip} já está cadastrado como ativo.", "error")
        return redirect(url_for("dashboards.ativos_rede"))

    unidades = sorted((u for u in Unidade.query.all() if u.ativo), key=lambda u: u.caminho)
    tipo = host["tipo_sugerido"] if host["tipo_sugerido"] in labels else "outro"
    unidade_id = unidade_do_ip(ip, [(u.id, f) for u in unidades for f in u.faixas])
    unidade_ip = next((u for u in unidades if u.id == unidade_id), None)
    # Nome no padrão SIGLA-TIPO-NNN (sigla da unidade raiz); o nome visto na rede vai para a descrição
    raiz = unidade_ip.caminho.split(" / ")[0] if unidade_ip else ""
    visto = host.get("ia_nome") or (host["hostname"] if host["hostname"] != ip else "")
    sugestao = {
        "nome": sugerir_nome(tipo, sigla_unidade(raiz), (a["nome"] for a in ativos), classificacoes.siglas(classes)),
        "tipo": tipo,
        "unidade_id": unidade_id,
        "criticidade": "media",
        "ambiente": "prod",
        "descricao": visto or "",
    }

    def _render(valores: dict) -> str:
        return render_template(
            "dashboards/ativo_rede_form.html",
            host=host,
            valores=valores,
            unidades=unidades,
            tipo_labels=labels,
            criticidades=sorted(CRITICIDADES_VALIDAS),
            ambientes=sorted(AMBIENTES_VALIDOS),
        )

    if request.method == "GET":
        # Volta do "+ Novo tipo…": o tipo recém-criado vem escolhido e o que já foi digitado é mantido
        tipo_novo = request.args.get("tipo", "")
        if tipo_novo in labels and tipo_novo != tipo:
            sugestao["tipo"] = tipo_novo
            sugestao["nome"] = sugerir_nome(
                tipo_novo, sigla_unidade(raiz), (a["nome"] for a in ativos), classificacoes.siglas(classes)
            )
        for campo in ("nome", "unidade_id", "criticidade", "ambiente", "descricao"):
            if request.args.get(campo):
                sugestao[campo] = request.args[campo].strip()
        return _render(sugestao)

    valores = {k: (request.form.get(k) or "").strip() for k in sugestao}
    unidade = next((u for u in unidades if str(u.id) == valores["unidade_id"]), None)
    metadata: dict[str, object] = {
        "ip": ip,
        "mac": host["mac"],
        "fabricante": host["vendor"],
        "portas": host["portas"],
        "origem": "descoberta_rede",
        "tipo_sugerido": host["tipo_sugerido"],
        "unidade_id": unidade.id if unidade else None,
        "unidade": unidade.caminho if unidade else "",
    }
    if valores["descricao"]:
        metadata["descricao"] = valores["descricao"]
    payload = {
        "nome": valores["nome"],
        "tipo": valores["tipo"],
        "ambiente": valores["ambiente"],
        "criticidade": valores["criticidade"],
        "owner": current_user.email,
        "tags": ["descoberta-rede", valores["tipo"]],
        "metadata": metadata,
    }
    try:
        with get_session() as session:
            svc = AtivoService(session)
            try:
                svc.create(payload)
            except AtivoDuplicateError:
                # (nome, tipo) é único mesmo após soft delete: recadastro reativa o removido
                existente = session.execute(
                    select(AtivoDB).where(AtivoDB.nome == valores["nome"], AtivoDB.tipo == valores["tipo"])
                ).scalar_one()
                if existente.deleted_at is None:
                    raise
                svc.upsert(payload)
    except AtivoDuplicateError:
        flash(f"Já existe um ativo {valores['nome']} do tipo {valores['tipo']}.", "error")
        return _render(valores)
    except ValueError as exc:  # ValidationError do Pydantic herda de ValueError
        flash(f"Dados inválidos: {exc}", "error")
        return _render(valores)

    log.info("rede.ativo_cadastrado", ip=ip, tipo=valores["tipo"], unidade=metadata["unidade"], user=current_user.email)
    flash(f"{valores['nome']} cadastrado como ativo.", "success")
    return redirect(url_for("dashboards.rede_monitoring", status="novos"))


@bp.route("/rede/classificacoes", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(lambda: f"Rede: nova classificação {request.form.get('rotulo', '').strip()}")
def rede_classificacao_criar() -> object:
    """Cadastra uma classificação de dispositivo (tipo novo, sigla e palavras-chave)."""
    from sqlalchemy.exc import SQLAlchemyError

    from app.extensions import db
    from app.models.rede import ClassificacaoDispositivo
    from app.services import classificacoes

    rotulo = (request.form.get("rotulo") or "").strip()
    sigla = (request.form.get("sigla") or "").strip().upper()
    palavras = ", ".join(p.strip() for p in (request.form.get("palavras") or "").split(",") if p.strip())[:500]
    voltar = _voltar_ao_cadastro()
    erro = classificacoes.validar(rotulo, sigla, classificacoes.carregar())
    if erro:
        flash(erro, "error")
        return redirect(voltar() if voltar else url_for("dashboards.rede_monitoring"))
    chave = classificacoes.chave_de(rotulo)
    db.session.add(
        ClassificacaoDispositivo(
            chave=chave, rotulo=rotulo, sigla=sigla, palavras=palavras, criado_por=current_user.email
        )
    )
    try:
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        log.warning("rede.classificacao_falhou", erro=str(exc))
        flash("Não foi possível salvar a classificação.", "error")
        return redirect(voltar() if voltar else url_for("dashboards.rede_monitoring"))
    log.info("rede.classificacao_criada", chave=chave, sigla=sigla, user=current_user.email)
    flash(f"Classificação {rotulo} ({sigla}) cadastrada.", "success")
    if voltar:
        return redirect(voltar(chave))
    return redirect(url_for("dashboards.rede_monitoring", tipo=chave))


def _voltar_ao_cadastro() -> Callable[..., str] | None:
    """Monta a volta para o cadastro do ativo quando o tipo novo foi criado de lá.

    O formulário "+ Novo tipo…" do cadastro manda ``voltar_ip`` e o que já foi
    digitado (``c_nome``, ``c_unidade_id``...). Só aceita IP válido, para não virar
    redirecionamento aberto.

    Returns:
        Função que recebe a chave do tipo (opcional) e devolve a URL do cadastro,
        ou ``None`` se o pedido não veio do cadastro.
    """
    import ipaddress

    ip = (request.form.get("voltar_ip") or "").strip()
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return None
    campos = {
        c: request.form.get(f"c_{c}", "").strip()[:500]
        for c in ("nome", "unidade_id", "criticidade", "ambiente", "descricao")
        if request.form.get(f"c_{c}", "").strip()
    }

    def _url(tipo: str = "") -> str:
        extra = {"tipo": tipo} if tipo else {}
        return url_for("dashboards.rede_cadastrar_ativo", ip=ip, **campos, **extra)

    return _url


@bp.route("/rede/classificacoes/<chave>/remover", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(lambda chave: f"Rede: remover classificação {chave}")
def rede_classificacao_remover(chave: str) -> object:
    """Remove uma classificação; ativos já cadastrados com ela continuam com o tipo."""
    from sqlalchemy.exc import SQLAlchemyError

    from app.extensions import db
    from app.models.rede import ClassificacaoDispositivo

    item = db.session.get(ClassificacaoDispositivo, chave)
    if item is None:
        abort(404)
    db.session.delete(item)
    try:
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        log.warning("rede.classificacao_remocao_falhou", chave=chave, erro=str(exc))
        flash("Não foi possível remover a classificação.", "error")
        return redirect(url_for("dashboards.rede_monitoring"))
    log.info("rede.classificacao_removida", chave=chave, user=current_user.email)
    flash(f"Classificação {item.rotulo} removida.", "success")
    return redirect(url_for("dashboards.rede_monitoring"))


@bp.route("/rede/zabbix/auto", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(
    lambda: f"Rede: {'ligar' if request.form.get('ligar') == '1' else 'desligar'} monitoramento automático no Zabbix"
)
def rede_zabbix_auto() -> object:
    """Liga ou desliga a criação automática de hosts no Zabbix."""
    from app.services import rede_zabbix

    ligar = request.form.get("ligar") == "1"
    rede_zabbix.definir_auto(ligar)
    log.info("rede.zabbix_auto", ligado=ligar, user=current_user.email)
    flash(
        "Monitoramento automático ligado: os dispositivos com template certo entram no Zabbix na próxima atualização."
        if ligar
        else "Monitoramento automático desligado.",
        "success",
    )
    return redirect(url_for("dashboards.rede_monitoring"))


@bp.route("/rede/zabbix/<ip>/monitorar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(lambda ip: f"Rede: monitorar {ip} no Zabbix com {request.form.get('template', '')}")
def rede_zabbix_monitorar(ip: str) -> object:
    """Cria o host no Zabbix com o template escolhido (ou troca o template de um host do dashboard)."""
    import requests as _requests

    from app.services import classificacoes, rede_zabbix
    from itgov.api.v1.rede_descoberta import aplicar_classificacoes
    from itgov.api.v1.rede_monitoring import host_descoberto
    from itgov.services.zabbix_templates import sugerir, templates_disponiveis

    host = host_descoberto(ip)
    if host is None:
        abort(404)
    host = aplicar_classificacoes([host], classificacoes.regras(classificacoes.carregar()))[0]
    template = (request.form.get("template") or "").strip()
    sugestao = sugerir(host)
    if template not in templates_disponiveis():
        flash(f"Template {template or '(vazio)'} não existe no Zabbix.", "error")
        return redirect(url_for("dashboards.rede_monitoring", tipo=request.form.get("tipo") or None))
    usa_sugestao = sugestao is not None and sugestao.template == template
    grupo = sugestao.grupo if sugestao else "Dispositivos de rede"
    interface = (sugestao.interface if usa_sugestao else None) or ("snmp" if "snmp" in template.lower() else "agente")
    try:
        rede_zabbix.monitorar(host, template, grupo, interface, "confirmado", current_user.email)
    except (_requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
        flash(f"Zabbix recusou: {exc}", "error")
        return redirect(url_for("dashboards.rede_monitoring", tipo=request.form.get("tipo") or None))
    log.info("rede.zabbix_monitorar", ip=ip, template=template, user=current_user.email)
    flash(f"{ip} monitorado no Zabbix com {template}.", "success")
    return redirect(url_for("dashboards.rede_monitoring", tipo=request.form.get("tipo") or None))


@bp.route("/rede/zabbix/<ip>/recusar", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(lambda ip: f"Rede: não monitorar {ip} no Zabbix")
def rede_zabbix_recusar(ip: str) -> object:
    """Marca o IP como "não monitorar": não volta a ser sugerido nem criado sozinho."""
    from app.services import rede_zabbix

    rede_zabbix.registrar(ip, "recusado", por=current_user.email)
    log.info("rede.zabbix_recusar", ip=ip, user=current_user.email)
    flash(f"{ip} não será monitorado no Zabbix.", "success")
    return redirect(url_for("dashboards.rede_monitoring", tipo=request.form.get("tipo") or None))


@bp.route("/rede/zabbix/<ip>/remover", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="rede", nivel="alterar")
@requer_aprovacao(lambda ip: f"Rede: tirar {ip} ({request.form.get('nome') or 'sem nome'}) do monitoramento do Zabbix")
def rede_zabbix_remover(ip: str) -> object:
    """Apaga do Zabbix o host criado pelo dashboard e marca o IP como "não monitorar"."""
    import requests as _requests

    from app.services import rede_zabbix

    try:
        hostid = rede_zabbix.remover(ip, current_user.email)
    except (_requests.RequestException, RuntimeError, ValueError) as exc:
        flash(f"Não foi possível tirar {ip} do Zabbix: {exc}", "error")
        return redirect(url_for("dashboards.rede_monitoring", zabbix=request.form.get("zabbix") or None))
    log.info("rede.zabbix_remover", ip=ip, hostid=hostid, user=current_user.email)
    flash(f"{ip} saiu do Zabbix e não será mais monitorado.", "success")
    return redirect(url_for("dashboards.rede_monitoring", zabbix=request.form.get("zabbix") or None))


def _remocoes_pendentes() -> set[str]:
    """IPs com pedido de "tirar do Zabbix" esperando o super admin."""
    import json

    from app.models.aprovacao import PENDENTE, Solicitacao

    pedidos = Solicitacao.query.filter_by(status=PENDENTE, endpoint="dashboards.rede_zabbix_remover").all()
    return {str(json.loads(p.view_args_json or "{}").get("ip", "")) for p in pedidos}


# Filtro "Zabbix" da página Rede → estados de ``rede_zabbix.situacao`` que entram
FILTROS_ZABBIX: dict[str, tuple[str, frozenset[str]]] = {
    "no_zabbix": ("No Zabbix", frozenset({"monitorado", "pelo_dashboard"})),
    "dashboard": ("Incluídos pelo dashboard", frozenset({"pelo_dashboard"})),
    "fora": ("Fora do Zabbix", frozenset({"auto", "sugestao", "recusado", "erro", "nao_se_aplica"})),
}


@bp.route("/ativos-rede")
@login_required
@require_role("admin", "gestor", "operador", pagina="ativos_rede")
def ativos_rede() -> str:
    """Topologia da rede e ativos do inventário separados por unidade, com filtro por unidade e tipo."""
    from app.models.unidade import Unidade
    from app.services import classificacoes
    from itgov.api.v1.rede_monitoring import SEM_UNIDADE, get_cached_rede_summary
    from itgov.api.v1.rede_topologia import layout_geral, montar_topologia
    from itgov.models.ativo import rotulos_tipo
    from itgov.services.fortigate_api import configurados, get_cached_fortigates

    todas = Unidade.query.all()
    unidades = [u for u in todas if u.ativo]
    nomes = {u.id: u.caminho for u in todas}
    filtro_raw = request.args.get("unidade", "")
    filtro = _filtro_unidade(filtro_raw, unidades, SEM_UNIDADE)
    tipo = request.args.get("tipo", "")
    classificacoes.carregar()

    grupos: dict[str, list[dict]] = {}
    for a in _listar_ativos():
        uid = a["metadata"].get("unidade_id")
        if filtro == SEM_UNIDADE and uid is not None:
            continue
        if isinstance(filtro, set) and uid not in filtro:
            continue
        if tipo and a["tipo"] != tipo:
            continue
        grupos.setdefault(nomes.get(uid, "") if uid else "", []).append(a)

    secoes = [(nome or "Sem unidade", sorted(itens, key=lambda a: a["nome"].lower())) for nome, itens in grupos.items()]
    secoes.sort(key=lambda s: (s[0] == "Sem unidade", s[0]))
    topologia = montar_topologia(
        get_cached_fortigates() if configurados()[0] else [],
        configurados()[1],
        get_cached_rede_summary().get("hosts", []) if os.getenv("ZABBIX_URL") else [],
    )
    return render_template(
        "dashboards/ativos_rede.html",
        topologia=topologia,
        mapa=layout_geral(topologia),
        secoes=secoes,
        total=sum(len(i) for _, i in secoes),
        unidades=sorted(unidades, key=lambda u: u.caminho),
        filtro=filtro_raw if filtro is not None else "",
        tipo=tipo,
        tipo_labels=rotulos_tipo(),
    )


@bp.route("/ativos-rede/<uuid:ativo_id>/remover", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="ativos_rede")
@requer_aprovacao(lambda ativo_id: f"Rede: remover ativo {ativo_id}")
def ativo_rede_remover(ativo_id: UUID) -> object:
    """Remove (soft delete) um ativo do inventário."""
    from itgov.db.session import get_session
    from itgov.services.ativo_service import AtivoNotFoundError, AtivoService

    try:
        with get_session() as session:
            AtivoService(session).delete(ativo_id)
    except AtivoNotFoundError:
        abort(404)
    log.info("rede.ativo_removido", ativo_id=str(ativo_id), user=current_user.email)
    flash("Ativo removido.", "success")
    return redirect(url_for("dashboards.ativos_rede"))


@bp.route("/links")
@login_required
@require_role("admin", "gestor", "operador", pagina="links")
def links_manager() -> str:
    """Render gerenciador de links WAN/Internet."""
    from itgov.api.v1.links_manager import get_cached_links
    from itgov.services.fortigate_api import configurados, get_cached_fortigates
    from itgov.services.fortinet_service import get_cached_fortinet

    data = get_cached_links()
    # Zabbix (template FortiGate by HTTP) + leitura direta pela API; a API vale quando há as duas
    pela_api = get_cached_fortigates()
    nomes_api = {fw["name"] for fw in pela_api}
    fortinet = [fw for fw in get_cached_fortinet() if fw["name"] not in nomes_api] + pela_api
    return render_template(
        "dashboards/links_manager.html",
        data=data,
        fortinet=fortinet,
        fortigate_pendentes=configurados()[1],
    )


@bp.route("/links/novo", methods=["GET", "POST"])
@bp.route("/links/<int:link_id>/editar", methods=["GET", "POST"])
@login_required
@require_role("admin", "gestor", pagina="links", nivel="alterar")
@requer_aprovacao(_resumo_link)
def link_form(link_id: int | None = None) -> str:
    """Formulario de criacao e edicao de links WAN."""
    from app.extensions import db
    from app.models.link import LINK_TYPES, Link
    from itgov.api.v1.links_manager import invalidar_cache

    link = Link.query.get(link_id) if link_id else None
    if link_id and not link:
        abort(404)

    if request.method == "POST":
        action = request.form.get("action", "save")

        if action == "delete" and link:
            db.session.delete(link)
            db.session.commit()
            invalidar_cache()
            flash("Link removido.", "success")
            return redirect(url_for("dashboards.links_manager"))

        ip = request.form.get("ip", "").strip()
        name = request.form.get("name", "").strip()
        if not ip or not name:
            flash("IP e nome sao obrigatorios.", "error")
            return render_template("dashboards/link_form.html", link=link, link_types=LINK_TYPES)

        # Verificar IP duplicado (exceto o proprio)
        existing = Link.query.filter_by(ip=ip).first()
        if existing and (not link or existing.id != link.id):
            flash(f"IP {ip} ja esta cadastrado.", "error")
            return render_template("dashboards/link_form.html", link=link, link_types=LINK_TYPES)

        bw_raw = request.form.get("bandwidth_mbps", "").strip()
        bw = float(bw_raw) if bw_raw else None

        if link:
            link.name = name
            link.ip = ip
            link.cidr = request.form.get("cidr", ip).strip() or ip
            link.provider = request.form.get("provider", "").strip()
            link.circuit_id = request.form.get("circuit_id", "").strip()
            link.link_type = request.form.get("link_type", "dedicado")
            link.bandwidth_mbps = bw
            link.notes = request.form.get("notes", "").strip()
            link.active = "active" in request.form
        else:
            link = Link(
                name=name,
                ip=ip,
                cidr=request.form.get("cidr", ip).strip() or ip,
                provider=request.form.get("provider", "").strip(),
                circuit_id=request.form.get("circuit_id", "").strip(),
                link_type=request.form.get("link_type", "dedicado"),
                bandwidth_mbps=bw,
                notes=request.form.get("notes", "").strip(),
                active=True,
            )
            db.session.add(link)

        db.session.commit()
        invalidar_cache()
        flash("Link salvo com sucesso.", "success")
        return redirect(url_for("dashboards.links_manager"))

    return render_template("dashboards/link_form.html", link=link, link_types=LINK_TYPES)


@bp.route("/pillars/<string:pillar_id>")
@login_required
@require_role("admin", "gestor", "visualizador", pagina="pilares")
def pillar_detail(pillar_id: str) -> str:
    """Render drill-down page for a single pillar.

    Args:
        pillar_id: One of the five pillar identifiers.
    """
    if pillar_id not in _VALID_PILLAR_IDS:
        abort(404)

    data = _get_governance()
    pillar = next(
        (p for p in data.get("pillars", []) if p["id"] == pillar_id),
        None,
    )
    if pillar is None:
        abort(404)

    from app.services.plano_melhoria import montar_plano

    return render_template("dashboards/pillar_detail.html", pillar=pillar, governance=data, plano=montar_plano(pillar))


@bp.route("/pmo")
@login_required
@require_role("admin", "gestor", "visualizador", pagina="pmo")
def pmo_dashboard() -> str:
    """Render PMO — Projetos de TI (ClickUp + score manual)."""
    from itgov.api.v1.pmo_clickup import get_cached_pmo

    data = get_cached_pmo()
    return render_template("dashboards/pmo_dashboard.html", data=data)


@bp.route("/relatorios")
@login_required
@require_role("admin", "gestor", pagina="relatorios")
def relatorios() -> str:
    """Render o catálogo de relatórios (executivo, temáticos e personalizado)."""
    from app.services.relatorios import CATALOGO, SECOES

    return render_template("dashboards/relatorios_catalogo.html", catalogo=CATALOGO, secoes=SECOES)


@bp.route("/relatorios/executivo")
@login_required
@require_role("admin", "gestor", pagina="relatorios")
def relatorio_executivo() -> str:
    """Render o relatório executivo — score dos pilares e PMO."""
    from itgov.api.v1.pmo_clickup import get_cached_pmo

    pmo = get_cached_pmo()
    gov = _get_governance()
    return render_template("dashboards/relatorios.html", pmo=pmo, governance=gov)


@bp.route("/relatorios/<chave>")
@login_required
@require_role("admin", "gestor", pagina="relatorios")
def relatorio(chave: str) -> str | Response:
    """Render um relatório do catálogo ou o personalizado (``?secao=``); ``?formato=csv`` baixa o CSV.

    Relatório com seções do CFTV aceita ``?unidade=`` (id, ``sem`` ou vazio), o mesmo filtro da página CFTV.
    """
    from app.models.unidade import Unidade
    from app.services.relatorios import (
        CATALOGO,
        SECOES,
        SECOES_POR_UNIDADE,
        gerar_csv,
        montar_relatorio,
        secoes_do_relatorio,
    )
    from itgov.api.v1.cftv_monitoring import SEM_UNIDADE

    secoes = request.args.getlist("secao")
    if chave not in CATALOGO and chave != "personalizado":
        abort(404)
    if chave == "personalizado" and not any(s in SECOES for s in secoes):
        flash("Escolha pelo menos uma seção para o relatório personalizado.", "error")
        return redirect(url_for("dashboards.relatorios"))
    por_unidade = any(s in SECOES_POR_UNIDADE for s in secoes_do_relatorio(chave, secoes))
    unidade_raw = request.args.get("unidade", "") if por_unidade else ""
    unidades = sorted((u for u in Unidade.query.all() if u.ativo), key=lambda u: u.caminho) if por_unidade else []
    nome_unidade = (
        "Sem unidade"
        if unidade_raw == SEM_UNIDADE
        else next((u.caminho for u in unidades if str(u.id) == unidade_raw), "")
    )
    if not nome_unidade:
        unidade_raw = ""
    rel = montar_relatorio(
        chave,
        secoes,
        visao_cftv=(lambda: _visao_cftv(unidade_raw).visao) if por_unidade and os.getenv("ZABBIX_URL") else None,
        unidade=nome_unidade,
    )
    if request.args.get("formato") == "csv":
        nome = f"relatorio-{chave}-{rel.gerado_em:%Y%m%d-%H%M}.csv"
        return Response(
            "\ufeff" + gerar_csv(rel),  # BOM: o Excel abre os acentos certos
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename={nome}"},
        )
    return render_template(
        "dashboards/relatorio.html",
        rel=rel,
        secoes_escolhidas=secoes,
        unidades=unidades,
        unidade=unidade_raw,
        sem_unidade=SEM_UNIDADE,
    )


@bp.route("/licenses")
@login_required
@require_role("admin", "gestor", pagina="licencas")
def m365_licenses() -> str:
    """Render painel de Licenças M365 — uso vs disponível + custos manuais."""
    from app.services import acronis_triggers
    from itgov.api.v1.m365_licenses import get_licenses_summary
    from itgov.services import acronis_licencas

    data = get_licenses_summary()
    cota = next((c for c in acronis_triggers.painel().get("categorias", []) if c.get("chave") == "cota"), None)
    acronis = acronis_licencas.obter()
    return render_template(
        "dashboards/m365_licenses.html",
        data=data,
        acronis=acronis,
        acronis_lido=acronis.atualizado_em.astimezone(_TZ_LOCAL).strftime("%H:%M") if acronis else "",
        acronis_carregando=acronis_licencas.carregando(),
        acronis_sem_licenca=(cota or {}).get("maquinas", []),
    )


@bp.route("/licenses/update", methods=["POST"])
@login_required
@require_role("admin", "gestor", pagina="licencas")
@requer_aprovacao(
    lambda: f"Licenças: alterar custo/dados de {(request.get_json(silent=True) or {}).get('sku_name', '?')}"
)
def m365_licenses_update():
    """Salvar custo/renovação de uma SKU (JSON POST)."""

    from flask import jsonify, request

    from itgov.api.v1.m365_licenses import _load_costs, save_costs

    try:
        payload = request.get_json(force=True)
        sku = payload.get("sku_name", "")
        if not sku:
            return jsonify({"ok": False, "error": "sku_name obrigatório"}), 400
        costs = _load_costs()
        if sku not in costs:
            costs[sku] = {}
        # vazio = sem valor de contrato → a tela usa o preço de lista (estimado)
        costs[sku]["cost_per_unit_brl"] = float(payload.get("cost_per_unit_brl") or 0)
        costs[sku]["renewal_date"] = str(payload.get("renewal_date", ""))
        costs[sku]["billing_cycle"] = str(payload.get("billing_cycle", "monthly"))
        costs[sku]["notes"] = str(payload.get("notes", ""))
        if "friendly_name" in payload:
            costs[sku]["friendly_name"] = str(payload["friendly_name"])
        save_costs(costs)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.route("/triggers")
@login_required
@require_role("admin", "gestor", "operador", pagina="triggers")
def zabbix_triggers() -> str:
    """Render painel de Triggers Zabbix — abas Em aberto e Resolvidos."""
    from itgov.api.v1.zabbix_triggers import get_cached_resolved, get_cached_triggers

    if not os.getenv("ZABBIX_URL"):
        abort(404)

    data = get_cached_triggers()
    resolved = get_cached_resolved() if data.get("enabled") else {"items": [], "truncated": False, "days": 7}
    return render_template(
        "dashboards/zabbix_triggers.html", data=data, resolved=resolved, **_triggers_abas(data, resolved["items"])
    )


def _fmt_local(dt: datetime) -> str:
    """Formata um datetime do banco (UTC, às vezes sem tzinfo no SQLite) em Brasília."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(_TZ_LOCAL).strftime("%d/%m %H:%M")


def _triggers_abas(data: dict, resolved: list[dict]) -> dict:
    """Separa os problemas em "Em aberto" e "Resolvidos" usando as marcas locais.

    Problema ativo marcado no dashboard vai para Resolvidos com
    ``still_active=True`` (o Zabbix ainda não normalizou); os resolvidos pelo
    Zabbix ganham o autor da marca, quando houver.
    """
    from app.models.trigger_resolucao import TriggerResolucao

    problems: list[dict] = data.get("problems", [])
    ids = [p["eventid"] for p in problems] + [r["eventid"] for r in resolved]
    marcas = (
        {m.eventid: m for m in TriggerResolucao.query.filter(TriggerResolucao.eventid.in_(ids)).all()} if ids else {}
    )

    abertos: list[dict] = []
    marcados: list[dict] = []
    for p in problems:
        marca = marcas.get(p["eventid"])
        if marca is None:
            abertos.append(p)
            continue
        marcados.append(
            {
                **p,
                "still_active": True,
                "resolved_at": _fmt_local(marca.resolvido_em),
                "resolvido_por": marca.resolvido_por,
                "nota": marca.nota,
            }
        )

    resolvidos = marcados + [
        {
            **r,
            "still_active": False,
            "resolvido_por": marcas[r["eventid"]].resolvido_por if r["eventid"] in marcas else "",
            "nota": marcas[r["eventid"]].nota if r["eventid"] in marcas else "",
        }
        for r in resolved
    ]
    return {"abertos": abertos, "resolvidos": resolvidos}


@bp.route("/m365")
@login_required
@require_role("admin", "gestor", pagina="m365")
def m365_overview() -> str:
    """Render painel de Governança M365 — KPIs, pilares, checklist e consoles."""
    from app.services.influxdb_provider import InfluxDBMetricsProvider
    from app.services.m365_governanca import obter_painel
    from itgov.api.v1.governance_security_alerts import get_cached_security_alerts_summary
    from itgov.api.v1.m365_licenses import get_licenses_summary
    from itgov.api.v1.zabbix_triggers import get_cached_triggers
    from itgov.services.dns_check_service import get_email_security_summary
    from itgov.services.m365_uso import obter_uso

    provider = InfluxDBMetricsProvider()

    # Secure Score
    ss_rows = provider._query(f"""
from(bucket: "{provider._bucket_raw}")
  |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "gov_m365_secure_score")
  |> last()
  |> keep(columns: ["_field", "_value"])
""")
    secure_score: dict = {r["_field"]: r["_value"] for r in ss_rows}

    # Entra / MFA
    entra_rows = provider._query(f"""
from(bucket: "{provider._bucket_raw}")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "gov_entra_summary")
  |> last()
  |> keep(columns: ["_field", "_value"])
""")
    entra: dict = {r["_field"]: r["_value"] for r in entra_rows}

    # Licenses
    lic = get_licenses_summary()

    # Triggers
    triggers = get_cached_triggers()

    # Security Alerts Defender (>24h)
    security_alerts = get_cached_security_alerts_summary()

    # DNS check — DMARC / SPF / DKIM
    _tenant_domain = os.getenv("M365_TENANT_DOMAIN", "")
    dns_check = get_email_security_summary(_tenant_domain) if _tenant_domain else {}

    # Soft-deleted mailboxes (COBIT BAI09)
    mb_rows = provider._query(f"""
from(bucket: "{provider._bucket_raw}")
  |> range(start: -25h)
  |> filter(fn: (r) => r._measurement == "gov_exchange_mailbox")
  |> last()
  |> keep(columns: ["_field", "_value"])
""")
    mailbox: dict = {r["_field"]: r["_value"] for r in mb_rows}

    painel = obter_painel(lic.get("licenses", []), entra, dns_check, url_for)

    return render_template(
        "dashboards/m365_overview.html",
        painel=painel,
        secure_score=secure_score,
        entra=entra,
        licenses=lic,
        triggers=triggers,
        mailbox=mailbox,
        security_alerts=security_alerts,
        dns_check=dns_check,
        uso_apps=obter_uso() if graph_configured() else False,
    )


@bp.route("/triggers/<string:eventid>/ack", methods=["POST"])
@login_required
@require_role("admin", "gestor", "operador", pagina="triggers")
def zabbix_trigger_ack(eventid: str):
    """Acknowledge um problema no Zabbix."""
    from flask import jsonify, request

    from itgov.api.v1.zabbix_triggers import ack_problem

    payload = request.get_json(force=True) or {}
    ok = ack_problem(eventid, message=payload.get("message", ""))
    return (jsonify({"ok": True}) if ok else jsonify({"ok": False, "error": "Zabbix ack falhou"}), 200 if ok else 500)


@bp.route("/triggers/<string:eventid>/resolve", methods=["POST"])
@login_required
@require_role("admin", "gestor", "operador", pagina="triggers")
def zabbix_trigger_resolve(eventid: str) -> tuple[Response, int]:
    """Marca um problema ativo como resolvido.

    Fecha no Zabbix quando o trigger permite (``manual_close``); senão faz
    ack com mensagem e guarda a marca local, que move o problema para a aba
    Resolvidos.
    """
    from flask import jsonify
    from sqlalchemy.exc import IntegrityError

    from app.extensions import db
    from app.models.trigger_resolucao import TriggerResolucao
    from itgov.api.v1 import zabbix_triggers as zt

    if TriggerResolucao.query.filter_by(eventid=eventid).first() is not None:
        return jsonify({"ok": True}), 200

    payload = request.get_json(silent=True) or {}
    nota = str(payload.get("nota", "")).strip()[:500]

    problema = _problema_ativo(eventid)
    if problema is None:
        return jsonify({"ok": False, "error": "Problema não está mais ativo no Zabbix"}), 404

    mensagem = f"Resolvido via Governança de TI 360 por {current_user.name}"
    if nota:
        mensagem += f": {nota}"
    fechar = bool(problema.get("manual_close"))
    if not zt.resolve_problem(eventid, close=fechar, acknowledged=problema["acknowledged"], message=mensagem):
        return jsonify({"ok": False, "error": "O Zabbix recusou a operação"}), 502

    db.session.add(
        TriggerResolucao(
            eventid=eventid,
            triggerid=problema["triggerid"],
            host=problema["host"],
            name=problema["name"],
            severity=problema["severity"],
            fechado_no_zabbix=fechar,
            nota=nota,
            resolvido_por=current_user.name,
        )
    )
    try:
        db.session.commit()
    except IntegrityError:  # duplo clique: outra requisição gravou primeiro
        db.session.rollback()
    log.info("trigger.resolvido", eventid=eventid, fechado_no_zabbix=fechar, user=current_user.email)
    return jsonify({"ok": True, "fechado_no_zabbix": fechar}), 200


@bp.route("/triggers/<string:eventid>/reopen", methods=["POST"])
@login_required
@require_role("admin", "gestor", "operador", pagina="triggers")
def zabbix_trigger_reopen(eventid: str) -> tuple[Response, int]:
    """Desfaz a marca local de resolvido (volta para Em aberto se ainda ativo)."""
    from flask import jsonify

    from app.extensions import db
    from app.models.trigger_resolucao import TriggerResolucao

    marca = TriggerResolucao.query.filter_by(eventid=eventid).first()
    if marca is None:
        return jsonify({"ok": False, "error": "Problema não estava marcado como resolvido"}), 404
    if marca.fechado_no_zabbix:
        return jsonify({"ok": False, "error": "Fechado no Zabbix — não dá para reabrir por aqui"}), 409
    db.session.delete(marca)
    db.session.commit()
    log.info("trigger.reaberto", eventid=eventid, user=current_user.email)
    return jsonify({"ok": True}), 200


def _problema_ativo(eventid: str) -> dict | None:
    """Relê o Zabbix e devolve o problema ativo (ack/manual_close atuais).

    Ler do cache arriscaria um ``acknowledged`` velho: ack repetido faz o
    Zabbix recusar a operação inteira.
    """
    from itgov.api.v1 import zabbix_triggers as zt

    zt.invalidate_cache()
    return next((p for p in zt.get_cached_triggers().get("problems", []) if p["eventid"] == eventid), None)
