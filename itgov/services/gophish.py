"""Leitura das campanhas de phishing simulado do GoPhish para o módulo Cyber.

O GoPhish roda num container à parte: o painel admin fica preso no loopback
(acesso só por túnel SSH) e guarda os próprios dados. Aqui o dashboard só lê a
API dele (``/api/campaigns/summary``) para mostrar, na aba Cyber, quantos
clicaram e quantos reportaram cada campanha.

Config (env):

- ``GOPHISH_API_URL``: base da API, ex. ``https://127.0.0.1:3333``;
- ``GOPHISH_API_KEY``: chave da API do GoPhish;
- ``GOPHISH_VERIFY_TLS``: ``1`` para validar o certificado (padrão: não, pois
  o admin no loopback usa certificado autoassinado).

Tudo aqui é leitura: nenhuma chamada altera o GoPhish.
"""

from __future__ import annotations

import email.utils
import hashlib
import os
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog
from pydantic import BaseModel

from itgov.services import phishing_material

log = structlog.get_logger(__name__)

_TIMEOUT = httpx.Timeout(20.0)


class PhishingError(ValueError):
    """Dado inválido para montar ou disparar uma campanha."""


class CampanhaPhish(BaseModel):
    """Resumo de uma campanha de phishing simulado.

    Attributes:
        id: Identificador da campanha no GoPhish.
        nome: Nome da campanha.
        status: Situação (``In progress``, ``Completed``...).
        criada_em: Quando a campanha foi criada (ISO do GoPhish).
        lancada_em: Quando foi lançada, quando houver.
        alvos: Total de destinatários.
        enviados: E-mails enviados.
        abriram: Quantos abriram o e-mail.
        clicaram: Quantos clicaram no link.
        enviaram_dados: Quantos enviaram dados na landing page (caíram).
        reportaram: Quantos reportaram o e-mail como suspeito.
        erros: Envios com erro.
    """

    id: int
    nome: str
    status: str
    criada_em: str
    lancada_em: str | None
    alvos: int
    enviados: int
    abriram: int
    clicaram: int
    enviaram_dados: int
    reportaram: int
    erros: int

    @property
    def taxa_clique(self) -> float:
        """Fração dos alvos que clicaram (0 a 1)."""
        return self.clicaram / self.alvos if self.alvos else 0.0

    @property
    def taxa_reporte(self) -> float:
        """Fração dos alvos que reportaram o e-mail (0 a 1)."""
        return self.reportaram / self.alvos if self.alvos else 0.0


def configurado() -> bool:
    """Diz se há URL e chave da API do GoPhish no ambiente."""
    return bool(os.getenv("GOPHISH_API_URL") and os.getenv("GOPHISH_API_KEY"))


def _cliente() -> httpx.Client:
    verificar = os.getenv("GOPHISH_VERIFY_TLS", "0") == "1"
    return httpx.Client(
        base_url=os.getenv("GOPHISH_API_URL", "").rstrip("/"),
        headers={"Authorization": os.getenv("GOPHISH_API_KEY", "")},
        timeout=_TIMEOUT,
        verify=verificar,
    )


def _campanha(dado: dict[str, Any]) -> CampanhaPhish:
    stats = dado.get("stats") or {}
    lancada = dado.get("launch_date") or ""
    return CampanhaPhish(
        id=int(dado.get("id", 0)),
        nome=str(dado.get("name", "")),
        status=str(dado.get("status", "")),
        criada_em=str(dado.get("created_date", "")),
        lancada_em=lancada or None,
        alvos=int(stats.get("total", 0)),
        enviados=int(stats.get("sent", 0)),
        abriram=int(stats.get("opened", 0)),
        clicaram=int(stats.get("clicked", 0)),
        enviaram_dados=int(stats.get("submitted_data", 0)),
        reportaram=int(stats.get("email_reported", 0)),
        erros=int(stats.get("error", 0)),
    )


