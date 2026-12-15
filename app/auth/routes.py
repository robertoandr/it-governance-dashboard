"""Login and logout routes."""

from __future__ import annotations

from urllib.parse import urlsplit

import structlog
from flask import flash, make_response, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_required, login_user, logout_user

from app.auth import bp, mfa
from app.extensions import db, login_manager
from app.models.user import User

log = structlog.get_logger(__name__)


@login_manager.user_loader
def load_user(user_id: str) -> User | None:
    """Carrega o usuário da sessão; desativado conta como deslogado.

    Sem essa checagem, quem já tinha sessão aberta (ou cookie "lembrar-me")
    continuava com acesso depois de ser desativado em /gov/users. De fora da
    rede, a sessão só vale com a verificação em duas etapas cumprida.
    """
    user = db.session.get(User, int(user_id))
    if user is None or not user.is_active or not mfa.sessao_liberada(user):
        return None
    return user


def _safe_next(target: str | None) -> str | None:
    """Aceita só caminhos locais em ``next`` (evita open redirect).

    Args:
        target: Valor bruto do parâmetro ``next``.

    Returns:
        O caminho quando começa com uma única "/", senão ``None``.
    """
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    # O navegador descarta TAB e quebra de linha: "/<TAB>/site.com" viraria "//site.com"
    if not target.isprintable():
        return None
    partes = urlsplit(target)
    if partes.scheme or partes.netloc:
        return None
    return target


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboards.overview"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        remember = bool(request.form.get("remember"))

        user = User.query.filter_by(email=email).first()
        if user and user.is_active and user.check_password(password):
            next_page = _safe_next(request.args.get("next")) or url_for("dashboards.overview")
            if not mfa.acesso_externo():
                login_user(user, remember=remember)
                return redirect(next_page)
            if user.mfa_ativo:
                mfa.iniciar_pendencia(user, remember, next_page)
                return redirect(url_for("auth.login_mfa"))
            log.warning("mfa.login_externo_sem_cadastro", user_id=user.id)
            flash(
                "De fora da empresa é preciso a verificação em duas etapas. "
                "Cadastre o aplicativo autenticador na rede interna ou na VPN, clicando no seu nome no topo da tela.",
                "error",
            )
            return render_template("auth/login.html")

        flash("Email ou senha inválidos.", "error")

    return render_template("auth/login.html")


@bp.route("/login/mfa", methods=["GET", "POST"])
def login_mfa() -> ResponseReturnValue:
    """Segunda etapa do login de fora da rede: o código do aplicativo."""
    pendente = mfa.pendencia()
    if pendente is None:
        flash("O tempo para digitar o código acabou. Entre de novo.", "error")
        return redirect(url_for("auth.login"))
    user, remember, destino = pendente

    if request.method == "POST":
        if mfa.conferir_codigo(user, request.form.get("codigo", "")):
            session.pop(mfa.SESSAO_PENDENTE, None)
            login_user(user, remember=remember)
            mfa.marcar_sessao(user)
            return redirect(destino)
        flash(_erro_codigo(user), "error")

    return render_template("auth/login_mfa.html")


@bp.route("/mfa", methods=["GET", "POST"])
@login_required
def cadastro_mfa() -> ResponseReturnValue:
    """Cadastro do aplicativo autenticador do próprio usuário (só na rede interna)."""
    user = current_user
    if user.mfa_ativo:
        return render_template("auth/mfa.html", estado="ativo")
    if mfa.acesso_externo():
        return render_template("auth/mfa.html", estado="externo"), 403

    if request.method == "POST":
        if mfa.conferir_codigo(user, request.form.get("codigo", "")):
            mfa.ativar(user)
            flash("Verificação em duas etapas ativada. Ela será pedida nos acessos de fora da empresa.", "success")
            return redirect(url_for("auth.cadastro_mfa"))
        flash(_erro_codigo(user), "error")

    segredo = mfa.segredo_para_cadastro(user)
    resposta = make_response(
        render_template("auth/mfa.html", estado="cadastrar", segredo=segredo, qr=mfa.qr_code(user, segredo))
    )
    resposta.headers["Cache-Control"] = "no-store"
    return resposta


def _erro_codigo(user: User) -> str:
    if mfa.bloqueado(user):
        return "Muitos códigos errados. Espere 15 minutos e tente de novo."
    return "Código inválido. Digite o código que aparece agora no aplicativo; cada código só vale uma vez."


@bp.route("/logout")
@login_required
def logout():
    logout_user()
    session.pop(mfa.SESSAO_OK, None)
    flash("Sessão encerrada.", "info")
    return redirect(url_for("auth.login"))
