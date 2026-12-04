#!/usr/bin/env python3
"""
Zendesk: um chamado por incidente, fechado sozinho quando o Zabbix resolve.

O webhook oficial do Zendesk abria um chamado novo a CADA evento de problema
(external_id = eventid) e na recuperação só comentava. Em 14 dias (até
04/12/2026) foram 753 chamados para 269 triggers: 476 repetidos (63%), e
nenhum fechado automaticamente.

Troca o script do media type "Zendesk" por ``zendesk/chamado.js`` (idempotente):
  - chave do incidente = external_id ``zabbix-trigger-<triggerid>``; se já há
    chamado não fechado dessa chave, comenta nele (reabre se estava resolvido)
  - só abre chamado novo com severidade >= {$CHAMADO.SEVERIDADE.MIN}
    (padrão 4 = High; Warning/Average viram "só alerta": WhatsApp e dashboard)
  - na recuperação marca o chamado como "solved"; o Zendesk exige responsável,
    então chamado sem responsável recebe ZENDESK_ASSIGNEE_ID (padrão: o dono
    do token da API)
  - abre e resolve já no grupo "TI / Infra" com "Equipe" e "Categoria"
    preenchidas (obrigatórias para resolver; Categoria pelo tipo do host)

Mantém os parâmetros atuais (inclusive o token, que fica só no Zabbix) e soma
``min_severity``/``assignee_id``. Cria a macro global {$CHAMADO.SEVERIDADE.MIN}
(também usada pelo GDesk, script 14).

Uso:
    uv run --no-project --with zabbix-utils --with urllib3 python3 infra-setup/16_zendesk_chamado_unico.py [--dry-run]
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

_AQUI = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("whatsapp_alert_script", _AQUI / "09_create_whatsapp_alert.py")
wa = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(wa)  # type: ignore[union-attr]

import os  # noqa: E402

from zabbix_utils import ZabbixAPI  # noqa: E402
from zabbix_utils.exceptions import APIRequestError  # noqa: E402

MEDIATYPE_NAME = "Zendesk"
MACRO_MIN = "{$CHAMADO.SEVERIDADE.MIN}"
SEVERIDADE_MIN_PADRAO = "4"  # High
WEBHOOK_SCRIPT = (_AQUI / "zendesk" / "chamado.js").read_text(encoding="utf-8")

# Parâmetros que o chamado.js lê. Os de valor fixo do Zabbix são reescritos;
# os demais (zendesk_url, zendesk_token, severity_*) são mantidos como estão.
PARAMETROS_FIXOS: dict[str, str] = {
    "alert_message": "{ALERT.MESSAGE}",
    "alert_subject": "{ALERT.SUBJECT}",
    "event_id": "{EVENT.ID}",
    "event_nseverity": "{EVENT.NSEVERITY}",
    "event_source": "{EVENT.SOURCE}",
    "event_tags": "{EVENT.TAGS}",
    "event_update_status": "{EVENT.UPDATE.STATUS}",
    "event_value": "{EVENT.VALUE}",
    "trigger_id": "{TRIGGER.ID}",
    "zbxurl": "{$ZABBIX.URL}",
    "zendesk_issue_key": "{EVENT.TAGS.__zbx_zdk_issuekey}",
    "min_severity": MACRO_MIN,
    "host_groups": "{TRIGGER.HOSTGROUP.NAME}",
    "event_name": "{EVENT.NAME}",
}

# O Zendesk só resolve chamado com grupo, "Equipe" e "Categoria" (campos
# obrigatórios do formulário). IDs lidos em 04/12/2026 (grupo "TI / Infra",
# campos 29790870054036 e 29382321334036); a Categoria é escolhida no JS.
CLASSIFICACAO: dict[str, str] = {
    "group_id": "50589558960788",
    "campo_equipe": "29790870054036",
    "equipe": "_ti_/_infra",
    "campo_categoria": "29382321334036",
    "categoria_rede": "ti/infra__rede___conectividade__switch_/_ponto_de_rede",
    "categoria_impressora": "ti/infra__hardware__impressora_/_scanner",
    "categoria_servidor": "ti/infra__servidor___storage__servidor_fora_do_ar",
    "categoria_disco": "ti/infra__servidor___storage__espaço_em_disco",
    "categoria_outros": "ti/infra__manutenção_preventiva__inventário_de_ativos",
}


def montar_parametros(atuais: list[dict[str, str]], assignee_id: str) -> list[dict[str, str]]:
    """Junta os parâmetros atuais do media type com os que o chamado.js precisa.

    Args:
        atuais: Parâmetros do media type hoje (``name``/``value``).
        assignee_id: Responsável usado ao resolver chamado sem responsável ("" = não define).

    Returns:
        Lista de parâmetros ordenada por nome, sem repetição.
    """
    final: dict[str, str] = {p["name"]: p["value"] for p in atuais}
    final.update(PARAMETROS_FIXOS)
    final.update(CLASSIFICACAO)
    if assignee_id:
        final["assignee_id"] = assignee_id
    final.setdefault("zendesk_type", "incident")
    return [{"name": k, "value": final[k]} for k in sorted(final)]


def faltando(parametros: list[dict[str, str]]) -> list[str]:
    """Parâmetros obrigatórios ausentes ou vazios (zendesk_url/zendesk_token)."""
    valores = {p["name"]: p["value"] for p in parametros}
    return [k for k in ("zendesk_url", "zendesk_token") if not valores.get(k)]


def _dono_do_token(zendesk_url: str) -> str:
    """ID do usuário dono do token do .env (ZENDESK_EMAIL/ZENDESK_API_TOKEN), ou ""."""
    import base64
    import json
    import urllib.request

    email, token = os.environ.get("ZENDESK_EMAIL", ""), os.environ.get("ZENDESK_API_TOKEN", "")
    if not (email and token and zendesk_url.startswith("https://")):
        return ""
    req = urllib.request.Request(zendesk_url.rstrip("/") + "/api/v2/users/me.json")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{email}/token:{token}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return str(json.load(resp)["user"]["id"])
    except (OSError, KeyError, ValueError) as exc:
        print(f"  [--] Não consegui ler o dono do token Zendesk: {exc}")
        return ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--dry-run", action="store_true", help="só mostra o que mudaria")
    args = ap.parse_args()

    api = ZabbixAPI(url=wa.ZABBIX_URL, token=wa.ZABBIX_TOKEN, skip_version_check=True)
    print(f"Zabbix {api.api_version()} — {wa.ZABBIX_URL}")

    mts: list[dict[str, Any]] = api.mediatype.get(output="extend", filter={"name": MEDIATYPE_NAME})
    if not mts:
        sys.exit(f"[ERRO] media type '{MEDIATYPE_NAME}' não existe")
    mt = mts[0]
    url = next((p["value"] for p in mt["parameters"] if p["name"] == "zendesk_url"), "")

    assignee = os.environ.get("ZENDESK_ASSIGNEE_ID", "") or _dono_do_token(url)
    parametros = montar_parametros(mt["parameters"], assignee)
    if falta := faltando(parametros):
        sys.exit(f"[ERRO] parâmetros vazios no media type: {', '.join(falta)}")

    print(f"Media type {mt['mediatypeid']} — responsável ao resolver: {assignee or '(nenhum)'}")
    print(f"Parâmetros: {', '.join(p['name'] for p in parametros)}")
    macro = api.usermacro.get(globalmacro=True, output=["globalmacroid", "value"], filter={"macro": MACRO_MIN})
    print(f"Macro {MACRO_MIN}: {macro[0]['value'] if macro else 'será criada = ' + SEVERIDADE_MIN_PADRAO}")
    if args.dry_run:
        print("[dry-run] nada alterado")
        return

    try:
        if not macro:
            api.usermacro.createglobal(
                macro=MACRO_MIN,
                value=SEVERIDADE_MIN_PADRAO,
                description="Severidade mínima que ABRE chamado (Zendesk/GDesk): 4=High, 5=Disaster",
            )
        api.mediatype.update(
            mediatypeid=mt["mediatypeid"], script=WEBHOOK_SCRIPT, parameters=parametros, process_tags="1"
        )
    except APIRequestError as exc:
        sys.exit(f"[ERRO] {exc}")
    print("[OK] Zendesk agora abre 1 chamado por incidente e resolve na recuperação")


if __name__ == "__main__":
    main()