def listar_campanhas() -> list[CampanhaPhish]:
    """Lista as campanhas com seus números, da mais nova para a mais antiga.

    Raises:
        httpx.HTTPError: Falha de rede ou HTTP ao falar com o GoPhish.
    """
    with _cliente() as cliente:
        resp = cliente.get("/api/campaigns/summary")
        resp.raise_for_status()
        campanhas = resp.json().get("campaigns") or []
    return sorted(
        (_campanha(c) for c in campanhas),
        key=lambda c: c.criada_em,
        reverse=True,
    )


def painel() -> dict[str, Any]:
    """Dados da aba Cyber: campanhas e um resumo geral. Nunca levanta exceção.

    Returns:
        ``{"configurado", "erro", "campanhas", "resumo"}``. Em falha, ``erro``
        traz uma mensagem curta e as listas vêm vazias.
    """
    if not configurado():
        return {"configurado": False, "erro": "", "campanhas": [], "resumo": {}}
    try:
        campanhas = listar_campanhas()
    except httpx.HTTPError as exc:
        log.warning("gophish.painel_falhou", erro=f"{type(exc).__name__}: {exc}"[:200])
        return {"configurado": True, "erro": "Não deu para falar com o GoPhish agora.", "campanhas": [], "resumo": {}}

    alvos = sum(c.alvos for c in campanhas)
    clicaram = sum(c.clicaram for c in campanhas)
    reportaram = sum(c.reportaram for c in campanhas)
    resumo = {
        "campanhas": len(campanhas),
        "alvos": alvos,
        "clicaram": clicaram,
        "reportaram": reportaram,
        "caíram": sum(c.enviaram_dados for c in campanhas),
        "taxa_clique": clicaram / alvos if alvos else 0.0,
        "taxa_reporte": reportaram / alvos if alvos else 0.0,
        "atualizado_em": datetime.now(UTC).isoformat(),
    }
    return {
        "configurado": True,
        "erro": "",
        "campanhas": [
            c.model_dump() | {"taxa_clique": c.taxa_clique, "taxa_reporte": c.taxa_reporte} for c in campanhas
        ],
        "resumo": resumo,
    }


# ── Escrita: montar e disparar campanhas (gerenciado pelo dashboard) ─────────


def _existe(cliente: httpx.Client, caminho: str, nome: str) -> bool:
    """Diz se já há um objeto com esse ``name`` no GoPhish (idempotência por nome)."""
    resp = cliente.get(caminho)
    resp.raise_for_status()
    return any(item.get("name") == nome for item in resp.json() or [])


_MARCA_LANDING = "itgov-landing"
_RE_MARCA = re.compile(
    r"""<meta\s+name=["']""" + _MARCA_LANDING + r"""["']\s+content=["']([0-9a-f]+)["']""", re.IGNORECASE
)
_RE_HEAD = re.compile(r"<head[^>]*>", re.IGNORECASE)


def _com_marca(html: str) -> str:
    """O HTML com um ``<meta name="itgov-landing">`` que leva o hash do conteúdo.

    O GoPhish reformata o HTML ao salvar (``DOCTYPE`` em maiúsculas, sem quebras
    de linha, ``<meta/>``), então o texto salvo nunca é igual ao enviado. A marca
    é uma tag comum, que sobrevive a essa reformatação, e diz se a página que
    está lá é a versão atual.

    Args:
        html: HTML da landing, sem marca.
    """
    resumo = hashlib.sha256(html.encode()).hexdigest()[:16]
    meta = f'<meta name="{_MARCA_LANDING}" content="{resumo}">'
    cabeca = _RE_HEAD.search(html)
    if cabeca is None:
        return meta + html
    return html[: cabeca.end()] + meta + html[cabeca.end() :]


def _marca(html: str) -> str:
    """Hash da marca no HTML (salvo no GoPhish ou montado aqui), ou ``""`` se não tem."""
    achou = _RE_MARCA.search(html or "")
    return achou.group(1).lower() if achou else ""


