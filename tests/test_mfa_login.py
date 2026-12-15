"""Verificação em duas etapas exigida nos acessos de fora da rede."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from pathlib import Path

import pyotp
import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import create_engine, inspect, text

from app.auth import mfa
from app.extensions import db
from app.models.user import User, garantir_colunas_mfa

FORA = {"X-Real-IP": "179.68.10.20"}
DENTRO = {"X-Real-IP": "172.29.1.50"}
EMAIL = "pytest-mfa@test.local"
SENHA = "pytest-only-not-real"
NGINX_CONF = Path(__file__).resolve().parent.parent / "docker" / "nginx" / "nginx.conf"


@pytest.fixture
def user_id(factory_app: Flask) -> Iterator[int]:
    with factory_app.app_context():
        user = User(name="Pytest MFA", email=EMAIL, role="admin")
        user.set_password(SENHA)
        db.session.add(user)
        db.session.commit()
        uid = user.id
    yield uid
    with factory_app.app_context():
        User.query.filter_by(email=EMAIL).delete()
        db.session.commit()


@pytest.fixture
def segredo(factory_app: Flask, user_id: int) -> str:
    """Usuário com o aplicativo já cadastrado."""
    with factory_app.app_context():
        user = db.session.get(User, user_id)
        valor = mfa.segredo_para_cadastro(user)
        mfa.ativar(user)
        return valor


@pytest.fixture
def cliente(factory_app: Flask) -> FlaskClient:
    return factory_app.test_client()


def _senha(c: FlaskClient, origem: dict[str, str], **extra: str):
    return c.post("/gov/login", data={"email": EMAIL, "password": SENHA, **extra}, headers=origem)


def _codigo(c: FlaskClient, codigo: str):
    return c.post("/gov/login/mfa", data={"codigo": codigo}, headers=FORA)


def _entrou(c: FlaskClient, origem: dict[str, str]) -> bool:
    return c.get("/gov/users", headers=origem).status_code == 200


def _errado(segredo: str) -> str:
    """Código que não vale em nenhum dos passos aceitos."""
    totp, agora = pyotp.TOTP(segredo), int(time.time())
    validos = {totp.at(agora + d * 30) for d in (-2, -1, 0, 1, 2)}
    return next(c for c in ("000000", "111111", "222222", "333333", "444444", "555555") if c not in validos)


@pytest.mark.parametrize(
    ("ip", "externo"),
    [
        ("127.0.0.1", False),
        ("10.41.1.5", False),
        ("172.16.0.1", False),
        ("172.31.50.111", False),
        ("192.168.0.9", False),
        ("172.32.0.1", True),
        ("179.68.10.20", True),
        ("2804:14c::1", True),
        ("lixo", True),
    ],
)
def test_acesso_externo(factory_app: Flask, ip: str, externo: bool) -> None:
    with factory_app.test_request_context(headers={"X-Real-IP": ip}):
        assert mfa.acesso_externo() is externo


def test_rede_interna_so_senha(cliente: FlaskClient, segredo: str) -> None:
    assert _senha(cliente, DENTRO).status_code == 302
    assert _entrou(cliente, DENTRO)


def test_de_fora_sem_cadastro_nao_entra(cliente: FlaskClient, user_id: int) -> None:
    r = _senha(cliente, FORA)
    assert r.status_code == 200
    assert "duas etapas" in r.get_data(as_text=True)
    assert not _entrou(cliente, FORA)
    # e não sobra sessão que valha nem por dentro
    assert not _entrou(cliente, DENTRO)


def test_de_fora_pede_codigo_e_respeita_o_destino(cliente: FlaskClient, segredo: str) -> None:
    r = cliente.post("/gov/login?next=/gov/cameras", data={"email": EMAIL, "password": SENHA}, headers=FORA)
    assert r.headers["Location"].endswith("/gov/login/mfa")
    assert not _entrou(cliente, FORA)
    assert cliente.get("/gov/login/mfa", headers=FORA).status_code == 200

    r = _codigo(cliente, pyotp.TOTP(segredo).now())
    assert r.headers["Location"].endswith("/gov/cameras")
    assert _entrou(cliente, FORA)


def test_codigo_sem_a_senha_nao_entra(cliente: FlaskClient, segredo: str) -> None:
    r = _codigo(cliente, pyotp.TOTP(segredo).now())
    assert r.headers["Location"].endswith("/gov/login")
    assert not _entrou(cliente, FORA)


def test_pendencia_expira(cliente: FlaskClient, segredo: str) -> None:
    _senha(cliente, FORA)
    with cliente.session_transaction() as sess:
        sess[mfa.SESSAO_PENDENTE] = {**sess[mfa.SESSAO_PENDENTE], "em": int(time.time()) - mfa.PENDENTE_S - 1}
    assert _codigo(cliente, pyotp.TOTP(segredo).now()).headers["Location"].endswith("/gov/login")


def test_codigo_vale_uma_vez(factory_app: Flask, segredo: str) -> None:
    codigo = pyotp.TOTP(segredo).now()
    a, b = factory_app.test_client(), factory_app.test_client()
    _senha(a, FORA)
    _senha(b, FORA)
    assert _codigo(a, codigo).status_code == 302
    assert _codigo(b, codigo).status_code == 200
    assert not _entrou(b, FORA)


def test_cinco_erros_bloqueiam_ate_o_codigo_certo(
    factory_app: Flask, cliente: FlaskClient, segredo: str, user_id: int
) -> None:
    _senha(cliente, FORA)
    for _ in range(mfa.MAX_FALHAS):
        r = _codigo(cliente, _errado(segredo))
    assert "Espere 15 minutos" in r.get_data(as_text=True)
    assert _codigo(cliente, pyotp.TOTP(segredo).now()).status_code == 200
    assert not _entrou(cliente, FORA)

    with factory_app.app_context():
        db.session.get(User, user_id).mfa_bloqueado_ate = int(time.time()) - 1
        db.session.commit()
    assert _codigo(cliente, pyotp.TOTP(segredo).now()).status_code == 302


def test_sessao_de_dentro_nao_vale_fora(cliente: FlaskClient, segredo: str) -> None:
    _senha(cliente, DENTRO, remember="on")
    assert _entrou(cliente, DENTRO)
    assert not _entrou(cliente, FORA)
    assert cliente.get("/api/v1/tarefas/users", headers=FORA).status_code == 401
    assert cliente.get("/gov/cameras/auth", headers=FORA).status_code == 401
    assert cliente.get("/gov/cameras/auth", headers=DENTRO).status_code == 204


def test_lembrar_me_nao_pula_o_codigo(cliente: FlaskClient, segredo: str) -> None:
    _senha(cliente, FORA, remember="on")
    _codigo(cliente, pyotp.TOTP(segredo).now())
    assert _entrou(cliente, FORA)
    cliente.delete_cookie("itgov_session")  # navegador fechado: fica só o "lembrar-me"
    assert not _entrou(cliente, FORA)
    assert _entrou(cliente, DENTRO)


def test_zerar_derruba_a_sessao_de_fora(factory_app: Flask, cliente: FlaskClient, segredo: str, user_id: int) -> None:
    _senha(cliente, FORA)
    _codigo(cliente, pyotp.TOTP(segredo).now())
    admin = factory_app.test_client()
    _senha(admin, DENTRO)
    assert "Zerar" in admin.get("/gov/users", headers=DENTRO).get_data(as_text=True)
    assert admin.post(f"/gov/users/{user_id}/zerar-mfa", headers=DENTRO).status_code == 302
    assert not _entrou(cliente, FORA)
    with factory_app.app_context():
        user = db.session.get(User, user_id)
        assert not user.mfa_ativo
        assert user.mfa_segredo == ""
    admin.post("/gov/users/999999/zerar-mfa", headers=DENTRO)


def test_cadastro_pela_rede_interna(factory_app: Flask, cliente: FlaskClient, user_id: int) -> None:
    _senha(cliente, DENTRO)
    r = cliente.get("/gov/mfa", headers=DENTRO)
    html = r.get_data(as_text=True)
    assert r.headers["Cache-Control"] == "no-store"
    assert "data:image/svg+xml" in html
    segredo = re.search(r"<code[^>]*>([A-Z2-7]{32})</code>", html).group(1)
    assert segredo in cliente.get("/gov/mfa", headers=DENTRO).get_data(as_text=True)  # recarregar não troca

    with factory_app.app_context():
        assert segredo not in db.session.get(User, user_id).mfa_segredo  # cifrado no banco

    assert cliente.post("/gov/mfa", data={"codigo": _errado(segredo)}, headers=DENTRO).status_code == 200
    with factory_app.app_context():
        assert not db.session.get(User, user_id).mfa_ativo

    codigo = pyotp.TOTP(segredo).now()
    r = cliente.post("/gov/mfa", data={"codigo": f"{codigo[:3]} {codigo[3:]}"}, headers=DENTRO)
    assert r.status_code == 302
    assert segredo not in cliente.get("/gov/mfa", headers=DENTRO).get_data(as_text=True)


def test_cadastro_de_fora_exige_login(cliente: FlaskClient, user_id: int) -> None:
    _senha(cliente, DENTRO)
    r = cliente.get("/gov/mfa", headers=FORA)
    assert r.status_code == 302
    assert "/login" in r.headers["Location"]


def test_secret_key_trocada_nao_libera(factory_app: Flask, segredo: str, user_id: int, monkeypatch) -> None:
    monkeypatch.setitem(factory_app.config, "SECRET_KEY", "outra-chave")
    with factory_app.app_context():
        assert not mfa.conferir_codigo(db.session.get(User, user_id), pyotp.TOTP(segredo).now())


def test_migracao_de_banco_antigo() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)"))
        conn.execute(text("INSERT INTO users (email) VALUES ('a@b')"))
    garantir_colunas_mfa(engine)
    garantir_colunas_mfa(engine)
    assert "mfa_segredo" in {c["name"] for c in inspect(engine).get_columns("users")}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT mfa_segredo, mfa_confirmado_em FROM users")).one() == ("", 0)


def test_nginx_sempre_informa_o_ip_ao_app() -> None:
    """Sem o X-Real-IP do nginx, o navegador poderia mandar o seu e passar por interno."""
    conf = NGINX_CONF.read_text(encoding="utf-8")
    blocos = [b for b in re.split(r"\n        location ", conf)[1:] if "proxy_pass $app_upstream" in b]
    assert len(blocos) >= 4
    for bloco in blocos:
        assert "proxy_set_header X-Real-IP $remote_addr;" in bloco, bloco.splitlines()[0]
    assert "location ~ ^/gov/login(/mfa)?$ {" in conf
    redes = re.search(r"geo \$acesso_externo \{(.*?)\}", conf, re.S).group(1)
    assert set(re.findall(r"([\d./]+)\s+0;", redes)) == {str(r) for r in mfa._REDES_INTERNAS}


@pytest.mark.parametrize("destino", ["/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "//evil.example"])
def test_next_nao_leva_para_outro_site(cliente: FlaskClient, user_id: int, destino: str) -> None:
    r = cliente.post(
        "/gov/login", query_string={"next": destino}, data={"email": EMAIL, "password": SENHA}, headers=DENTRO
    )
    assert r.status_code == 302
    assert "evil" not in r.headers["Location"]
