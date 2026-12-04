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
    return (
        '<!doctype html>\n<html lang="pt-BR">\n<head><meta charset="utf-8"></head>\n'
        '<body style="margin:0;padding:0;background:#f3f3f3;font-family:Segoe UI,Arial,sans-serif;">\n'
        '  <div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e3e3e3;">\n'
        '    <div style="background:' + barra_cor + ';padding:16px 24px;">\n'
        '      <span style="color:#ffffff;font-size:18px;font-weight:600;">' + barra_titulo + "</span>\n"
        "    </div>\n"
        '    <div style="padding:28px 24px;color:#1b1b1b;font-size:15px;line-height:1.55;">\n'
        "      " + corpo_html + "\n"
        '      <p style="margin:20px 0 24px;text-align:center;">\n'
        '        <a href="{{.URL}}" style="background:' + barra_cor + ";color:#ffffff;text-decoration:none;"
        'padding:12px 28px;border-radius:4px;font-size:15px;display:inline-block;">\n'
        "          " + botao_texto + "\n"
        "        </a>\n"
        "      </p>\n"
        '      <p style="margin:0 0 8px;color:#616161;font-size:13px;">\n'
        "        Se o botão não funcionar, copie e cole o endereço no navegador:<br>\n"
        '        <span style="color:' + barra_cor + ';">{{.URL}}</span>\n'
        "      </p>\n"
        '      <p style="margin:24px 0 0;color:#616161;font-size:12px;">Mensagem automática — não responda este e-mail.</p>\n'
        "    </div>\n  </div>\n  {{.Tracker}}\n</body>\n</html>\n"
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


def _educativa(titulo_isca: str, abertura: str, sinais: tuple[str, ...]) -> str:
    """Página educativa (pós-clique/envio), igual para todas as iscas.

    Saúda pelo primeiro nome quando a landing passa ``?nome=`` (o GoPhish
    substitui ``{{.FirstName}}`` no redirecionamento). Traz os sinais de golpe
    desta isca, o passo a passo do botão "Reportar Phishing" do Outlook e o
    contato da TI. O ``%%NOME%%`` é trocado em tempo de execução por
    :func:`educativa_html`.

    Args:
        titulo_isca: Nome da isca (aparece no texto).
        abertura: Frase que descreve a mensagem falsa recebida.
        sinais: Itens da lista "sinais de golpe".
    """
    itens = "".join("<li>" + s + "</li>\n      " for s in sinais)
    return (
        '<!doctype html>\n<html lang="pt-BR">\n<head>\n  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>Simulação de phishing — Governança de TI</title>\n  <style>\n"
        "    body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#f2f2f2;color:#1b1b1b;}\n"
        "    .caixa{max-width:600px;margin:60px auto;background:#fff;padding:44px;border-top:6px solid #c0392b;box-shadow:0 2px 6px rgba(0,0,0,.1);}\n"
        "    h1{font-size:24px;margin:0 0 6px;color:#c0392b;}\n"
        "    h2{font-size:16px;margin:24px 0 8px;color:#1b1b1b;}\n"
        "    p{font-size:15px;line-height:1.6;margin:0 0 14px;}\n"
        "    ul,ol{font-size:15px;line-height:1.7;margin:0 0 14px;padding-left:22px;}\n"
        "    .ok{background:#eafaf1;border-left:4px solid #2e7d32;padding:10px 14px;border-radius:4px;}\n"
        "    .rodape{color:#666;font-size:13px;margin-top:24px;border-top:1px solid #eee;padding-top:14px;}\n"
        '  </style>\n</head>\n<body>\n  <div class="caixa">\n'
        "    <h1>Isto era um teste de phishing</h1>\n"
        "    <p>Olá%%NOME%%! Este e-mail (" + titulo_isca + ") foi uma <strong>simulação</strong> da equipe de "
        "Governança de TI. <strong>Não guardamos</strong> nada do que você digitou — registramos apenas que a "
        "mensagem foi aberta ou o formulário enviado, para medir o quanto a empresa está preparada. Fique tranquilo: "
        "ninguém será exposto; o objetivo é treinar.</p>\n"
        "    <p>" + abertura + "</p>\n"
        "    <h2>Sinais de golpe neste tipo de mensagem</h2>\n"
        "    <ul>\n      " + itens + "</ul>\n"
        "    <h2>Como reportar no Outlook (leva 5 segundos)</h2>\n"
        "    <ol>\n"
        "      <li>Selecione o e-mail suspeito (não precisa abrir).</li>\n"
        '      <li>Clique no botão <strong>"Reportar Phishing"</strong> (ou "Reportar" &rarr; "Phishing") na barra do Outlook.</li>\n'
        "      <li>Confirme. O e-mail vai direto para a TI e some da sua caixa.</li>\n"
        "    </ol>\n"
        '    <p class="ok">Na dúvida, <strong>não clique e não responda</strong>: reporte. É sempre melhor reportar à toa do que cair num golpe.</p>\n'
        '    <p class="rodape">Dúvidas ou quer confirmar se um e-mail é real? Fale com a equipe de Governança de TI.</p>\n'
        "  </div>\n</body>\n</html>\n"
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