def _landing_desatualizada(atual: dict[str, Any], desejada: dict[str, Any]) -> bool:
    """Diz se a landing no GoPhish difere da desejada (versão do HTML ou captura de dados).

    O HTML é comparado pela marca (:func:`_com_marca`), não pelo texto: o
    GoPhish reformata o que recebe, e a comparação direta mandava regravar a
    página (~550 KB) a cada campanha.
    """
    if any(atual.get(campo) != desejada[campo] for campo in ("capture_credentials", "capture_passwords")):
        return True
    return _marca(str(atual.get("html") or "")) != _marca(str(desejada["html"]))


def listar_smtp() -> list[str]:
    """Nomes dos perfis de envio (Sending Profiles) cadastrados no GoPhish.

    Raises:
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    with _cliente() as cliente:
        resp = cliente.get("/api/smtp/")
        resp.raise_for_status()
        return [str(p.get("name", "")) for p in resp.json() or [] if p.get("name")]


class PerfilSmtp(BaseModel):
    """Perfil de envio do GoPhish como a tela mostra (nunca leva a senha)."""

    id: int
    nome: str
    host: str
    usuario: str
    remetente: str


def listar_smtp_detalhado() -> list[PerfilSmtp]:
    """Perfis de envio com id, host, usuário e remetente, em ordem de nome.

    Raises:
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    with _cliente() as cliente:
        resp = cliente.get("/api/smtp/")
        resp.raise_for_status()
        dados = resp.json() or []
    perfis = [
        PerfilSmtp(
            id=int(p.get("id", 0)),
            nome=str(p.get("name", "")),
            host=str(p.get("host", "")),
            usuario=str(p.get("username", "")),
            remetente=str(p.get("from_address", "")),
        )
        for p in dados
        if p.get("name")
    ]
    return sorted(perfis, key=lambda p: p.nome.lower())


def _perfil_atual(cliente: httpx.Client, perfil_id: int) -> dict[str, Any]:
    """Perfil completo no GoPhish (com a senha guardada), ou ``PhishingError`` se não existe."""
    resp = cliente.get(f"/api/smtp/{int(perfil_id)}")
    if resp.status_code == 404:
        raise PhishingError("Perfil de envio não encontrado.")
    resp.raise_for_status()
    return dict(resp.json() or {})


def _sanitizar_email_remetente(remetente: str) -> str:
    """Extrai apenas o e-mail puro (sem display name, 'De:' ou < >).

    O GoPhish exige estritamente um endereço de e-mail puro (ex.:
    'avisos@empresa.com') no campo ``from_address``. Display names RFC 5322
    geram erro 500 no daemon do GoPhish.
    """
    _, addr = email.utils.parseaddr(remetente.strip())
    limpo = addr.strip() if addr else remetente.strip()
    return limpo.strip("<>").strip()


