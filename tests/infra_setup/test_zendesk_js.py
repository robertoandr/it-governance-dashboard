"""Testes do webhook infra-setup/zendesk/chamado.js (um chamado por incidente).

O JS roda no Node com HttpRequest/Zabbix/btoa simulados. Cada requisição
consome a próxima resposta da fila ``respostas`` e fica registrada em
``enviados`` (método, url, corpo).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

_JS = Path(__file__).resolve().parent.parent.parent / "infra-setup" / "zendesk" / "chamado.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node não instalado")

_HARNESS = r"""
const fs = require('fs');
const inp = JSON.parse(fs.readFileSync(0, 'utf8'));
const enviados = [];
let i = 0, ultimo = 200;
function HttpRequest() { this.headers = []; }
HttpRequest.prototype.addHeader = function (h) { this.headers.push(h); };
HttpRequest.prototype.setProxy = function () {};
function responder(metodo, url, corpo) {
    enviados.push({metodo: metodo, url: url, body: corpo ? JSON.parse(corpo) : null});
    const r = inp.respostas[i++] || {status: 200, body: {}};
    ultimo = r.status;
    return JSON.stringify(r.body);
}
HttpRequest.prototype.get = function (url) { return responder('GET', url); };
HttpRequest.prototype.post = function (url, b) { return responder('POST', url, b); };
HttpRequest.prototype.put = function (url, b) { return responder('PUT', url, b); };
HttpRequest.prototype.getStatus = function () { return ultimo; };
const Zabbix = {log: function () {}};
const btoa = function (s) { return Buffer.from(s).toString('base64'); };
const fn = new Function('value', 'HttpRequest', 'Zabbix', 'btoa', inp.src);
let r = null, erro = null;
try { r = fn(inp.value, HttpRequest, Zabbix, btoa); } catch (e) { erro = String(e); }
process.stdout.write(JSON.stringify({r: r, erro: erro, enviados: enviados}));
"""

URL = "https://grupogadens.zendesk.com"


def _rodar(value: dict[str, Any], respostas: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    entrada = {"src": _JS.read_text(encoding="utf-8"), "value": json.dumps(value), "respostas": respostas or []}
    saida = subprocess.run(
        ["node", "-e", _HARNESS], input=json.dumps(entrada), capture_output=True, text=True, check=True, timeout=30
    )
    return json.loads(saida.stdout)


def _evento(**extra: str) -> dict[str, Any]:
    base = {
        "zendesk_url": URL,
        "zendesk_token": "eu@x/token:abc",
        "zendesk_type": "incident",
        "zendesk_issue_key": "{EVENT.TAGS.__zbx_zdk_issuekey}",
        "alert_subject": "[Zabbix] Problema: ICMP down — SRV-01",
        "alert_message": "SRV-01 sem ping",
        "event_id": "900",
        "event_nseverity": "4",
        "event_source": "0",
        "event_tags": "origem: infra, host: SRV 01",
        "event_update_status": "0",
        "event_value": "1",
        "trigger_id": "321",
        "zbxurl": "http://172.31.50.111:5443",
        "min_severity": "4",
        "assignee_id": "77",
        "severity_high": "high",
        "severity_average": "normal",
        "severity_disaster": "urgent",
        "host_groups": "Servidores",
        "event_name": "ICMP down",
        "group_id": "500",
        "campo_equipe": "10",
        "equipe": "_ti_/_infra",
        "campo_categoria": "20",
        "categoria_rede": "cat_rede",
        "categoria_impressora": "cat_imp",
        "categoria_servidor": "cat_srv",
        "categoria_disco": "cat_disco",
        "categoria_outros": "cat_outros",
    }
    base.update(extra)
    return base


def _lista(*tickets: dict[str, Any]) -> dict[str, Any]:
    return {"status": 200, "body": {"tickets": list(tickets)}}


def test_problema_sem_chamado_aberto_cria_com_chave_do_trigger() -> None:
    saida = _rodar(_evento(), [_lista(), {"status": 201, "body": {"ticket": {"id": 5001}}}])

    assert saida["erro"] is None
    busca, criacao = saida["enviados"]
    assert busca["metodo"] == "GET"
    assert busca["url"] == f"{URL}/api/v2/tickets.json?external_id=zabbix-trigger-321"
    assert criacao["metodo"] == "POST"
    t = criacao["body"]["ticket"]
    assert t["external_id"] == "zabbix-trigger-321"
    assert t["priority"] == "high"
    assert "zabbix" in t["tags"] and "host:_srv_01" in t["tags"]
    assert "tr_events.php?triggerid=321&eventid=900" in t["comment"]["body"]
    assert json.loads(saida["r"])["tags"]["__zbx_zdk_issuekey"] == "5001"


def test_problema_repetido_comenta_no_chamado_aberto_sem_criar_outro() -> None:
    saida = _rodar(_evento(event_id="901"), [_lista({"id": 4000, "status": "open"}, {"id": 3000, "status": "closed"})])

    assert saida["erro"] is None
    assert [e["metodo"] for e in saida["enviados"]] == ["GET", "PUT"]
    put = saida["enviados"][1]
    assert put["url"].endswith("/tickets/4000.json")
    assert "Ocorreu de novo (evento 901)" in put["body"]["ticket"]["comment"]["body"]
    assert "status" not in put["body"]["ticket"]
    assert json.loads(saida["r"])["tags"]["__zbx_zdk_issuekey"] == "4000"


def test_problema_repetido_reabre_chamado_resolvido() -> None:
    saida = _rodar(_evento(), [_lista({"id": 4100, "status": "solved"})])

    assert saida["enviados"][1]["body"]["ticket"]["status"] == "open"


def test_chamado_fechado_nao_conta_e_abre_novo() -> None:
    saida = _rodar(
        _evento(), [_lista({"id": 3000, "status": "closed"}), {"status": 201, "body": {"ticket": {"id": 5002}}}]
    )

    assert [e["metodo"] for e in saida["enviados"]] == ["GET", "POST"]


@pytest.mark.parametrize("sev", ["0", "1", "2", "3"])
def test_abaixo_de_high_sem_chamado_aberto_e_so_alerta(sev: str) -> None:
    saida = _rodar(_evento(event_nseverity=sev), [_lista()])

    assert saida["erro"] is None
    assert [e["metodo"] for e in saida["enviados"]] == ["GET"]
    assert json.loads(saida["r"]) == {"tags": {}}


def test_abaixo_de_high_com_chamado_aberto_comenta() -> None:
    saida = _rodar(_evento(event_nseverity="2"), [_lista({"id": 4200, "status": "new"})])

    assert [e["metodo"] for e in saida["enviados"]] == ["GET", "PUT"]


def test_recuperacao_resolve_e_define_responsavel() -> None:
    saida = _rodar(
        _evento(event_value="0", zendesk_issue_key="5001"),
        [{"status": 200, "body": {"ticket": {"id": 5001, "status": "new", "assignee_id": None}}}],
    )

    assert saida["erro"] is None
    get, put = saida["enviados"]
    assert get["url"].endswith("/tickets/5001.json")
    t = put["body"]["ticket"]
    assert t["status"] == "solved"
    assert t["assignee_id"] == 77
    assert t["comment"]["body"].startswith("Resolvido automaticamente pelo Zabbix.")


def test_recuperacao_mantem_responsavel_existente() -> None:
    saida = _rodar(
        _evento(event_value="0", zendesk_issue_key="5001"),
        [{"status": 200, "body": {"ticket": {"id": 5001, "status": "open", "assignee_id": 12}}}],
    )

    assert "assignee_id" not in saida["enviados"][1]["body"]["ticket"]


@pytest.mark.parametrize("status", ["closed", "solved"])
def test_recuperacao_em_chamado_ja_fechado_nao_mexe(status: str) -> None:
    saida = _rodar(
        _evento(event_value="0", zendesk_issue_key="5001"),
        [{"status": 200, "body": {"ticket": {"id": 5001, "status": status}}}],
    )

    assert saida["erro"] is None
    assert [e["metodo"] for e in saida["enviados"]] == ["GET"]


def test_recuperacao_sem_tag_procura_pelo_incidente() -> None:
    # Evento que só comentou (ou chamado aberto antes da troca do script).
    saida = _rodar(_evento(event_value="0"), [_lista({"id": 4300, "status": "open", "assignee_id": None})])

    assert [e["metodo"] for e in saida["enviados"]] == ["GET", "PUT"]
    assert saida["enviados"][1]["body"]["ticket"]["status"] == "solved"


def test_recuperacao_de_so_alerta_sem_chamado_nao_faz_nada() -> None:
    saida = _rodar(_evento(event_value="0", event_nseverity="2"), [_lista()])

    assert saida["erro"] is None
    assert json.loads(saida["r"]) == {"tags": {}}


def test_atualizacao_comenta_so_com_chave() -> None:
    com = _rodar(_evento(event_update_status="1", zendesk_issue_key="5001"))
    sem = _rodar(_evento(event_update_status="1"))

    assert [e["metodo"] for e in com["enviados"]] == ["PUT"]
    assert sem["enviados"] == [] and json.loads(sem["r"]) == {"tags": {}}


def test_evento_que_nao_e_de_trigger_e_ignorado() -> None:
    saida = _rodar(_evento(event_source="3"))

    assert saida["enviados"] == [] and json.loads(saida["r"]) == {"tags": {}}


def test_erro_http_propaga() -> None:
    saida = _rodar(_evento(), [{"status": 500, "body": {"error": "boom"}}])

    assert saida["erro"] is not None and "HTTP 500" in saida["erro"]


def _categoria_criada(**extra: str) -> str:
    saida = _rodar(_evento(**extra), [_lista(), {"status": 201, "body": {"ticket": {"id": 1}}}])
    campos = {c["id"]: c["value"] for c in saida["enviados"][1]["body"]["ticket"]["custom_fields"]}
    return campos[20]


def test_criacao_vai_para_o_grupo_com_equipe_e_categoria() -> None:
    saida = _rodar(_evento(), [_lista(), {"status": 201, "body": {"ticket": {"id": 1}}}])
    t = saida["enviados"][1]["body"]["ticket"]

    assert t["group_id"] == 500
    assert {"id": 10, "value": "_ti_/_infra"} in t["custom_fields"]


@pytest.mark.parametrize(
    ("grupos", "nome", "categoria"),
    [
        ("CFTV/Cameras", "ICMP Ping: Unavailable by ICMP ping", "cat_rede"),
        ("Rede/Switches", "Interface eth0: High bandwidth usage", "cat_rede"),
        ("Impressoras", "Toner baixo", "cat_imp"),
        ("Servidores", "Free disk space is less than 10%", "cat_disco"),
        ("Zabbix servers", "Utilization of housekeeper processes over 75%", "cat_srv"),
        ("Sensores IoT", "Datacenter: temperatura acima de 22°C", "cat_outros"),
    ],
)
def test_categoria_pelo_grupo_e_nome(grupos: str, nome: str, categoria: str) -> None:
    assert _categoria_criada(host_groups=grupos, event_name=nome) == categoria


def test_resolucao_envia_grupo_e_campos_obrigatorios() -> None:
    saida = _rodar(
        _evento(event_value="0", zendesk_issue_key="5001", host_groups="Impressoras"),
        [{"status": 200, "body": {"ticket": {"id": 5001, "status": "new", "assignee_id": None}}}],
    )
    t = saida["enviados"][1]["body"]["ticket"]

    assert t["status"] == "solved" and t["group_id"] == 500
    assert {"id": 20, "value": "cat_imp"} in t["custom_fields"]


def test_sem_ids_configurados_nao_envia_campos() -> None:
    saida = _rodar(
        _evento(group_id="{$X}", campo_equipe="", campo_categoria=""),
        [_lista(), {"status": 201, "body": {"ticket": {"id": 1}}}],
    )
    t = saida["enviados"][1]["body"]["ticket"]

    assert "group_id" not in t and "custom_fields" not in t


def test_resolucao_de_chamado_assumido_mantem_grupo_e_campos() -> None:
    # Chamado que um técnico moveu para outro grupo/categoria: trocar o grupo
    # derrubaria o responsável dele e o Zendesk recusaria resolver (422).
    ticket = {
        "id": 5001,
        "status": "open",
        "assignee_id": 12,
        "group_id": 999,
        "custom_fields": [{"id": 10, "value": "outra_equipe"}, {"id": 20, "value": "outra_cat"}],
    }
    saida = _rodar(
        _evento(event_value="0", zendesk_issue_key="5001", host_groups="Impressoras"),
        [{"status": 200, "body": {"ticket": ticket}}],
    )
    t = saida["enviados"][1]["body"]["ticket"]

    assert t["status"] == "solved"
    assert "group_id" not in t and "assignee_id" not in t and "custom_fields" not in t


def test_resolucao_de_chamado_assumido_completa_so_campo_vazio() -> None:
    ticket = {
        "id": 5001,
        "status": "open",
        "assignee_id": 12,
        "group_id": 999,
        "custom_fields": [{"id": 10, "value": "outra_equipe"}, {"id": 20, "value": None}],
    }
    saida = _rodar(
        _evento(event_value="0", zendesk_issue_key="5001", host_groups="Impressoras"),
        [{"status": 200, "body": {"ticket": ticket}}],
    )
    t = saida["enviados"][1]["body"]["ticket"]

    assert "group_id" not in t
    assert t["custom_fields"] == [{"id": 20, "value": "cat_imp"}]
