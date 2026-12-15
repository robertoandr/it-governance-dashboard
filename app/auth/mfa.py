"""Verificação em duas etapas (TOTP) exigida nos acessos de fora da rede.

Quem está na rede interna ou na VPN entra só com a senha. De fora, além da
senha, é preciso o código do aplicativo autenticador. O cadastro do
aplicativo só funciona de dentro da rede: assim, quem descobre uma senha não
consegue cadastrar o próprio celular pela internet.

A exigência fica no ``user_loader`` (``app.auth.routes.load_user``): sessão de
fora sem a segunda etapa conta como deslogada em todas as rotas, inclusive a
API, o Mapa de Câmeras e o cookie "lembrar-me".
"""

from __future__ import annotations

import base64
import hashlib
import time
from ipaddress import ip_address, ip_network

import pyotp
import segno
import structlog
from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, request, session
from sqlalchemy import case

from app.extensions import db
from app.models.user import User

log = structlog.get_logger(__name__)

EMISSOR = "Governança de TI 360"
PASSO_S = 30
MAX_FALHAS = 5
BLOQUEIO_S = 15 * 60
PENDENTE_S = 5 * 60

SESSAO_OK = "mfa_ok"
SESSAO_PENDENTE = "mfa_pendente"

# As mesmas faixas do ``geo $acesso_externo`` em docker/nginx/nginx.conf.
_REDES_INTERNAS = tuple(ip_network(r) for r in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def acesso_externo() -> bool:
    """A requisição veio de fora da rede?

    Usa o ``X-Real-IP``, que o nginx sempre sobrescreve com o IP de origem.
    Endereço ausente ou inválido conta como externo.

    Returns:
        True quando o IP não é de uma rede interna.
    """
    origem = request.headers.get("X-Real-IP") or request.remote_addr or ""
    try:
        ip = ip_address(origem.strip())
    except ValueError:
        return True
    return not any(ip in rede for rede in _REDES_INTERNAS)


def _cifra() -> Fernet:
    chave = hashlib.sha256(b"itgov-mfa:" + str(current_app.config["SECRET_KEY"]).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(chave))


def _segredo(user: User) -> str | None:
    """Segredo TOTP decifrado; None se não há ou se a SECRET_KEY mudou."""
    if not user.mfa_segredo:
        return None
    try:
        return _cifra().decrypt(user.mfa_segredo.encode()).decode()
    except InvalidToken:
        log.error("mfa.segredo_ilegivel", user_id=user.id)
        return None


def segredo_para_cadastro(user: User) -> str:
    """Segredo ainda não confirmado do usuário, criado se preciso.

    Args:
        user: Usuário sem MFA ativo.

    Returns:
        Segredo em base32, para o QR code ou digitação manual.
    """
    segredo = _segredo(user)
    if segredo is None:
        segredo = pyotp.random_base32()
        user.mfa_segredo = _cifra().encrypt(segredo.encode()).decode()
        db.session.commit()
    return segredo


def qr_code(user: User, segredo: str) -> str:
    """QR code do cadastro como ``data:`` URI (SVG).

    Args:
        user: Dono do segredo.
        segredo: Segredo em base32.

    Returns:
        URI para usar em ``<img src>``.
    """
    uri = pyotp.TOTP(segredo, interval=PASSO_S).provisioning_uri(name=user.email, issuer_name=EMISSOR)
    return segno.make(uri, error="m").svg_data_uri(scale=5, border=4, light="#ffffff")


def bloqueado(user: User) -> bool:
    """Houve códigos errados demais há pouco tempo?"""
    return (user.mfa_bloqueado_ate or 0) > time.time()


def conferir_codigo(user: User, codigo: str) -> bool:
    """Confere o código e registra o resultado (uso único e bloqueio por erros).

    Aceita o passo atual e um vizinho de cada lado (relógio do celular
    adiantado ou atrasado). Um código já usado não vale de novo.

    Args:
        user: Usuário que está entrando ou cadastrando.
        codigo: O que foi digitado; espaços são ignorados.

    Returns:
        True se o código vale.
    """
    segredo = _segredo(user)
    if segredo is None or bloqueado(user):
        return False
    digitado = "".join(codigo.split())
    totp = pyotp.TOTP(segredo, interval=PASSO_S)
    atual = int(time.time()) // PASSO_S
    alvo = User.query.filter(User.id == user.id)
    for passo in (atual - 1, atual, atual + 1):
        if not pyotp.utils.strings_equal(totp.generate_otp(passo), digitado):
            continue
        # UPDATE condicional: dois pedidos simultâneos não usam o mesmo código
        usado = alvo.filter(User.mfa_ultimo_passo < passo).update(
            {"mfa_ultimo_passo": passo, "mfa_falhas": 0, "mfa_bloqueado_ate": 0}, synchronize_session=False
        )
        db.session.commit()
        if usado:
            return True
        break
    # Soma no banco (não em memória): tentativas em paralelo contam todas
    estourou = User.mfa_falhas + 1 >= MAX_FALHAS
    alvo.update(
        {
            "mfa_bloqueado_ate": case((estourou, int(time.time()) + BLOQUEIO_S), else_=User.mfa_bloqueado_ate),
            "mfa_falhas": case((estourou, 0), else_=User.mfa_falhas + 1),
        },
        synchronize_session=False,
    )
    db.session.commit()
    log.warning("mfa.codigo_recusado", user_id=user.id, bloqueado=bloqueado(user))
    return False


def ativar(user: User) -> None:
    """Marca o MFA como ativo, depois do primeiro código certo."""
    user.mfa_confirmado_em = int(time.time())
    db.session.commit()
    log.info("mfa.ativado", user_id=user.id)


def zerar(user: User) -> None:
    """Apaga o cadastro do MFA (celular perdido ou trocado)."""
    user.mfa_segredo = ""
    user.mfa_confirmado_em = user.mfa_ultimo_passo = user.mfa_falhas = user.mfa_bloqueado_ate = 0
    db.session.commit()
    log.info("mfa.zerado", user_id=user.id)


def _marca(user: User) -> str:
    """Amarra a sessão ao cadastro atual: zerar o MFA derruba as sessões de fora."""
    return f"{user.id}:{user.mfa_confirmado_em}"


def marcar_sessao(user: User) -> None:
    """Registra na sessão que a segunda etapa foi cumprida."""
    session[SESSAO_OK] = _marca(user)


def sessao_liberada(user: User) -> bool:
    """A sessão pode ser usada de onde a requisição veio?

    Args:
        user: Dono da sessão.

    Returns:
        True na rede interna, ou de fora com a segunda etapa cumprida.
    """
    if not acesso_externo():
        return True
    return user.mfa_ativo and session.get(SESSAO_OK) == _marca(user)


def iniciar_pendencia(user: User, remember: bool, destino: str) -> None:
    """Guarda que a senha está certa e falta o código."""
    session[SESSAO_PENDENTE] = {"id": user.id, "remember": remember, "next": destino, "em": int(time.time())}


def pendencia() -> tuple[User, bool, str] | None:
    """Login que espera o código: usuário, "lembrar-me" e destino.

    Returns:
        None quando não há, expirou (5 min) ou o usuário foi desativado.
    """
    dados = session.get(SESSAO_PENDENTE)
    if not dados or time.time() - dados["em"] > PENDENTE_S:
        session.pop(SESSAO_PENDENTE, None)
        return None
    user = db.session.get(User, dados["id"])
    if user is None or not user.is_active or not user.mfa_ativo:
        session.pop(SESSAO_PENDENTE, None)
        return None
    return user, dados["remember"], dados["next"]