def criar_smtp(nome: str, host: str, usuario: str, senha: str, remetente: str) -> None:
    """Cria um perfil de envio (SMTP autenticado, ex.: M365).

    Args:
        nome: Nome do perfil no GoPhish.
        host: ``host:porta`` do SMTP (ex.: ``smtp.office365.com:587``).
        usuario: Usuário do SMTP. Vazio = envio sem login (Direct Send do
            M365 na porta 25, ``<dominio>.mail.protection.outlook.com:25``).
        senha: Senha (ou senha de app) do SMTP; ignorada sem usuário.
        remetente: Endereço "De" (ex.: ``avisos-ti@empresa.com``). Formatos com
            display name (ex.: ``Avisos TI <avisos-ti@empresa.com>``) são
            sanitizados para o e-mail puro, exigido pelo GoPhish.

    Raises:
        PhishingError: Campo obrigatório vazio ou e-mail inválido.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    remetente_limpo = _sanitizar_email_remetente(remetente)
    if not (nome and host and remetente_limpo):
        raise PhishingError("Nome, host e remetente são obrigatórios.")
    if "@" not in remetente_limpo:
        raise PhishingError("Endereço de e-mail do remetente inválido.")
    with _cliente() as cliente:
        resp = cliente.post(
            "/api/smtp/",
            json={
                "name": nome,
                "interface_type": "SMTP",
                "host": host,
                "username": usuario,
                "password": senha if usuario else "",
                "from_address": remetente_limpo,
                "ignore_cert_errors": True,
            },
        )
        resp.raise_for_status()
    log.info("gophish.smtp_criado", nome=nome)


def atualizar_smtp(perfil_id: int, nome: str, host: str, usuario: str, senha: str, remetente: str) -> None:
    """Atualiza um perfil de envio. Senha vazia mantém a que já está guardada.

    Args:
        perfil_id: Id do perfil no GoPhish.
        nome: Nome do perfil.
        host: ``host:porta`` do SMTP.
        usuario: Usuário do SMTP; vazio = envio sem login (Direct Send).
        senha: Senha nova; vazia mantém a atual.
        remetente: Endereço "De" (sanitizado como em :func:`criar_smtp`).

    Raises:
        PhishingError: Campo obrigatório vazio, e-mail inválido ou perfil inexistente.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    remetente_limpo = _sanitizar_email_remetente(remetente)
    if not (nome and host and remetente_limpo):
        raise PhishingError("Nome, host e remetente são obrigatórios.")
    if "@" not in remetente_limpo:
        raise PhishingError("Endereço de e-mail do remetente inválido.")
    with _cliente() as cliente:
        atual = _perfil_atual(cliente, perfil_id)
        corpo = atual | {
            "id": perfil_id,
            "name": nome,
            "interface_type": "SMTP",
            "host": host,
            "username": usuario,
            # Sem usuário (Direct Send, porta 25) não há login: senha vazia.
            "password": (senha or str(atual.get("password", ""))) if usuario else "",
            "from_address": remetente_limpo,
        }
        resp = cliente.put(f"/api/smtp/{int(perfil_id)}", json=corpo)
        resp.raise_for_status()
    log.info("gophish.smtp_atualizado", id=perfil_id, nome=nome, trocou_senha=bool(senha))


