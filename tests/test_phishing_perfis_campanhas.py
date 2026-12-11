"""Gestão de perfis de envio e campanhas do GoPhish: serviço e rotas."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from itgov.services import gophish

_URL = "https://gophish-teste:3333"
_PERFIL = {
    "id": 4,
    "name": "Avisos TI",
    "interface_type": "SMTP",
    "host": "smtp.office365.com:587",
    "username": "avisos@x.com",
    "password": "senha-guardada",
    "from_address": "avisos@x.com",
    "ignore_cert_errors": True,
    "headers": [],
}


@pytest.fixture
def credenciais(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOPHISH_API_URL", _URL)
    monkeypatch.setenv("GOPHISH_API_KEY", "chave-secreta")
    monkeypatch.delenv("GOPHISH_VERIFY_TLS", raising=False)


# ── Serviço ───────────────────────────────────────────────────────────────────


@respx.mock
def test_listar_smtp_detalhado_nao_expoe_senha(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/").mock(return_value=httpx.Response(200, json=[_PERFIL, {"id": 9}]))
    perfis = gophish.listar_smtp_detalhado()
    assert [p.model_dump() for p in perfis] == [
        {
            "id": 4,
            "nome": "Avisos TI",
            "host": "smtp.office365.com:587",
            "usuario": "avisos@x.com",
            "remetente": "avisos@x.com",
        }
    ]
    assert "senha" not in json.dumps(perfis[0].model_dump())


@respx.mock
def test_atualizar_smtp_sem_senha_mantem_a_guardada(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    rota = respx.put(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    gophish.atualizar_smtp(4, "Avisos", "smtp.office365.com:587", "novo@x.com", "", "Avisos <novo@x.com>")
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["password"] == "senha-guardada"
    assert corpo["id"] == 4 and corpo["name"] == "Avisos" and corpo["from_address"] == "novo@x.com"
    assert corpo["headers"] == []  # campos que a tela não mexe são preservados


@respx.mock
def test_atualizar_smtp_com_senha_nova(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    rota = respx.put(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    gophish.atualizar_smtp(4, "Avisos", "h:587", "u@x.com", "nova", "u@x.com")
    assert json.loads(rota.calls.last.request.content)["password"] == "nova"


@respx.mock
def test_atualizar_smtp_inexistente(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/99").mock(return_value=httpx.Response(404, json={}))
    with pytest.raises(gophish.PhishingError, match="não encontrado"):
        gophish.atualizar_smtp(99, "A", "h:587", "u", "", "u@x.com")


def test_atualizar_smtp_valida_campos(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError, match="e-mail"):
        gophish.atualizar_smtp(4, "A", "h:587", "u", "", "sem-arroba")


@respx.mock
def test_excluir_smtp(credenciais: None) -> None:
    rota = respx.delete(f"{_URL}/api/smtp/5").mock(return_value=httpx.Response(200, json={"success": True}))
    gophish.excluir_smtp(5)
    assert rota.called


@respx.mock
def test_excluir_smtp_inexistente(credenciais: None) -> None:
    respx.delete(f"{_URL}/api/smtp/5").mock(return_value=httpx.Response(404, json={}))
    with pytest.raises(gophish.PhishingError):
        gophish.excluir_smtp(5)


@respx.mock
def test_testar_smtp_usa_o_perfil_pelo_nome(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    rota = respx.post(f"{_URL}/api/util/send_test_email").mock(return_value=httpx.Response(200, json={"success": True}))
    gophish.testar_smtp(4, "eu@x.com")
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["email"] == "eu@x.com" and corpo["smtp"] == {"name": "Avisos TI"}
    assert "template" not in corpo  # usa o e-mail de teste padrão, sem isca


@respx.mock
def test_testar_smtp_devolve_motivo_do_servidor(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    respx.post(f"{_URL}/api/util/send_test_email").mock(
        return_value=httpx.Response(500, json={"success": False, "message": "535 5.7.139 Authentication unsuccessful"})
    )
    with pytest.raises(gophish.PhishingError, match="535"):
        gophish.testar_smtp(4, "eu@x.com")


def test_testar_smtp_exige_destino(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError):
        gophish.testar_smtp(4, "ninguem")


@respx.mock
def test_encerrar_e_excluir_campanha(credenciais: None) -> None:
    fim = respx.get(f"{_URL}/api/campaigns/2/complete").mock(return_value=httpx.Response(200, json={}))
    apaga = respx.delete(f"{_URL}/api/campaigns/1").mock(return_value=httpx.Response(200, json={}))
    gophish.encerrar_campanha(2)
    gophish.excluir_campanha(1)
    assert fim.called and apaga.called


@respx.mock
def test_campanha_inexistente(credenciais: None) -> None:
    respx.get(f"{_URL}/api/campaigns/8/complete").mock(return_value=httpx.Response(404, json={}))
    respx.delete(f"{_URL}/api/campaigns/8").mock(return_value=httpx.Response(404, json={}))
    with pytest.raises(gophish.PhishingError):
        gophish.encerrar_campanha(8)
    with pytest.raises(gophish.PhishingError):
        gophish.excluir_campanha(8)


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("http://172.31.50.111:8080", True),
        ("http://172.31.50.111:8080/", True),
        ("www.google.com.br", False),
        ("https://www.google.com.br", False),
        ("http://172.31.50.111", False),  # porta diferente
        ("https://noc.grupogadens.com.br/acesso", False),  # outro host que o configurado
        ("javascript:alert(1)", False),
    ],
)
def test_landing_valida(url: str, ok: bool) -> None:
    assert gophish.landing_valida(url, "http://172.31.50.111:8080/") is ok


# ── Rotas ─────────────────────────────────────────────────────────────────────


def test_rotas_novas_exigem_login(factory_client) -> None:
    assert factory_client.get("/gov/cyber/phishing/smtp/lista").status_code == 302
    for caminho in (
        "/gov/cyber/phishing/smtp/4",
        "/gov/cyber/phishing/smtp/4/excluir",
        "/gov/cyber/phishing/smtp/4/teste",
        "/gov/cyber/phishing/campanhas/1/encerrar",
        "/gov/cyber/phishing/campanhas/1/excluir",
    ):
        assert factory_client.post(caminho, json={}).status_code == 302


def test_rota_lista_perfis(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gophish, "configurado", lambda: True)
    monkeypatch.setattr(
        gophish,
        "listar_smtp_detalhado",
        lambda: [gophish.PerfilSmtp(id=4, nome="A", host="h:587", usuario="u", remetente="a@x.com")],
    )
    corpo = authed_client.get("/gov/cyber/phishing/smtp/lista").get_json()
    assert corpo == {
        "ok": True,
        "perfis": [{"id": 4, "nome": "A", "host": "h:587", "usuario": "u", "remetente": "a@x.com"}],
    }


def test_rota_lista_perfis_gophish_fora(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    def falha() -> list:
        raise httpx.ConnectError("x")

    monkeypatch.setattr(gophish, "configurado", lambda: True)
    monkeypatch.setattr(gophish, "listar_smtp_detalhado", falha)
    assert authed_client.get("/gov/cyber/phishing/smtp/lista").status_code == 502


def test_rota_editar_perfil(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    chamado: list = []
    monkeypatch.setattr(gophish, "atualizar_smtp", lambda *a: chamado.append(a))
    r = authed_client.post(
        "/gov/cyber/phishing/smtp/4",
        json={"nome": "A", "host": "h:587", "usuario": "u", "senha": "", "remetente": "a@x.com"},
    )
    assert r.get_json() == {"ok": True}
    assert chamado == [(4, "A", "h:587", "u", "", "a@x.com")]


def test_rota_editar_perfil_invalido(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    def invalido(*a: object) -> None:
        raise gophish.PhishingError("Endereço de e-mail do remetente inválido.")

    monkeypatch.setattr(gophish, "atualizar_smtp", invalido)
    r = authed_client.post("/gov/cyber/phishing/smtp/4", json={})
    assert r.status_code == 400 and "e-mail" in r.get_json()["error"]


def test_rota_excluir_perfil(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    apagados: list = []
    monkeypatch.setattr(gophish, "excluir_smtp", apagados.append)
    assert authed_client.post("/gov/cyber/phishing/smtp/5/excluir").get_json() == {"ok": True}
    assert apagados == [5]


def test_rota_testar_perfil_mostra_erro_do_smtp(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    def recusa(pid: int, destino: str) -> None:
        raise gophish.PhishingError("535 5.7.139 Authentication unsuccessful")

    monkeypatch.setattr(gophish, "testar_smtp", recusa)
    r = authed_client.post("/gov/cyber/phishing/smtp/4/teste", json={"destino": "eu@x.com"})
    assert r.status_code == 400 and "535" in r.get_json()["error"]


def test_rota_testar_perfil_sem_destino_usa_email_do_login(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    destinos: list = []
    monkeypatch.setattr(gophish, "testar_smtp", lambda pid, destino: destinos.append(destino))
    corpo = authed_client.post("/gov/cyber/phishing/smtp/4/teste", json={}).get_json()
    assert corpo["ok"] and destinos and "@" in destinos[0] and corpo["destino"] == destinos[0]


def test_rota_encerrar_campanha(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    encerradas: list = []
    monkeypatch.setattr(gophish, "encerrar_campanha", encerradas.append)
    assert authed_client.post("/gov/cyber/phishing/campanhas/2/encerrar").get_json() == {"ok": True}
    assert encerradas == [2]


def test_rota_excluir_campanha(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import aprovacoes

    monkeypatch.setattr(aprovacoes, "aprovacao_ativa", lambda: False)
    apagadas: list = []
    monkeypatch.setattr(gophish, "excluir_campanha", apagadas.append)
    assert authed_client.post("/gov/cyber/phishing/campanhas/1/excluir").get_json() == {"ok": True}
    assert apagadas == [1]


def test_disparo_recusa_link_fora_da_landing(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import aprovacoes

    monkeypatch.setattr(aprovacoes, "aprovacao_ativa", lambda: False)
    monkeypatch.setenv("GOPHISH_LANDING_URL", "http://172.31.50.111:8080")
    disparos: list = []
    monkeypatch.setattr(gophish, "disparar_campanha", lambda *a, **k: disparos.append(a) or 1)
    r = authed_client.post(
        "/gov/cyber/phishing/disparar",
        json={
            "nome": "T",
            "smtp": "M365",
            "url": "www.google.com.br",
            "isca": "senha_expirando",
            "emails": ["a@x.com"],
        },
    )
    assert r.status_code == 400 and "landing" in r.get_json()["error"]
    assert disparos == []


@respx.mock
def test_criar_smtp_sem_usuario_e_direct_send_sem_senha(credenciais: None) -> None:
    rota = respx.post(f"{_URL}/api/smtp/").mock(return_value=httpx.Response(201, json={"id": 6}))
    gophish.criar_smtp("Direct Send", "x-com.mail.protection.outlook.com:25", "", "sobrou", "avisos@x.com")
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["username"] == "" and corpo["password"] == ""


@respx.mock
def test_atualizar_smtp_para_direct_send_apaga_a_senha(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    rota = respx.put(f"{_URL}/api/smtp/4").mock(return_value=httpx.Response(200, json=_PERFIL))
    gophish.atualizar_smtp(4, "Direct Send", "x-com.mail.protection.outlook.com:25", "", "", "avisos@x.com")
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["username"] == "" and corpo["password"] == ""


def test_landing_padrao_e_o_noc(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.views.dashboards import _landing_phishing_padrao

    monkeypatch.delenv("GOPHISH_LANDING_URL", raising=False)
    assert _landing_phishing_padrao() == "https://noc.grupogadens.com.br/acesso"
    assert gophish.landing_valida("https://noc.grupogadens.com.br/acesso", _landing_phishing_padrao())
