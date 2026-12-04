"""Tests for infra-setup/16_zendesk_chamado_unico.py (Zendesk: um chamado por incidente)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_MODULE_PATH = Path(__file__).resolve().parent.parent.parent / "infra-setup" / "16_zendesk_chamado_unico.py"
_spec = importlib.util.spec_from_file_location("zendesk_chamado_unico", _MODULE_PATH)
zc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(zc)  # type: ignore[union-attr]

ATUAIS = [
    {"name": "zendesk_url", "value": "https://grupogadens.zendesk.com"},
    {"name": "zendesk_token", "value": "eu@x/token:segredo"},
    {"name": "zendesk_type", "value": "incident"},
    {"name": "severity_high", "value": "high"},
    {"name": "zbxurl", "value": "http://antigo"},
]


def test_mantem_token_url_e_severidades() -> None:
    p = {x["name"]: x["value"] for x in zc.montar_parametros(ATUAIS, "77")}

    assert p["zendesk_token"] == "eu@x/token:segredo"
    assert p["zendesk_url"] == "https://grupogadens.zendesk.com"
    assert p["severity_high"] == "high"


def test_soma_trigger_min_severity_e_responsavel() -> None:
    p = {x["name"]: x["value"] for x in zc.montar_parametros(ATUAIS, "77")}

    assert p["trigger_id"] == "{TRIGGER.ID}"
    assert p["min_severity"] == "{$CHAMADO.SEVERIDADE.MIN}"
    assert p["assignee_id"] == "77"
    assert p["zbxurl"] == "{$ZABBIX.URL}"  # valores do Zabbix são reescritos


def test_sem_responsavel_nao_cria_parametro_e_nao_duplica() -> None:
    lista = zc.montar_parametros([*ATUAIS, {"name": "trigger_id", "value": "x"}], "")
    nomes = [x["name"] for x in lista]

    assert "assignee_id" not in nomes
    assert len(nomes) == len(set(nomes))
    assert nomes == sorted(nomes)


def test_faltando_aponta_url_e_token_vazios() -> None:
    assert zc.faltando(zc.montar_parametros(ATUAIS, "")) == []
    assert zc.faltando(zc.montar_parametros([{"name": "zendesk_url", "value": ""}], "")) == [
        "zendesk_url",
        "zendesk_token",
    ]


def test_script_e_o_chamado_js() -> None:
    assert "zabbix-trigger-" in zc.WEBHOOK_SCRIPT
    assert zc.SEVERIDADE_MIN_PADRAO == "4"


def test_soma_grupo_equipe_e_categorias_do_zendesk() -> None:
    p = {x["name"]: x["value"] for x in zc.montar_parametros(ATUAIS, "")}

    assert p["group_id"] == "50589558960788"
    assert p["campo_equipe"] == "29790870054036" and p["equipe"] == "_ti_/_infra"
    assert p["campo_categoria"] == "29382321334036"
    assert p["host_groups"] == "{TRIGGER.HOSTGROUP.NAME}"
    assert all(
        p[f"categoria_{k}"].startswith("ti/infra__") for k in ("rede", "impressora", "servidor", "disco", "outros")
    )