def excluir_smtp(perfil_id: int) -> None:
    """Apaga um perfil de envio.

    Raises:
        PhishingError: Perfil inexistente.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    with _cliente() as cliente:
        resp = cliente.delete(f"/api/smtp/{int(perfil_id)}")
        if resp.status_code == 404:
            raise PhishingError("Perfil de envio não encontrado.")
        resp.raise_for_status()
    log.info("gophish.smtp_excluido", id=perfil_id)


def testar_smtp(perfil_id: int, destino: str) -> str | None:
    """Manda um e-mail de teste pelo perfil, para ver o erro antes de disparar campanha.

    Usa o e-mail de teste padrão do GoPhish (sem isca, sem link rastreado).

    Args:
        perfil_id: Id do perfil de envio.
        destino: Quem recebe o teste.

    Returns:
        ``None`` se o e-mail saiu; senão o motivo dado pelo servidor de e-mail
        (ex.: ``535 5.7.139 Authentication unsuccessful``).

    Raises:
        PhishingError: Destino inválido ou perfil inexistente.
        httpx.HTTPError: Falha de rede ou HTTP ao falar com o GoPhish.
    """
    destino = destino.strip()
    if "@" not in destino:
        raise PhishingError("Informe o e-mail que vai receber o teste.")
    with _cliente() as cliente:
        perfil = _perfil_atual(cliente, perfil_id)
        resp = cliente.post(
            "/api/util/send_test_email",
            json={"email": destino, "first_name": "Teste", "smtp": {"name": perfil.get("name", "")}},
        )
        if resp.status_code >= 400:
            try:
                motivo = str((resp.json() or {}).get("message", "")).strip()
            except ValueError:
                motivo = ""
            if not motivo:
                resp.raise_for_status()
            log.info("gophish.smtp_teste_falhou", id=perfil_id, status=resp.status_code)
            return motivo[:500]
    log.info("gophish.smtp_teste_ok", id=perfil_id)
    return None


def landing_valida(url: str, padrao: str) -> bool:
    """Diz se o link da campanha aponta para a landing do GoPhish.

    Evita campanha com link trocado (ex.: ``www.google.com.br``), que leva
    quem clica para fora da simulação e não registra o clique.

    Args:
        url: Endereço informado na campanha.
        padrao: Endereço da landing configurado (``GOPHISH_LANDING_URL``).
    """
    alvo, base = urlsplit(url.strip()), urlsplit(padrao.strip())
    return alvo.scheme in ("http", "https") and bool(alvo.netloc) and alvo.netloc.lower() == base.netloc.lower()


def garantir_material(isca_id: str, url_educativa: str = "") -> None:
    """Garante que o template de e-mail e a landing da isca existem no GoPhish.

    Fluxo "opção A": a landing **é a própria página educativa**. O link do e-mail
    cai direto nela, sem tela de senha falsa; o GoPhish registra quem clicou e
    nada é digitado nem guardado (``capture_credentials`` e ``capture_passwords``
    ambos ``False``). A antiga tela de login falsa (``isca.landing_html``) deixa
    de ser usada neste fluxo, mas segue no código. A saudação usa o token
    ``{{.FirstName}}`` do GoPhish (ver
    :func:`phishing_material.educativa_html_gophish`).

    Se a landing já existe mas está diferente (HTML antigo ou captura de dados
    ligada), ela é **atualizada** no lugar, mantendo o id. Assim uma landing
    criada antes do fluxo A não continua pedindo senha. A versão é conferida
    pela marca no ``<head>`` (:func:`_com_marca`); se a página já está em dia,
    nada é reenviado.

    Args:
        isca_id: Id da isca (ver :mod:`itgov.services.phishing_material`).
        url_educativa: Mantido por compatibilidade. Como a landing já é a
            educativa, não há formulário para enviar e o redirecionamento não é
            usado; fica como destino de retaguarda.

    Raises:
        PhishingError: Isca desconhecida.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    isca = phishing_material.obter(isca_id)
    if isca is None:
        raise PhishingError("Isca de phishing desconhecida.")
    with _cliente() as cliente:
        if not _existe(cliente, "/api/templates/", isca.template_nome):
            cliente.post(
                "/api/templates/",
                json={
                    "name": isca.template_nome,
                    "subject": isca.assunto,
                    "html": isca.email_html,
                    "text": isca.email_text,
                },
            ).raise_for_status()
            log.info("gophish.template_criado", nome=isca.template_nome)
        pagina = {
            "name": isca.landing_nome,
            "html": _com_marca(phishing_material.educativa_html_gophish(isca_id)),
            "capture_credentials": False,
            "capture_passwords": False,
            "redirect_url": url_educativa,
        }
        resp = cliente.get("/api/pages/")
        resp.raise_for_status()
        atual = next((p for p in resp.json() or [] if p.get("name") == isca.landing_nome), None)
        if atual is None:
            cliente.post("/api/pages/", json=pagina).raise_for_status()
            log.info("gophish.landing_criada", nome=isca.landing_nome)
        elif _landing_desatualizada(atual, pagina):
            # Landing antiga (ex.: tela de login falsa que capturava senha) é
            # trocada pela educativa. O GoPhish lê a página pelo id a cada
            # acesso, então campanhas que já a usam passam a mostrar a nova.
            cliente.put(f"/api/pages/{atual['id']}", json=pagina | {"id": atual["id"]}).raise_for_status()
            log.info("gophish.landing_atualizada", nome=isca.landing_nome, id=atual["id"])


def _alvo(email: str, detalhes: dict[str, tuple[str, str]]) -> dict[str, str]:
    nome, posicao = detalhes.get(email.lower(), ("", ""))
    primeiro, _, resto = nome.partition(" ")
    return {"email": email, "first_name": primeiro, "last_name": resto, "position": posicao[:200]}


