"""Conteúdo das campanhas de phishing simulado (e-mail, landing, página educativa).

Material versionado aqui para o dashboard criar a campanha no GoPhish sem
ninguém abrir o console. As landings **nunca guardam o que foi digitado**
(``capture_passwords=False`` sempre, e ``captura_credenciais=False`` nas iscas
novas): registram só que a pessoa enviou o formulário.

``{{.URL}}``, ``{{.Tracker}}`` e ``{{.FirstName}}`` são variáveis do próprio
GoPhish, preenchidas no envio (não são f-strings de Python — por isso o HTML é
montado por concatenação, sem ``f"..."``).

Nenhuma isca imita marca real de terceiros: os remetentes são genéricos
("Arquivos", "Portal de Entregas"...), para que o material só faça sentido como
treino interno e não funcione como golpe de verdade fora da simulação.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from itgov.services import phishing_assets as _assets


@dataclass(frozen=True)
class Isca:
    """Conteúdo completo de uma isca de phishing simulado.

    Cada isca vira um template de e-mail + uma landing + uma página educativa
    no GoPhish. ``{{.URL}}`` e ``{{.Tracker}}`` nos HTMLs são variáveis do
    próprio GoPhish, preenchidas no envio.

    Attributes:
        id: Identificador curto e estável (usado na URL da educativa e no form).
        rotulo: Rótulo exibido no seletor da tela.
        template_nome: Nome do template de e-mail no GoPhish (único por isca).
        landing_nome: Nome da landing no GoPhish (único por isca).
        assunto: Assunto do e-mail.
        email_html: HTML do e-mail.
        email_text: Versão texto do e-mail (fallback).
        landing_html: HTML da página falsa.
        educativa_html: HTML mostrado a quem "cai" (explica que era teste).
        captura_credenciais: Se ``False``, a landing não guarda nada do que foi
            digitado — só registra que a pessoa enviou o formulário.
        sinais: Sinais de golpe específicos desta isca, para a página educativa.
    """

    id: str
    rotulo: str
    template_nome: str
    landing_nome: str
    assunto: str
    email_html: str
    email_text: str
    landing_html: str
    educativa_html: str
    captura_credenciais: bool
    sinais: tuple[str, ...] = ()


# ── Construtores de HTML (sem f-string, para preservar as chaves do GoPhish) ──


def _email(barra_cor: str, barra_titulo: str, corpo_html: str, botao_texto: str) -> str:
    """Monta o HTML de um e-mail de isca.

    Args:
        barra_cor: Cor da barra do topo (hex).
        barra_titulo: Texto da barra (remetente genérico).
        corpo_html: Parágrafos do corpo (HTML).
        botao_texto: Texto do botão que leva a ``{{.URL}}``.
    """
    inicial = html.escape((barra_titulo.strip()[:1] or "•").upper())
    barra_titulo_esc = html.escape(barra_titulo)
    return (
        '<!doctype html>\n<html lang="pt-BR">\n<head>\n'
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <style>\n"
        "    @media (max-width:600px){.cartao{width:100%!important;}.pad{padding-left:20px!important;padding-right:20px!important;}}\n"
        "  </style>\n</head>\n"
        '<body style="margin:0;padding:0;background:#f3f3f3;">\n'
        # texto de pré-visualização (preheader) — melhora o preview na caixa de entrada
        '  <div style="display:none;max-height:0;overflow:hidden;opacity:0;">'
        + botao_texto
        + " — acesse para continuar.</div>\n"
        '  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#f3f3f3;font-family:Segoe UI,Roboto,Arial,sans-serif;">\n'
        '    <tr><td align="center" style="padding:24px 12px;">\n'
        '      <table role="presentation" class="cartao" width="600" cellpadding="0" cellspacing="0" '
        'style="width:600px;max-width:600px;background:#ffffff;border:1px solid #e1e1e1;border-radius:8px;overflow:hidden;">\n'
        # cabeçalho: barra colorida com "avatar" da inicial e remetente
        '        <tr><td style="background:' + barra_cor + ';padding:18px 28px;">\n'
        '          <table role="presentation" cellpadding="0" cellspacing="0"><tr>\n'
        '            <td style="width:40px;vertical-align:middle;">\n'
        '              <div style="width:40px;height:40px;border-radius:50%;background:rgba(255,255,255,.22);'
        'color:#ffffff;font-size:18px;font-weight:700;text-align:center;line-height:40px;">' + inicial + "</div>\n"
        "            </td>\n"
        '            <td style="padding-left:12px;vertical-align:middle;">\n'
        '              <span style="color:#ffffff;font-size:18px;font-weight:600;">'
        + barra_titulo_esc
        + "</span><br>\n"
        '              <span style="color:rgba(255,255,255,.85);font-size:12px;">Notificação automática</span>\n'
        "            </td>\n"
        "          </tr></table>\n"
        "        </td></tr>\n"
        # corpo
        '        <tr><td class="pad" style="padding:30px 36px 8px;color:#1f1f1f;font-size:15px;line-height:1.6;">\n'
        "          " + corpo_html + "\n"
        "        </td></tr>\n"
        # botão "à prova de clientes" (table-based)
        '        <tr><td class="pad" style="padding:8px 36px 28px;">\n'
        '          <table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 auto;"><tr>\n'
        '            <td style="border-radius:5px;background:' + barra_cor + ';">\n'
        '              <a href="{{.URL}}" style="display:inline-block;padding:13px 34px;color:#ffffff;'
        'text-decoration:none;font-size:15px;font-weight:600;border-radius:5px;">' + botao_texto + "</a>\n"
        "            </td>\n"
        "          </tr></table>\n"
        "        </td></tr>\n"
        # link alternativo em caixa discreta
        '        <tr><td class="pad" style="padding:0 36px 26px;">\n'
        '          <p style="margin:0 0 6px;color:#6b6b6b;font-size:12px;">Se o botão não funcionar, copie e cole o '
        "endereço no navegador:</p>\n"
        '          <div style="background:#f5f6f8;border:1px solid #e6e8eb;border-radius:4px;padding:10px 12px;'
        "font-size:12px;color:" + barra_cor + ';word-break:break-all;">{{.URL}}</div>\n'
        "        </td></tr>\n"
        # rodapé
        '        <tr><td style="border-top:1px solid #ededed;padding:18px 36px 22px;">\n'
        '          <p style="margin:0;color:#8a8a8a;font-size:12px;line-height:1.5;">Mensagem automática — não '
        "responda este e-mail.<br>Você recebeu este aviso porque possui uma conta corporativa.</p>\n"
        "        </td></tr>\n"
        "      </table>\n"
        "    </td></tr>\n"
        "  </table>\n  {{.Tracker}}\n</body>\n</html>\n"
    )


def _landing(logo_cor: str, logo_texto: str, titulo: str, sub: str, campos_html: str, botao_texto: str) -> str:
    """Monta o HTML de uma landing de isca.

    A landing **não persiste** o que for digitado (ver ``captura_credenciais`` e
    ``capture_passwords=False`` no GoPhish): serve só para medir quem enviou.

    Args:
        logo_cor: Cor do "logo"/título (hex).
        logo_texto: Texto do remetente genérico no topo.
        titulo: Título da página.
        sub: Linha de apoio.
        campos_html: HTML dos campos do formulário.
        botao_texto: Texto do botão de envio.
    """
    return (
        '<!doctype html>\n<html lang="pt-BR">\n<head>\n  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>" + titulo + "</title>\n  <style>\n"
        "    body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#f2f2f2;}\n"
        "    .caixa{max-width:440px;margin:70px auto;background:#fff;padding:44px;box-shadow:0 2px 6px rgba(0,0,0,.1);}\n"
        "    .logo{color:" + logo_cor + ";font-size:20px;font-weight:600;margin-bottom:8px;}\n"
        "    h1{font-size:22px;font-weight:600;margin:0 0 8px;}\n"
        "    .sub{color:#666;font-size:13px;margin:0 0 24px;}\n"
        "    label{display:block;font-size:13px;color:#444;margin:0 0 4px;}\n"
        "    input{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #ccc;border-radius:4px;font-size:15px;margin-bottom:18px;}\n"
        "    button{background:"
        + logo_cor
        + ";color:#fff;border:none;padding:11px 26px;font-size:15px;border-radius:4px;float:right;cursor:pointer;}\n"
        "  </style>\n</head>\n<body>\n"
        '  <form class="caixa" method="post">\n'
        '    <div class="logo">' + logo_texto + "</div>\n"
        "    <h1>" + titulo + "</h1>\n"
        '    <p class="sub">' + sub + "</p>\n"
        "    " + campos_html + "\n"
        '    <button type="submit">' + botao_texto + "</button>\n"
        '    <div style="clear:both;"></div>\n  </form>\n</body>\n</html>\n'
    )


def _campo(nome: str, rotulo: str, tipo: str = "text") -> str:
    return (
        '<label for="' + nome + '">' + rotulo + "</label>\n"
        '    <input id="' + nome + '" type="' + tipo + '" name="' + nome + '" autocomplete="off" required>'
    )


_EDUCATIVA_PAGINA = (
    '<!doctype html>\n<html lang="pt-BR">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>Simulação de phishing — Segurança da Informação · Grupo Gadens</title>\n"
    '<link rel="preconnect" href="https://fonts.googleapis.com">\n'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
    '<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,400;12..96,500;12..96,600;12..96,700;12..96,800&display=swap" rel="stylesheet">\n'
    "<style>\n"
    ":root{--paper:#eaeae8;--panel:#fff;--ink:#1a1a1d;--mut:#404046;--accent:#c8102e;"
    "--accent-ink:#9b0f24;--graphite:#242428;--graphite-ink:#e9e7e2;"
    "--step-small:clamp(.84rem,.82rem + .12vw,.9rem);--step-body:clamp(1.06rem,1rem + .26vw,1.2rem);"
    "--step-lead:clamp(1.3rem,1.12rem + .8vw,1.75rem);--step-head:clamp(2rem,1.3rem + 2.9vw,3.3rem);"
    "--step-display:clamp(2.6rem,1.4rem + 5.2vw,5rem);--mx:clamp(20px,5vw,84px);--radius:16px;"
    "--gap:clamp(84px,12vh,160px);--font:'Bricolage Grotesque',system-ui,-apple-system,'Segoe UI',Roboto,Arial,sans-serif;}\n"
    "*{box-sizing:border-box}html{scroll-behavior:smooth}\n"
    "body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--font);"
    "font-size:var(--step-body);line-height:1.55;-webkit-font-smoothing:antialiased;overflow-x:hidden}\n"
    "h1,h2,h3{margin:0;font-weight:800;line-height:1.03;letter-spacing:-.022em}\n"
    "h2{font-size:var(--step-head)}h3{font-size:var(--step-lead);font-weight:700;letter-spacing:-.01em;line-height:1.1}\n"
    "p{margin:0}a{color:inherit}\n"
    ".wrap{max-width:1240px;margin:0 auto;padding-left:var(--mx);padding-right:var(--mx)}\n"
    "section{padding-block:var(--gap)}.mut{color:var(--mut)}\n"
    ".lead{font-size:var(--step-lead);line-height:1.3;letter-spacing:-.01em;color:var(--ink)}\n"
    ".lockglyph{width:1em;height:1.18em;color:var(--accent);flex:none;vertical-align:-.17em}\n"
    ".btn{display:inline-flex;align-items:center;gap:.6rem;font-family:inherit;font-size:var(--step-body);"
    "font-weight:700;letter-spacing:-.01em;padding:.85rem 1.5rem;border:none;cursor:pointer;"
    "background:var(--accent);color:#fff;text-decoration:none;transition:transform .16s,background .16s}\n"
    ".btn:hover{background:var(--accent-ink);transform:translateY(-2px)}\n"
    ".btn.ghost{background:transparent;color:var(--ink);border:2px solid var(--ink)}\n"
    ".btn.ghost:hover{background:var(--ink);color:var(--paper)}.btn.light{background:#fff;color:var(--accent-ink)}\n"
    "header.top{position:sticky;top:0;z-index:40;background:var(--paper)}\n"
    ".top .bar{display:flex;align-items:center;justify-content:space-between;height:68px}\n"
    ".brand{display:flex;align-items:center;gap:12px;font-weight:800;letter-spacing:-.02em;text-decoration:none}\n"
    ".brand img{height:34px;width:auto;display:block}.brand span{font-size:.95rem;line-height:1.05}\n"
    ".brand span b{display:block;color:var(--mut);font-weight:600;font-size:var(--step-small)}\n"
    ".top nav{display:flex;gap:4px}.top nav a{font-size:.95rem;font-weight:600;text-decoration:none;color:var(--mut);padding:9px 12px}\n"
    ".top nav a:hover{color:var(--ink)}@media(max-width:860px){.top nav{display:none}}\n"
    ".hero{position:relative;padding-top:clamp(36px,7vh,96px);padding-bottom:var(--gap);overflow:hidden}\n"
    ".hero .inner{position:relative;z-index:1;max-width:min(94%,720px)}\n"
    ".hero h1{font-size:var(--step-display);max-width:16ch}.hero h1 em{font-style:normal;color:var(--accent)}\n"
    ".hero .sub{margin-top:1.4rem;max-width:46ch;color:var(--ink);font-size:var(--step-lead);line-height:1.3}\n"
    ".hero .act{margin-top:2.2rem;display:flex;gap:14px;flex-wrap:wrap}\n"
    ".hero .motif{position:absolute;right:-6%;top:50%;transform:translateY(-50%);width:min(44vw,520px);"
    "aspect-ratio:1/1;z-index:0;pointer-events:none}.hero .motif svg{width:100%;height:100%;color:var(--accent);opacity:.92}\n"
    "@media(max-width:860px){.hero .inner{max-width:none}.hero .motif{position:relative;right:auto;top:auto;"
    "transform:none;width:52%;margin:8px auto 24px;display:block}}\n"
    ".band{background:var(--accent);color:#fff}\n"
    ".band .wrap{padding-block:clamp(56px,8vh,110px);display:grid;grid-template-columns:1.15fr .85fr;gap:48px;align-items:center}\n"
    "@media(max-width:860px){.band .wrap{grid-template-columns:1fr;gap:28px}}\n"
    ".band p{font-size:clamp(1.5rem,1rem + 2.4vw,2.6rem);font-weight:700;letter-spacing:-.02em;line-height:1.08;max-width:20ch}\n"
    ".band .small{font-size:var(--step-body);font-weight:500;max-width:52ch;margin-top:1.1rem;opacity:.94;line-height:1.5}\n"
    ".band .frame{aspect-ratio:4/3}\n"
    ".split{display:grid;grid-template-columns:1fr 1fr;gap:48px;align-items:center}\n"
    "@media(max-width:860px){.split{grid-template-columns:1fr;gap:28px}}\n"
    "figure{margin:0}.frame{border-radius:var(--radius);overflow:hidden;background:var(--graphite)}\n"
    ".frame img{display:block;width:100%;height:100%;object-fit:cover}\n"
    "figcaption{margin-top:.6rem;font-size:var(--step-small);color:var(--mut)}\n"
    "ol.flow{list-style:none;margin:0;padding:0;counter-reset:s}\n"
    "ol.flow li{counter-increment:s;display:grid;grid-template-columns:auto 1fr;gap:16px;padding:16px 18px;align-items:start;border-radius:12px}\n"
    "ol.flow li.hot{background:rgba(200,16,46,.055)}\n"
    "ol.flow .k{width:42px;height:42px;background:var(--ink);color:var(--paper);display:grid;place-items:center;font-weight:800;font-size:1.05rem}\n"
    "ol.flow li.hot .k{background:var(--accent)}ol.flow .k::before{content:counter(s)}\n"
    "ol.flow h3{margin-bottom:.15rem}ol.flow p{color:var(--mut);font-size:var(--step-body)}\n"
    ".mailgrid{display:grid;grid-template-columns:1.05fr .95fr;gap:48px;align-items:start}\n"
    "@media(max-width:920px){.mailgrid{grid-template-columns:1fr;gap:28px}}\n"
    ".mail{background:var(--panel);border-radius:var(--radius);overflow:hidden}\n"
    ".mail .hd{background:#eceae5;padding:16px 20px;font-size:var(--step-small)}\n"
    ".mail .hd .r{display:flex;gap:10px;padding:3px 0}.mail .hd .r .k{color:var(--mut);min-width:58px;font-weight:600}\n"
    ".mail .bd{padding:24px 22px;font-size:var(--step-body);line-height:1.5}.mail .bd p{margin-bottom:.9rem}\n"
    ".mail .fakebtn{display:inline-block;background:#0b5bd3;color:#fff;text-decoration:none;padding:11px 22px;font-weight:700}\n"
    ".flag{position:relative;cursor:pointer;background:rgba(200,16,46,.12);text-decoration:underline;"
    "text-decoration-color:var(--accent);text-decoration-thickness:2px;text-underline-offset:3px;color:var(--accent-ink);font-weight:600;padding:0 3px}\n"
    ".flag:hover,.flag.open{background:rgba(200,16,46,.2)}\n"
    ".flag .tip{position:absolute;left:0;top:calc(100% + 8px);width:min(260px,72vw);z-index:6;background:var(--graphite);"
    "color:var(--graphite-ink);border-radius:12px;padding:12px 14px;font-size:var(--step-small);font-weight:500;line-height:1.45;"
    "opacity:0;visibility:hidden;transform:translateY(-4px);transition:.16s}\n"
    ".flag.open .tip{opacity:1;visibility:visible;transform:none}\n"
    ".mailside h2{margin-bottom:1rem}\n"
    ".mailside .counter{display:inline-flex;align-items:center;gap:10px;background:var(--panel);padding:12px 16px;font-weight:700;margin-top:.4rem}\n"
    ".mailside .counter b{color:var(--accent);font-size:1.3rem}\n"
    ".files{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}@media(max-width:860px){.files{grid-template-columns:repeat(2,1fr)}}\n"
    ".file{background:var(--panel);padding:20px;border-radius:var(--radius)}\n"
    ".file .ext{font-weight:800;font-size:1.5rem;letter-spacing:-.02em}\n"
    ".file.red .ext{color:var(--accent)}.file.warn .ext{color:var(--ink)}\n"
    ".file p{margin-top:.5rem;font-size:var(--step-small);color:var(--mut)}\n"
    ".note{background:var(--ink);color:var(--paper);border-radius:var(--radius);padding:24px 26px;margin-top:22px;"
    "display:grid;grid-template-columns:auto 1fr;gap:18px;align-items:center}\n"
    ".note .lk{width:54px;height:64px;color:#fff}.note b{color:#fff}.note p{color:#cfcdc8}\n"
    ".signs{display:grid;grid-template-columns:1fr 1fr;gap:34px 48px}@media(max-width:760px){.signs{grid-template-columns:1fr;gap:24px}}\n"
    ".sign{display:grid;grid-template-columns:auto 1fr;gap:16px;align-items:start}\n"
    ".sign .lockglyph{width:26px;height:31px;margin-top:3px}.sign h3{margin-bottom:.2rem}.sign p{color:var(--mut);font-size:var(--step-body)}\n"
    ".iscabox{background:var(--panel);border-radius:var(--radius);padding:22px 24px;margin-bottom:2.4rem}\n"
    ".iscabox h3{margin-bottom:.6rem}.iscabox ul{margin:0;padding-left:20px}.iscabox li{margin:.3rem 0;color:var(--mut)}\n"
    ".quizwrap{display:grid;grid-template-columns:.85fr 1.15fr;gap:48px;align-items:start}\n"
    "@media(min-width:921px){.quizwrap .frame{position:sticky;top:90px}}@media(max-width:920px){.quizwrap{grid-template-columns:1fr;gap:28px}}\n"
    ".q{padding:18px 0}.q .ask{font-weight:600;font-size:var(--step-body);line-height:1.4;margin-bottom:14px;max-width:52ch}\n"
    ".opts{display:grid;gap:10px}\n"
    ".opt{display:flex;align-items:center;gap:13px;background:var(--panel);padding:14px 16px;cursor:pointer;"
    "font-family:inherit;font-size:var(--step-body);text-align:left;color:var(--ink);border:none;width:100%;transition:transform .14s}\n"
    ".opt:hover{transform:translateX(3px)}.opt .mk{width:26px;height:26px;flex:none;border:2px solid #c9c6c0;display:grid;place-items:center}\n"
    ".opt .mk svg{width:15px;height:15px}\n"
    ".opt.correct{background:#e7f3ea}.opt.correct .mk{border:none;background:#227a46;color:#fff}\n"
    ".opt.wrong{background:#fbe7ea}.opt.wrong .mk{border-color:var(--accent);color:var(--accent)}.opt:disabled{cursor:default}\n"
    ".q .fb{margin-top:11px;font-size:var(--step-small);color:var(--mut);display:none;max-width:60ch}\n"
    ".q.answered .fb{display:block}.score{margin-top:18px;font-weight:700;font-size:var(--step-lead);display:none}.score.show{display:block}\n"
    ".cta{background:var(--graphite);color:var(--graphite-ink)}.cta .wrap{padding-block:var(--gap)}.cta h2{color:#fff;max-width:18ch}\n"
    ".cta .cols{display:grid;grid-template-columns:1fr 1fr;gap:40px;margin-top:40px;align-items:start}\n"
    "@media(max-width:860px){.cta .cols{grid-template-columns:1fr;gap:28px}}\n"
    "ol.report{list-style:none;margin:0;padding:0;counter-reset:r}\n"
    "ol.report li{counter-increment:r;display:grid;grid-template-columns:auto 1fr;gap:14px;padding:12px 0;align-items:start}\n"
    "ol.report .k{width:34px;height:34px;background:var(--accent);color:#fff;display:grid;place-items:center;font-weight:800}\n"
    "ol.report .k::before{content:counter(r)}ol.report b{color:#fff}\n"
    ".lists{display:grid;grid-template-columns:1fr 1fr;gap:20px}@media(max-width:520px){.lists{grid-template-columns:1fr}}\n"
    ".lists h3{color:#fff;margin-bottom:.6rem;font-size:var(--step-body);font-weight:700}\n"
    ".lists ul{list-style:none;margin:0;padding:0}\n"
    ".lists li{display:grid;grid-template-columns:auto 1fr;gap:10px;padding:8px 0;font-size:var(--step-body);color:#d6d4cf}\n"
    ".lists .m{width:16px;height:16px;flex:none;margin-top:3px}\n"
    "footer{background:var(--ink);color:var(--paper);padding-block:clamp(56px,8vh,96px)}\n"
    "footer .logo{height:60px;filter:brightness(0) invert(1);opacity:.96}\n"
    "footer .foot{display:flex;flex-wrap:wrap;gap:16px 40px;justify-content:space-between;align-items:center;margin-top:26px}\n"
    "footer p{color:#b7b5b0;font-size:var(--step-small);max-width:60ch}\n"
    "footer .credits{color:#8f8d88;font-size:.84rem;margin-top:18px;line-height:1.55}footer .credits a{color:#a8a6a2}\n"
    ".reveal{opacity:0;transform:translateY(22px)}.reveal.in{opacity:1;transform:none;transition:opacity .6s ease,transform .6s cubic-bezier(.2,.7,.2,1)}\n"
    ".stagger>*{opacity:0;transform:translateY(18px)}.stagger.in>*{opacity:1;transform:none;transition:opacity .55s ease,transform .55s cubic-bezier(.2,.7,.2,1)}\n"
    "@media(prefers-reduced-motion:reduce){.reveal,.stagger>*{opacity:1!important;transform:none!important;transition:none!important}html{scroll-behavior:auto}}\n"
    # Celular: a página nasceu para o computador e, numa tela de 390 px, passava de
    # 11 mil px de altura. Menos respiro entre seções, sem as fotos decorativas
    # (o e-mail falso fica, é conteúdo) e botões do tamanho do dedo.
    "@media(max-width:640px){:root{--gap:44px;--mx:18px}"
    ".hero{padding-top:12px}.hero .motif{width:30%;margin:4px auto 14px}.hero .sub{margin-top:1rem}"
    ".hero .act{margin-top:1.6rem;flex-direction:column}.hero .act .btn{width:100%;justify-content:center;min-height:48px}"
    ".band .wrap{padding-block:40px;gap:0}.cta .wrap{padding-block:48px}footer{padding-block:40px}"
    "figure:not(.mail){display:none}.split{gap:0}.split[style]{margin-bottom:1.5rem!important}"
    ".mailgrid,.quizwrap{gap:20px}ol.flow li{padding:12px 10px;gap:12px}.files{gap:10px}.signs{gap:18px}"
    ".mail .hd{padding:12px 14px}.mail .bd{padding:18px 16px}}\n"
    "</style>\n</head>\n<body>\n"
    '<svg width="0" height="0" aria-hidden="true" style="position:absolute"><symbol id="lock" viewBox="0 0 100 124">'
    '<path d="M31 54 V38 a19 19 0 0 1 38 0 V47" fill="none" stroke="currentColor" stroke-width="12" stroke-linecap="round"/>'
    '<rect x="16" y="52" width="68" height="60" rx="12" fill="currentColor"/>'
    '<circle cx="50" cy="76" r="8" fill="var(--paper)"/>'
    '<rect x="46.5" y="80" width="7" height="18" rx="3.5" fill="var(--paper)"/></symbol></svg>\n'
    '<header class="top"><div class="wrap bar">'
    '<a class="brand" href="#top"><img src="__LOGO__" alt="Grupo Gadens">'
    "<span>Segurança da Informação<b>Governança de TI</b></span></a>"
    '<nav><a href="#perigo">O perigo</a><a href="#email">E-mail falso</a><a href="#arquivos">Arquivos</a>'
    '<a href="#sinais">Sinais</a><a href="#teste">Teste-se</a><a href="#reportar">O que fazer</a></nav>'
    "</div></header>\n"
    '<main id="top">\n'
    '<section class="hero"><div class="motif" aria-hidden="true"><svg><use href="#lock"/></svg></div>'
    '<div class="wrap"><div class="inner">'
    "<h1>Você clicou. Desta vez, era um <em>teste</em>.</h1>"
    '<p class="sub">Olá%%NOME%%. Você abriu uma simulação de phishing da TI (' + "__TITULO__"
    "). Ninguém guardou a sua senha nem o que foi digitado: registramos só que o link foi aberto, para treinar a equipe. "
    "Fique tranquilo, o objetivo é aprender.</p>"
    '<div class="act"><a class="btn" href="#email">Ver o e-mail que te pegou</a>'
    '<a class="btn ghost" href="#teste">Fazer o teste rápido</a></div>'
    "</div></div></section>\n"
    '<section class="band" id="perigo"><div class="wrap"><div class="reveal">'
    "<p>Um clique foi tudo o que o golpe precisou.</p>"
    '<p class="small">__ABERTURA__ Num ataque real, esse clique bastaria para roubar a sua senha ou instalar um vírus. '
    "Nenhum antivírus decide por você nesse instante: a sua atenção é a primeira defesa da empresa.</p></div>"
    '<figure class="frame reveal"><img src="__DATACENTER__" alt="Servidores de um data center" loading="lazy" width="1000" height="750"></figure>'
    "</div></section>\n"
    '<section><div class="wrap split"><div class="reveal">'
    "<h2>O que um clique dispara</h2>"
    '<p class="lead mut" style="margin:1rem 0 1.4rem;max-width:34ch">Parece inofensivo: um link azul, um anexo com nome comum. Por trás, a sequência costuma ser esta.</p>'
    '<ol class="flow stagger">'
    '<li><span class="k"></span><div><h3>Chega um e-mail que parece normal</h3><p>Vem “do RH”, “do financeiro” ou de um fornecedor. Tem logo, tem pressa, tem um botão.</p></div></li>'
    '<li class="hot"><span class="k"></span><div><h3>Você clica no link ou abre o anexo</h3><p>A página falsa pede a sua senha, ou o arquivo pede para “habilitar edição”.</p></div></li>'
    '<li class="hot"><span class="k"></span><div><h3>O código malicioso roda na máquina</h3><p>Sem aviso. Um programa é instalado ou a senha é enviada ao golpista. A tela segue igual.</p></div></li>'
    '<li class="hot"><span class="k"></span><div><h3>O invasor entra com a sua identidade</h3><p>Ele lê seus e-mails, acessa arquivos e escreve a colegas e clientes se passando por você.</p></div></li>'
    '<li class="hot"><span class="k"></span><div><h3>Os danos se espalham</h3><p>Sequestro de arquivos, fraude, vazamento de dados, porque uma porta foi aberta por dentro.</p></div></li>'
    "</ol></div>"
    '<figure class="reveal"><div class="frame" style="aspect-ratio:4/3">'
    '<img src="__BANCADA__" alt="Uma estação de trabalho real, com computador e papéis sobre a mesa" loading="lazy" width="1000" height="750"></div>'
    "<figcaption>Uma mesa de trabalho qualquer: é aqui que o golpe chega, no meio da rotina.</figcaption></figure>"
    "</div></section>\n"
    '<section id="email"><div class="wrap"><div class="mailgrid">'
    '<figure class="mail reveal"><div class="hd">'
    '<div class="r"><span class="k">De:</span><span>Suporte Microsoft &lt;<span class="flag" data-tip="O nome diz “Microsoft”, mas o endereço real é estranho e não é o domínio da empresa. Confira sempre o endereço, não só o nome.">suporte@microsft-contas-seguras.com</span>&gt;</span></div>'
    '<div class="r"><span class="k">Para:</span><span>você</span></div>'
    '<div class="r"><span class="k">Assunto:</span><span><span class="flag" data-tip="Urgência e ameaça (“expira em 24h”) servem para você agir com medo, sem parar para pensar.">Sua senha expira em 24 horas, ação necessária</span></span></div>'
    '</div><div class="bd">'
    "<p>Prezado usuário,</p>"
    '<p>Detectamos que a senha da sua conta corporativa <span class="flag" data-tip="“Prezado usuário”, sem o seu nome. A empresa sabe o seu nome; golpes disparados em massa, não.">vai expirar em 24 horas</span>. Para não perder o acesso ao e-mail e aos arquivos, confirme sua senha agora.</p>'
    '<p><a class="fakebtn" href="#email" onclick="return false">Manter minha senha</a></p>'
    '<p class="mut" style="font-size:var(--step-small)">Se o botão não funcionar, acesse: <span class="flag" data-tip="Passe o mouse sobre o link ANTES de clicar. Este endereço não tem nada a ver com a Microsoft nem com a empresa: é o destino real.">http://login-contas.seguro-verificar.net/m365</span></p>'
    '<p style="margin-top:1.1rem">Atenciosamente,<br>Equipe de Segurança</p>'
    '<p class="mut" style="font-size:var(--step-small)"><span class="flag" data-tip="Erros de português e formatação torta são comuns em golpes. Comunicados de verdade costumam ser revisados.">Mensagem automatica, não responda este e- mail.</span></p>'
    "</div></figure>"
    '<div class="mailside"><h2>Um e-mail falso, por dentro</h2>'
    '<p class="lead mut" style="max-width:36ch;margin-bottom:1rem">Toque nas partes marcadas para ver o que denuncia o golpe. Treine o olho: os sinais quase sempre estão todos lá.</p>'
    '<p class="counter"><svg class="lockglyph"><use href="#lock"/></svg> <span id="flagcount">0</span> de 5 sinais revelados</p>'
    "</div></div></div></section>\n"
    '<section id="arquivos"><div class="wrap"><h2 class="reveal">Anexos que pedem cuidado</h2>'
    '<p class="lead reveal" style="max-width:56ch;margin:1rem 0 2rem">O nome não prova nada: “Nota_Fiscal.pdf.exe” é um programa, não um PDF. Desconfie destes tipos quando vierem de quem você não esperava.</p>'
    '<div class="files stagger">'
    '<div class="file red"><div class="ext">.EXE</div><p>Programa. Executa direto na sua máquina.</p></div>'
    '<div class="file red"><div class="ext">.ZIP</div><p>Esconde outros arquivos, muitas vezes um .exe.</p></div>'
    '<div class="file red"><div class="ext">.JS / .VBS</div><p>Scripts que rodam sozinhos ao abrir.</p></div>'
    '<div class="file warn"><div class="ext">.DOCM</div><p>Word com macros. “Habilitar macros” roda código.</p></div>'
    '<div class="file warn"><div class="ext">.XLSM</div><p>Excel com macros. A mesma armadilha.</p></div>'
    '<div class="file red"><div class="ext">.ISO</div><p>“Disco virtual” que esconde programas.</p></div>'
    '<div class="file red"><div class="ext">.LNK</div><p>Atalho disfarçado de documento.</p></div>'
    '<div class="file warn"><div class="ext">.PDF</div><p>Pode trazer link falso ou pedir login. Leia, não clique.</p></div>'
    "</div>"
    '<div class="note reveal"><svg class="lk" viewBox="0 0 100 124" aria-hidden="true"><use href="#lock"/></svg><div>'
    '<h3 style="color:#fff;margin-bottom:.3rem">A dica de ouro</h3>'
    "<p>Se o arquivo pede para <b>“habilitar conteúdo”, “habilitar edição” ou “habilitar macros”</b> para você ver algo, pare. Documento de verdade abre normal: esse pedido é a forma mais comum de ligar o vírus.</p>"
    "</div></div></div></section>\n"
    '<section id="sinais"><div class="wrap">'
    '<div class="iscabox reveal"><h3>Neste e-mail (' + "__TITULO__" + "), os sinais eram:</h3><ul>__SINAIS__</ul></div>"
    '<div class="split" style="margin-bottom:3rem"><div class="reveal">'
    '<h2 style="max-width:14ch">Seis sinais de que é um golpe</h2>'
    '<p class="lead" style="margin-top:1rem;max-width:34ch">Quase nenhum golpe traz um só desses sinais. Aprenda a vê-los e o e-mail se entrega sozinho.</p></div>'
    '<figure class="frame reveal" style="aspect-ratio:3/2"><img src="__TELAS__" alt="Telas de computador num ambiente de trabalho" loading="lazy" width="1000" height="667"></figure></div>'
    '<div class="signs stagger">'
    '<div class="sign"><svg class="lockglyph"><use href="#lock"/></svg><div><h3>Urgência e ameaça</h3><p>“Expira hoje”, “sua conta será bloqueada”, “pague agora”. Medo para você agir sem pensar.</p></div></div>'
    '<div class="sign"><svg class="lockglyph"><use href="#lock"/></svg><div><h3>Remetente estranho</h3><p>O nome parece certo, mas o endereço de e-mail é esquisito ou não é o domínio da empresa.</p></div></div>'
    '<div class="sign"><svg class="lockglyph"><use href="#lock"/></svg><div><h3>Link que não combina</h3><p>Passe o mouse: o destino é diferente do que o texto promete.</p></div></div>'
    '<div class="sign"><svg class="lockglyph"><use href="#lock"/></svg><div><h3>Pede senha ou dados</h3><p>Nenhum sistema sério pede sua senha por e-mail ou num link fora do portal oficial.</p></div></div>'
    '<div class="sign"><svg class="lockglyph"><use href="#lock"/></svg><div><h3>Bom demais</h3><p>Prêmio, sorteio, bônus inesperado, “você foi selecionado”. Isca para o clique.</p></div></div>'
    '<div class="sign"><svg class="lockglyph"><use href="#lock"/></svg><div><h3>Erros e estranhezas</h3><p>Português torto, saudação genérica, logo borrado, formatação errada.</p></div></div>'
    "</div></div></section>\n"
    '<section id="teste"><div class="wrap"><div class="quizwrap">'
    '<figure class="frame reveal" style="aspect-ratio:3/4"><img src="__CELULAR__" alt="Uma mão segurando um celular" loading="lazy" width="900" height="600"></figure>'
    '<div><h2 class="reveal">Você cairia? Três perguntas</h2>'
    '<p class="lead mut reveal" style="max-width:40ch;margin-top:1rem">Responda com honestidade. Ninguém está vigiando: a ideia é treinar o reflexo.</p>'
    '<div id="quiz" style="margin-top:1rem">'
    '<div class="q" data-correct="1"><div class="ask">1. Chega um e-mail “do banco” com um link para “desbloquear sua conta agora”. O que você faz?</div>'
    '<div class="opts"><button class="opt"><span class="mk"></span><span>Clico no link e faço login para resolver logo.</span></button>'
    '<button class="opt"><span class="mk"></span><span>Não clico. Abro o site do banco por conta própria ou ligo pelo número oficial.</span></button>'
    '<button class="opt"><span class="mk"></span><span>Respondo o e-mail perguntando se é verdade.</span></button></div>'
    '<p class="fb">Nunca use o link do e-mail para assuntos sensíveis. Vá ao site oficial digitando o endereço você mesmo, ou ligue para um número que já conhece.</p></div>'
    '<div class="q" data-correct="2"><div class="ask">2. Um colega manda “Orçamento.xlsm” e, ao abrir, o Excel pede para “habilitar macros”. Você…</div>'
    '<div class="opts"><button class="opt"><span class="mk"></span><span>Habilito, afinal veio de um colega.</span></button>'
    '<button class="opt"><span class="mk"></span><span>Habilito, é só uma planilha, parece inofensivo.</span></button>'
    '<button class="opt"><span class="mk"></span><span>Não habilito. Confirmo com o colega por outro canal se ele enviou mesmo.</span></button></div>'
    '<p class="fb">Contas de colegas são invadidas e usadas para espalhar o golpe. “Habilitar macros” é o gatilho do vírus. Confirme antes por telefone, chat ou pessoalmente.</p></div>'
    '<div class="q" data-correct="0"><div class="ask">3. Qual destes é o sinal mais confiável de que um link é falso?</div>'
    '<div class="opts"><button class="opt"><span class="mk"></span><span>O destino (ao passar o mouse) é diferente do esperado.</span></button>'
    '<button class="opt"><span class="mk"></span><span>O e-mail tem o logo da empresa.</span></button>'
    '<button class="opt"><span class="mk"></span><span>O e-mail chegou em horário comercial.</span></button></div>'
    '<p class="fb">Logo e horário são fáceis de copiar. O destino real do link é o que entrega o golpe: confira sempre antes de clicar.</p></div>'
    '<p class="score" id="score"></p>'
    "</div></div></div></div></section>\n"
    '<section class="cta" id="reportar"><div class="wrap">'
    "<h2>Na dúvida, não clique: reporte</h2>"
    '<p class="lead" style="color:#cfcdc8;max-width:46ch;margin-top:1rem">Você não precisa ter certeza. Reportar um e-mail suspeito é rápido, seguro e protege todos os colegas.</p>'
    '<div class="cols"><div class="reveal"><h3 style="color:#fff;margin-bottom:1rem">Como reportar no Outlook</h3>'
    '<ol class="report">'
    '<li><span class="k"></span><div>Selecione o e-mail suspeito, <b>sem clicar em links</b> nem abrir anexos.</div></li>'
    '<li><span class="k"></span><div>Clique em <b>“Reportar” &rarr; “Phishing”</b> na barra do Outlook.</div></li>'
    '<li><span class="k"></span><div>Pronto. Ele vai para a equipe de TI analisar. <b>Você fez a coisa certa.</b></div></li>'
    "</ol>"
    '<p class="mut" style="color:#a9a7a2;margin-top:1rem;font-size:var(--step-small)">Reportar um e-mail legítimo por engano não tem problema nenhum. É sempre melhor que clicar num golpe.</p></div>'
    '<div class="lists reveal"><div><h3>Nunca faça</h3><ul>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#c8102e" stroke-width="3"><path d="M6 6l12 12M18 6L6 18"/></svg>Clicar por pressa ou medo</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#c8102e" stroke-width="3"><path d="M6 6l12 12M18 6L6 18"/></svg>Digitar senha em página vinda de link</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#c8102e" stroke-width="3"><path d="M6 6l12 12M18 6L6 18"/></svg>Abrir anexo que não esperava</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#c8102e" stroke-width="3"><path d="M6 6l12 12M18 6L6 18"/></svg>“Habilitar macros” para ver o arquivo</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#c8102e" stroke-width="3"><path d="M6 6l12 12M18 6L6 18"/></svg>Reusar a senha do trabalho em outros sites</li>'
    "</ul></div><div><h3>Sempre faça</h3><ul>"
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#3aa968" stroke-width="3"><path d="M5 13l4 4 10-11"/></svg>Conferir o endereço real do remetente</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#3aa968" stroke-width="3"><path d="M5 13l4 4 10-11"/></svg>Passar o mouse no link antes de clicar</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#3aa968" stroke-width="3"><path d="M5 13l4 4 10-11"/></svg>Confirmar por outro canal se desconfiar</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#3aa968" stroke-width="3"><path d="M5 13l4 4 10-11"/></svg>Usar o site oficial digitando o endereço</li>'
    '<li><svg class="m" viewBox="0 0 24 24" fill="none" stroke="#3aa968" stroke-width="3"><path d="M5 13l4 4 10-11"/></svg>Reportar e, na dúvida, chamar a TI</li>'
    "</ul></div></div></div></div></section>\n"
    "</main>\n"
    '<footer><div class="wrap"><img class="logo" src="__LOGO__" alt="Grupo Gadens">'
    '<div class="foot"><p>Material de conscientização em segurança da informação. Em caso de dúvida sobre um e-mail, fale com a equipe de Governança de TI.</p>'
    '<a class="btn light" href="#top">Voltar ao começo</a></div>'
    '<p class="credits">Imagens: “Black smartphone in hand” por Dennis Cortés (CC0) e “The time on computer screens” (CC0), via Openverse; “GLAMout Global hangout, 2014” por Ter-burg (CC BY 4.0) e “Free computer server room image” (CC0), via Wikimedia Commons / rawpixel.</p>'
    "</div></footer>\n"
    "<script>\n"
    "(function(){var revealed=new Set(),counter=document.getElementById('flagcount');\n"
    "document.querySelectorAll('.flag').forEach(function(f){var tip=document.createElement('span');tip.className='tip';tip.textContent=f.getAttribute('data-tip');f.appendChild(tip);\n"
    "f.addEventListener('click',function(e){e.stopPropagation();var was=f.classList.contains('open');\n"
    "document.querySelectorAll('.flag.open').forEach(function(o){if(o!==f)o.classList.remove('open');});\n"
    "f.classList.toggle('open',!was);revealed.add(f);if(counter)counter.textContent=revealed.size;});});\n"
    "document.addEventListener('click',function(){document.querySelectorAll('.flag.open').forEach(function(o){o.classList.remove('open');});});\n"
    "var score=0,answered=0,total=document.querySelectorAll('#quiz .q').length;\n"
    "document.querySelectorAll('#quiz .q').forEach(function(q){var correct=parseInt(q.getAttribute('data-correct'),10),opts=q.querySelectorAll('.opt');\n"
    "opts.forEach(function(opt,i){opt.addEventListener('click',function(){if(q.classList.contains('answered'))return;q.classList.add('answered');answered++;\n"
    'var ok=\'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2"><path d="M5 13l4 4 10-11"/></svg>\';\n'
    'var no=\'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2"><path d="M6 6l12 12M18 6L6 18"/></svg>\';\n'
    "opts.forEach(function(o,j){o.disabled=true;if(j===correct){o.classList.add('correct');o.querySelector('.mk').innerHTML=ok;}});\n"
    "if(i===correct)score++;else{opt.classList.add('wrong');opt.querySelector('.mk').innerHTML=no;}\n"
    "if(answered===total){var s=document.getElementById('score');\n"
    "s.textContent=score===total?score+'/'+total+'. Olho clínico: você reconhece um golpe.':score>=2?score+'/'+total+'. Quase lá. Revise os sinais e reporte sempre na dúvida.':score+'/'+total+'. Vale reler a página. Qualquer um cai; por isso treinamos.';\n"
    "s.classList.add('show');}});});});\n"
    "var io=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){e.target.classList.add('in');io.unobserve(e.target);}});},{threshold:.14});\n"
    "document.querySelectorAll('.reveal,.stagger').forEach(function(el){io.observe(el);});\n"
    "document.querySelectorAll('.stagger').forEach(function(el){Array.prototype.forEach.call(el.children,function(c,i){c.style.transitionDelay=(i*70)+'ms';});});\n"
    "})();\n"
    "</script>\n</body>\n</html>\n"
)


def _educativa(titulo_isca: str, abertura: str, sinais: tuple[str, ...]) -> str:
    """Página educativa (pós-clique/envio) com o visual do Grupo Gadens.

    Mostrada depois que a pessoa clica/envia na simulação. É **autocontida**
    (logo e fotos embutidos como ``data:`` URIs em
    :mod:`itgov.services.phishing_assets`), para funcionar tanto servida pelo
    app quanto hospedada no GoPhish (host/porta diferente), e abrir mesmo sem
    acesso à internet. A fonte vem do Google Fonts, com fallback de sistema; o
    conteúdo aparece sem depender de JavaScript (o quiz e os sinais do e-mail
    são extras).

    Saúda pelo primeiro nome quando a landing passa ``?nome=`` (o GoPhish
    substitui ``{{.FirstName}}`` no redirecionamento): o ``%%NOME%%`` é trocado
    em tempo de execução por :func:`educativa_html`, já escapado.

    Args:
        titulo_isca: Nome da isca (aparece no texto; escapado).
        abertura: Frase em HTML confiável que descreve a mensagem falsa recebida.
        sinais: Itens da lista "sinais de golpe desta isca" (escapados).

    Returns:
        O HTML completo da página, com ``%%NOME%%`` ainda a substituir.
    """
    itens = "".join("<li>" + html.escape(s) + "</li>" for s in sinais)
    return (
        _EDUCATIVA_PAGINA.replace("__LOGO__", _assets.LOGO)
        .replace("__DATACENTER__", _assets.DATACENTER)
        .replace("__BANCADA__", _assets.BANCADA)
        .replace("__TELAS__", _assets.TELAS)
        .replace("__CELULAR__", _assets.CELULAR)
        .replace("__TITULO__", html.escape(titulo_isca))
        .replace("__ABERTURA__", abertura)
        .replace("__SINAIS__", itens)
    )


# ── Iscas ─────────────────────────────────────────────────────────────────────

ISCA_SENHA_M365 = "senha-m365-expirando"
ISCA_RH_PREMIO = "rh-premio-surpresa"
ISCA_ARQUIVO = "arquivo-compartilhado"
ISCA_NOTA_FISCAL = "nota-fiscal-fornecedor"
ISCA_HOLERITE = "holerite-disponivel"
ISCA_CHAT = "mensagem-chat-corporativo"
ISCA_ENTREGA = "entrega-retida-taxa"
ISCA_MFA_QR = "reativar-mfa-qr"

_LOGIN = _campo("email", "E-mail corporativo", "email") + "\n    " + _campo("password", "Senha", "password")

ISCAS: dict[str, Isca] = {
    ISCA_SENHA_M365: Isca(
        id=ISCA_SENHA_M365,
        rotulo="Senha do e-mail expirando",
        template_nome="Senha M365 expirando",
        landing_nome="Login M365 (simulação)",
        assunto="Sua senha corporativa expira em 24 horas",
        email_html=_email(
            "#0067b8",
            "Conta Corporativa",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">A senha da sua conta corporativa <strong>vai expirar em 24 horas</strong>. '
            "Para não perder o acesso ao e-mail e aos arquivos, confirme sua senha atual.</p>",
            "Manter minha senha",
        ),
        email_text="Sua senha corporativa expira em 24 horas. Acesse {{.URL}} para mantê-la.",
        landing_html=_landing(
            "#0067b8",
            "Conta Corporativa",
            "Entrar",
            "Confirme sua conta corporativa para manter sua senha.",
            _LOGIN,
            "Entrar",
        ),
        educativa_html=_educativa(
            "aviso de senha expirando",
            'O e-mail usava <strong>urgência</strong> ("expira em 24h") para você agir sem pensar e digitar a senha.',
            (
                'Urgência e prazo curto ("expira em 24 horas").',
                "Pede a sua senha num link em vez do portal oficial.",
                "Endereço do link diferente do site que você costuma usar.",
            ),
        ),
        captura_credenciais=True,
        sinais=("Urgência", "Pede senha fora do portal"),
    ),
    ISCA_RH_PREMIO: Isca(
        id=ISCA_RH_PREMIO,
        rotulo="RH — prêmio surpresa",
        template_nome="RH — prêmio surpresa",
        landing_nome="Inscrição prêmio (simulação)",
        assunto="🎁 Inscrições abertas: concorra a um prêmio surpresa (vagas limitadas)",
        email_html=_email(
            "#2e7d32",
            "Recursos Humanos",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">O RH preparou uma <strong>campanha de valorização</strong>! Quem se inscrever '
            "concorre a um <strong>prêmio surpresa</strong> no sorteio desta sexta. <strong>Vagas limitadas</strong>.</p>",
            "Quero participar",
        ),
        email_text="O RH está com inscrições abertas para concorrer a um prêmio surpresa. Vagas limitadas! {{.URL}}",
        landing_html=_landing(
            "#2e7d32",
            "Recursos Humanos",
            "Inscrição no sorteio",
            "Preencha para concorrer ao prêmio surpresa. Sorteio nesta sexta.",
            _campo("nome", "Nome completo") + "\n    " + _campo("email", "E-mail corporativo", "email"),
            "Confirmar inscrição",
        ),
        educativa_html=_educativa(
            "convite para um sorteio com prêmio",
            "O e-mail usava um <strong>prêmio bom demais</strong> e <strong>pressa</strong> para você se inscrever "
            "sem desconfiar.",
            (
                'Prêmio ou recompensa boa demais ("você foi sorteado").',
                'Escassez e pressa ("vagas limitadas", "só até sexta").',
                "Pede seus dados num link, fora dos canais oficiais do RH.",
            ),
        ),
        captura_credenciais=False,
    ),
    ISCA_ARQUIVO: Isca(
        id=ISCA_ARQUIVO,
        rotulo="Arquivo compartilhado com você",
        template_nome="Arquivo compartilhado (simulação)",
        landing_nome="Login arquivos (simulação)",
        assunto="Um documento foi compartilhado com você: “Planilha de reajuste 2027”",
        email_html=_email(
            "#1a73a7",
            "Arquivos Compartilhados",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">Um colega compartilhou o documento '
            "<strong>“Planilha de reajuste 2027.xlsx”</strong> com você. O acesso expira em 48 horas.</p>"
            '<p style="margin:0 0 16px;">Entre com sua conta corporativa para abrir o arquivo.</p>',
            "Abrir documento",
        ),
        email_text="Compartilharam a 'Planilha de reajuste 2027' com você. Abra em {{.URL}}",
        landing_html=_landing(
            "#1a73a7",
            "Arquivos Compartilhados",
            "Entrar para abrir",
            "Confirme sua conta corporativa para ver o documento compartilhado.",
            _LOGIN,
            "Abrir documento",
        ),
        educativa_html=_educativa(
            "aviso de documento compartilhado",
            "A isca usava <strong>curiosidade</strong> (um arquivo sobre salários) para você entrar com a conta.",
            (
                "Nome de arquivo chamativo (salários, reajuste, demissões).",
                "Pede login para “abrir” um arquivo que você não esperava.",
                "Quem compartilhou não avisou por outro canal.",
                "Passe o mouse no link: o endereço não é o do portal real.",
            ),
        ),
        captura_credenciais=False,
    ),
    ISCA_NOTA_FISCAL: Isca(
        id=ISCA_NOTA_FISCAL,
        rotulo="NF-e / boleto de fornecedor (Financeiro)",
        template_nome="NF-e fornecedor (simulação)",
        landing_nome="Download NF-e (simulação)",
        assunto="NF-e e boleto pendentes — vencimento amanhã",
        email_html=_email(
            "#b26a00",
            "Portal de Notas Fiscais",
            '<p style="margin:0 0 16px;">Prezado(a),</p>'
            '<p style="margin:0 0 16px;">Há uma <strong>nota fiscal e um boleto pendentes</strong> em nome da sua '
            "empresa, com <strong>vencimento amanhã</strong>. Evite juros e protesto baixando o documento agora.</p>",
            "Baixar nota e boleto",
        ),
        email_text="NF-e e boleto pendentes, vencem amanhã. Baixe em {{.URL}}",
        landing_html=_landing(
            "#b26a00",
            "Portal de Notas Fiscais",
            "Baixar documento",
            "Informe os dados da empresa para liberar o download da NF-e e do boleto.",
            _campo("cnpj", "CNPJ da empresa") + "\n    " + _campo("email", "E-mail para envio", "email"),
            "Liberar download",
        ),
        educativa_html=_educativa(
            "cobrança de nota fiscal",
            "A isca mirava quem lida com pagamentos, com <strong>medo de juros/protesto</strong> e pressa.",
            (
                "Vencimento “amanhã” ou dívida que você não reconhece.",
                "Boleto ou anexo vindo de fora do seu fluxo normal de compras.",
                "Pede CNPJ e dados para “liberar” o download.",
                "Confirme sempre com o fornecedor pelos contatos já conhecidos.",
            ),
        ),
        captura_credenciais=False,
    ),
    ISCA_HOLERITE: Isca(
        id=ISCA_HOLERITE,
        rotulo="Holerite / informe de rendimentos (RH)",
        template_nome="Holerite disponível (simulação)",
        landing_nome="Acesso holerite (simulação)",
        assunto="Seu holerite e informe de rendimentos já estão disponíveis",
        email_html=_email(
            "#5e35b1",
            "Portal do Colaborador",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">Seu <strong>holerite</strong> e o <strong>informe de rendimentos</strong> do '
            "mês já estão disponíveis. Acesse com seu login para conferir e baixar.</p>",
            "Ver meu holerite",
        ),
        email_text="Seu holerite e informe de rendimentos estão disponíveis. Acesse {{.URL}}",
        landing_html=_landing(
            "#5e35b1",
            "Portal do Colaborador",
            "Acessar meus documentos",
            "Entre para ver seu holerite e informe de rendimentos.",
            _campo("cpf", "CPF") + "\n    " + _campo("password", "Senha do portal", "password"),
            "Acessar",
        ),
        educativa_html=_educativa(
            "aviso de holerite disponível",
            "A isca usava um assunto que <strong>quase todo mundo quer ver</strong> (seu pagamento) para pegar o login.",
            (
                "Pede CPF e senha num link que chegou por e-mail.",
                "Assunto pessoal (salário) que desarma a desconfiança.",
                "Acesse o portal do colaborador pelo caminho de sempre, não pelo link.",
            ),
        ),
        captura_credenciais=False,
    ),
    ISCA_CHAT: Isca(
        id=ISCA_CHAT,
        rotulo="Mensagem não lida no chat corporativo",
        template_nome="Mensagem chat (simulação)",
        landing_nome="Login chat (simulação)",
        assunto="Você tem 1 mensagem não lida no chat corporativo",
        email_html=_email(
            "#3a4db0",
            "Chat Corporativo",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">Você tem <strong>1 mensagem não lida</strong> de um colega no chat '
            "corporativo há 2 dias. Entre para ler e responder antes que expire.</p>",
            "Ler mensagem",
        ),
        email_text="Você tem 1 mensagem não lida no chat corporativo. Leia em {{.URL}}",
        landing_html=_landing(
            "#3a4db0",
            "Chat Corporativo",
            "Entrar no chat",
            "Confirme sua conta para ver a mensagem.",
            _LOGIN,
            "Entrar",
        ),
        educativa_html=_educativa(
            "aviso de mensagem no chat",
            "A isca imitava uma <strong>notificação do dia a dia</strong>, que a gente clica no automático.",
            (
                "Notificação por e-mail de algo que você já vê dentro do app.",
                "Pede login de novo, fora do aplicativo de chat.",
                "“Mensagem vai expirar” para criar pressa.",
            ),
        ),
        captura_credenciais=False,
    ),
    ISCA_ENTREGA: Isca(
        id=ISCA_ENTREGA,
        rotulo="Entrega retida com taxa (transportadora)",
        template_nome="Entrega retida (simulação)",
        landing_nome="Liberar entrega (simulação)",
        assunto="Sua encomenda está retida — confirme os dados para liberar",
        email_html=_email(
            "#c05621",
            "Portal de Entregas",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">Uma encomenda em seu nome está <strong>retida</strong> por falta de '
            "confirmação de endereço. Atualize seus dados para liberar a entrega e evitar a devolução.</p>",
            "Confirmar e liberar entrega",
        ),
        email_text="Sua encomenda está retida. Confirme os dados em {{.URL}}",
        # A landing pede só nome, telefone e CEP — NUNCA dados de cartão nem pagamento.
        landing_html=_landing(
            "#c05621",
            "Portal de Entregas",
            "Confirmar entrega",
            "Confirme seus dados de contato para liberar a encomenda. (Não é cobrada nenhuma taxa.)",
            _campo("nome", "Nome completo")
            + "\n    "
            + _campo("telefone", "Telefone", "tel")
            + "\n    "
            + _campo("cep", "CEP"),
            "Liberar entrega",
        ),
        educativa_html=_educativa(
            "aviso de encomenda retida",
            "A isca misturava uma <strong>entrega que você talvez espere</strong> com a ameaça de perder a encomenda.",
            (
                "Fala de uma encomenda retida que você não reconhece.",
                "Pressa e ameaça de devolução para você confirmar na hora.",
                "Golpes assim costumam pedir uma <strong>taxa e dados de cartão</strong> — nunca pague por um link de e-mail.",
                "Rastreie direto no site da transportadora, pelo código oficial.",
            ),
        ),
        captura_credenciais=False,
    ),
    ISCA_MFA_QR: Isca(
        id=ISCA_MFA_QR,
        rotulo="Reative seu MFA (QR code)",
        template_nome="Reativar MFA QR (simulação)",
        landing_nome="Reativar MFA (simulação)",
        assunto="Ação necessária: reative a verificação em duas etapas (MFA)",
        # O GoPhish não gera um QR por destinatário (o QR teria de conter a {{.URL}}
        # única de cada pessoa, com o rid de rastreio). Por isso usamos link + texto;
        # a educativa explica o risco de QR em e-mail. Um QR estático apontaria todos
        # para a mesma URL e perderia o rastreio por pessoa.
        email_html=_email(
            "#00695c",
            "Segurança da Conta",
            '<p style="margin:0 0 16px;">Olá,</p>'
            '<p style="margin:0 0 16px;">A <strong>verificação em duas etapas (MFA)</strong> da sua conta foi '
            "desativada. Para manter o acesso, reative agora pelo botão abaixo ou lendo o QR code com o celular.</p>"
            '<p style="margin:0 0 16px;text-align:center;color:#00695c;font-size:13px;">'
            "[ QR code de reativação ]<br>(aponte a câmera para o endereço abaixo)</p>",
            "Reativar MFA agora",
        ),
        email_text="Reative sua verificação em duas etapas (MFA) em {{.URL}}",
        landing_html=_landing(
            "#00695c",
            "Segurança da Conta",
            "Reativar verificação em duas etapas",
            "Entre com sua conta corporativa para reativar o MFA.",
            _LOGIN,
            "Reativar MFA",
        ),
        educativa_html=_educativa(
            "pedido para reativar o MFA",
            "A isca usava um <strong>QR code</strong> e um assunto de “segurança” para parecer legítima — e o QR leva o "
            "celular para longe das proteções do computador.",
            (
                "QR code em e-mail levando a uma tela de login.",
                "Lido pelo celular, foge dos filtros e do antivírus do computador.",
                "“Sua segurança foi desativada” para criar medo e pressa.",
                "Reative o MFA só pelas configurações da sua conta, nunca por um QR recebido.",
            ),
        ),
        captura_credenciais=False,
    ),
}

ISCA_PADRAO = ISCA_SENHA_M365


def obter(isca_id: str | None) -> Isca | None:
    """Devolve a isca pelo id (ou a padrão se ``isca_id`` for vazio); ``None`` se desconhecida.

    Args:
        isca_id: Id da isca, ou vazio/``None`` para a padrão.

    Returns:
        A :class:`Isca` correspondente, ou ``None`` se o id for inválido.
    """
    return ISCAS.get(isca_id or ISCA_PADRAO)


def opcoes() -> list[dict[str, str]]:
    """Lista ``{"id", "rotulo"}`` das iscas, para o seletor da tela."""
    return [{"id": i.id, "rotulo": i.rotulo} for i in ISCAS.values()]


def _primeiro_nome(nome: str) -> str:
    """Primeiro nome, higienizado, para a saudação (ou "" se vazio/não substituído)."""
    limpo = " ".join((nome or "").split())
    if not limpo or "{{" in limpo:  # GoPhish não substituiu {{.FirstName}}
        return ""
    primeiro = limpo.split(" ")[0][:40]
    return primeiro if primeiro.replace("-", "").replace("'", "").isalpha() else ""


def educativa_html(isca_id: str | None, nome: str = "") -> str:
    """HTML da página educativa da isca (cai na padrão se o id for desconhecido).

    Args:
        isca_id: Id da isca.
        nome: Primeiro nome de quem caiu (do GoPhish, via ``?nome=``), para a
            saudação. Vazio ou não substituído → sem nome.

    Returns:
        O HTML pronto, já com a saudação.
    """
    isca = obter(isca_id) or ISCAS[ISCA_PADRAO]
    primeiro = _primeiro_nome(nome)
    # Dupla proteção contra XSS refletido: `_primeiro_nome` já só deixa passar
    # letras (via `.isalpha()`), e aqui o valor é escapado no ponto de inserção
    # no HTML, para nunca devolver `?nome=` cru na resposta.
    saudacao = ", " + html.escape(primeiro, quote=True) if primeiro else ""
    return isca.educativa_html.replace("%%NOME%%", saudacao)


def educativa_html_gophish(isca_id: str | None) -> str:
    """HTML da educativa para hospedar como *landing* no GoPhish (fluxo "opção A").

    No fluxo A, o link do e-mail cai direto nesta página (sem tela de senha): a
    landing do GoPhish é a própria educativa. Como quem renderiza é o GoPhish, e
    não o app, a saudação usa o token ``{{.FirstName}}`` dele no lugar do
    ``%%NOME%%``. O ``{{if .FirstName}}`` mantém a frase natural também quando o
    alvo não tem nome (vira apenas "Olá."). O token é preenchido pelo GoPhish a
    partir dos dados do grupo, montados pelo app — nenhuma entrada do visitante é
    refletida aqui, então não há a via de XSS que a rota do app (``%%NOME%%`` +
    ``html.escape``) precisa cobrir.

    Args:
        isca_id: Id da isca (cai na padrão se desconhecido).

    Returns:
        O HTML completo da educativa, com o token do GoPhish na saudação.
    """
    isca = obter(isca_id) or ISCAS[ISCA_PADRAO]
    return isca.educativa_html.replace("%%NOME%%", "{{if .FirstName}}, {{.FirstName}}{{end}}")