def criar_grupo(nome: str, emails: list[str], detalhes: dict[str, tuple[str, str]] | None = None) -> None:
    """Cria o grupo de alvos ou, se já existe um com esse nome, troca os alvos dele.

    O GoPhish recusa (409) um segundo grupo com o mesmo nome: por isso, repetir
    uma campanha com o mesmo nome atualiza o grupo em vez de falhar.

    Args:
        nome: Nome do grupo.
        emails: Endereços dos alvos (repetidos e sem ``@`` são ignorados).
        detalhes: E-mail (minúsculo) → ``(nome, departamento)``, para o nome da
            pessoa e o cargo ("position") do alvo no GoPhish.

    Raises:
        PhishingError: Sem nome ou sem nenhum e-mail válido.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    unicos = list(dict.fromkeys(e.strip() for e in emails if "@" in e))
    alvos = [_alvo(e, detalhes or {}) for e in unicos]
    if not nome or not alvos:
        raise PhishingError("Informe um nome e ao menos um e-mail válido.")
    with _cliente() as cliente:
        existentes = cliente.get("/api/groups/")
        existentes.raise_for_status()
        atual = next((g for g in existentes.json() or [] if g.get("name") == nome), None)
        if atual:
            gid = int(atual.get("id", 0))
            resp = cliente.put(f"/api/groups/{gid}", json={"id": gid, "name": nome, "targets": alvos})
        else:
            resp = cliente.post("/api/groups/", json={"name": nome, "targets": alvos})
        resp.raise_for_status()
    log.info("gophish.grupo_salvo", nome=nome, alvos=len(alvos), atualizado=bool(atual))


def disparar_campanha(nome: str, grupo: str, smtp: str, url: str, isca_id: str, quando: datetime | None = None) -> int:
    """Cria a campanha no GoPhish e já a lança, usando o material da isca.

    O template e a landing da isca devem existir (``garantir_material`` deve ter
    rodado antes com a mesma isca).

    Args:
        nome: Nome da campanha.
        grupo: Nome do grupo de alvos.
        smtp: Nome do perfil de envio.
        url: Endereço público onde a landing é servida (vai no link do e-mail).
        isca_id: Id da isca (ver :mod:`itgov.services.phishing_material`).
        quando: Quando começar a enviar (com fuso). Sem ele, envia já.

    Returns:
        Id da campanha criada.

    Raises:
        PhishingError: Campo obrigatório vazio ou isca desconhecida.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    if not (nome and grupo and smtp and url):
        raise PhishingError("Nome, grupo, perfil de envio e URL são obrigatórios.")
    isca = phishing_material.obter(isca_id)
    if isca is None:
        raise PhishingError("Isca de phishing desconhecida.")
    corpo: dict[str, Any] = {
        "name": nome,
        "template": {"name": isca.template_nome},
        "page": {"name": isca.landing_nome},
        "smtp": {"name": smtp},
        "url": url.rstrip("/"),
        "groups": [{"name": grupo}],
    }
    if quando is not None:
        if quando.tzinfo is None:
            raise PhishingError("A data de envio precisa de fuso horário.")
        corpo["launch_date"] = quando.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _cliente() as cliente:
        resp = cliente.post("/api/campaigns/", json=corpo)
        resp.raise_for_status()
        cid = int(resp.json().get("id", 0))
    log.info("gophish.campanha_disparada", nome=nome, id=cid, grupo=grupo, isca=isca.id, agendada=quando is not None)
    return cid


def encerrar_campanha(campanha_id: int) -> None:
    """Marca a campanha como concluída: o link para de registrar cliques e os resultados ficam.

    Raises:
        PhishingError: Campanha inexistente.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    with _cliente() as cliente:
        resp = cliente.get(f"/api/campaigns/{int(campanha_id)}/complete")
        if resp.status_code == 404:
            raise PhishingError("Campanha não encontrada.")
        resp.raise_for_status()
    log.info("gophish.campanha_encerrada", id=campanha_id)


def excluir_campanha(campanha_id: int) -> None:
    """Apaga a campanha e os resultados dela no GoPhish.

    Raises:
        PhishingError: Campanha inexistente.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    with _cliente() as cliente:
        resp = cliente.delete(f"/api/campaigns/{int(campanha_id)}")
        if resp.status_code == 404:
            raise PhishingError("Campanha não encontrada.")
        resp.raise_for_status()
    log.info("gophish.campanha_excluida", id=campanha_id)


# ── Resultado por pessoa ──────────────────────────────────────────────────────

# Eventos da linha do tempo do GoPhish → etapa da pessoa
_EVENTOS = {
    "Email Sent": "enviado",
    "Email Opened": "abriu",
    "Clicked Link": "clicou",
    "Submitted Data": "enviou_dados",
    "Email Reported": "reportou",
}
# Status final do alvo → etapas que ele implica (a linha do tempo pode vir cortada)
_STATUS = {
    "Email Sent": ("enviado",),
    "Email Opened": ("enviado", "abriu"),
    "Clicked Link": ("enviado", "abriu", "clicou"),
    "Submitted Data": ("enviado", "abriu", "clicou", "enviou_dados"),
}


class ResultadoPessoa(BaseModel):
    """O que uma pessoa fez na campanha.

    Attributes:
        email: E-mail do alvo.
        nome: Nome (do GoPhish; o M365 completa na tela).
        status: Status final no GoPhish (``Email Sent``, ``Clicked Link``...).
        enviado: O e-mail saiu.
        abriu: Abriu o e-mail (depende de a imagem carregar; é aproximado).
        clicou: Clicou no link.
        enviou_dados: Enviou o formulário da landing ("caiu").
        reportou: Reportou o e-mail como suspeito.
        erro: O envio falhou.
        posicao: Campo ``position`` do alvo no GoPhish: ``grupo:NOMES`` nas
            campanhas por grupo de e-mail, o departamento nas antigas.
    """

    email: str
    nome: str = ""
    status: str = ""
    posicao: str = ""
    enviado: bool = False
    abriu: bool = False
    clicou: bool = False
    enviou_dados: bool = False
    reportou: bool = False
    erro: bool = False


def montar_resultados(dado: dict[str, Any]) -> list[ResultadoPessoa]:
    """Resultado por pessoa a partir de ``/api/campaigns/{id}/results``.

    Usa a linha do tempo (cada evento marca uma etapa) e o status final do alvo.

    Args:
        dado: Corpo cru da resposta do GoPhish.

    Returns:
        Uma linha por e-mail, na ordem do GoPhish.
    """
    etapas: dict[str, set[str]] = {}
    for ev in dado.get("timeline") or []:
        etapa = _EVENTOS.get(str(ev.get("message", "")))
        email = str(ev.get("email", "")).lower()
        if etapa and email:
            etapas.setdefault(email, set()).add(etapa)
    pessoas: list[ResultadoPessoa] = []
    for r in dado.get("results") or []:
        email = str(r.get("email", "")).strip()
        if not email:
            continue
        status = str(r.get("status", ""))
        feitas = etapas.get(email.lower(), set()) | set(_STATUS.get(status, ()))
        if r.get("reported"):
            feitas.add("reportou")
        nome = " ".join(x for x in (str(r.get("first_name") or ""), str(r.get("last_name") or "")) if x)
        pessoas.append(
            ResultadoPessoa(
                email=email,
                nome=nome,
                status=status,
                posicao=str(r.get("position") or "").strip(),
                erro=status == "Error",
                **dict.fromkeys(feitas, True),
            )
        )
    return pessoas


def resultados_campanha(campanha_id: int) -> list[ResultadoPessoa]:
    """Resultado por pessoa de uma campanha (só leitura).

    Args:
        campanha_id: Id da campanha no GoPhish.

    Raises:
        PhishingError: Campanha inexistente.
        httpx.HTTPError: Falha de rede ou HTTP.
    """
    with _cliente() as cliente:
        resp = cliente.get(f"/api/campaigns/{int(campanha_id)}/results")
        if resp.status_code == 404:
            raise PhishingError("Campanha não encontrada no GoPhish.")
        resp.raise_for_status()
        return montar_resultados(resp.json() or {})
