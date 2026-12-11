"""Testes do serviço de leitura do GoPhish (só leitura, sem rede real)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from itgov.services import gophish, phishing_material

_URL = "https://gophish-teste:3333"
_M365 = phishing_material.ISCAS[phishing_material.ISCA_SENHA_M365]
_RH = phishing_material.ISCAS[phishing_material.ISCA_RH_PREMIO]


@pytest.fixture
def credenciais(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOPHISH_API_URL", _URL)
    monkeypatch.setenv("GOPHISH_API_KEY", "chave-secreta")
    monkeypatch.delenv("GOPHISH_VERIFY_TLS", raising=False)


def _summary(campanhas: list[dict]) -> dict:
    return {"total": len(campanhas), "campaigns": campanhas}


def _camp(cid: int, nome: str, criada: str, **stats: int) -> dict:
    base = {"total": 0, "sent": 0, "opened": 0, "clicked": 0, "submitted_data": 0, "email_reported": 0, "error": 0}
    return {
        "id": cid,
        "name": nome,
        "status": "Completed",
        "created_date": criada,
        "launch_date": criada,
        "stats": base | stats,
    }


def test_configurado_depende_das_duas_variaveis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOPHISH_API_URL", raising=False)
    monkeypatch.delenv("GOPHISH_API_KEY", raising=False)
    assert gophish.configurado() is False
    monkeypatch.setenv("GOPHISH_API_URL", _URL)
    assert gophish.configurado() is False
    monkeypatch.setenv("GOPHISH_API_KEY", "x")
    assert gophish.configurado() is True


@respx.mock
def test_listar_campanhas_mapeia_stats_e_ordena_por_data(credenciais: None) -> None:
    respx.get(f"{_URL}/api/campaigns/summary").mock(
        return_value=httpx.Response(
            200,
            json=_summary(
                [
                    _camp(1, "Antiga", "2026-01-01T10:00:00Z", total=10, clicked=2, email_reported=1),
                    _camp(2, "Nova", "2026-06-01T10:00:00Z", total=50, clicked=5, email_reported=20),
                ]
            ),
        )
    )
    campanhas = gophish.listar_campanhas()
    assert [c.nome for c in campanhas] == ["Nova", "Antiga"]  # mais nova primeiro
    nova = campanhas[0]
    assert (nova.alvos, nova.clicaram, nova.reportaram) == (50, 5, 20)
    assert nova.taxa_clique == 0.1 and nova.taxa_reporte == 0.4


def test_taxas_com_zero_alvos_nao_dividem_por_zero() -> None:
    c = gophish._campanha({"id": 1, "name": "vazia", "stats": {}})
    assert c.taxa_clique == 0.0 and c.taxa_reporte == 0.0


def test_painel_sem_configuracao(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOPHISH_API_URL", raising=False)
    monkeypatch.delenv("GOPHISH_API_KEY", raising=False)
    painel = gophish.painel()
    assert painel == {"configurado": False, "erro": "", "campanhas": [], "resumo": {}}


@respx.mock
def test_painel_agrega_resumo_geral(credenciais: None) -> None:
    respx.get(f"{_URL}/api/campaigns/summary").mock(
        return_value=httpx.Response(
            200,
            json=_summary(
                [
                    _camp(1, "A", "2026-01-01T10:00:00Z", total=100, clicked=10, email_reported=5, submitted_data=3),
                    _camp(2, "B", "2026-02-01T10:00:00Z", total=100, clicked=30, email_reported=15, submitted_data=7),
                ]
            ),
        )
    )
    resumo = gophish.painel()["resumo"]
    assert resumo["campanhas"] == 2
    assert resumo["alvos"] == 200 and resumo["clicaram"] == 40 and resumo["reportaram"] == 20
    assert resumo["caíram"] == 10
    assert resumo["taxa_clique"] == 0.2 and resumo["taxa_reporte"] == 0.1


@respx.mock
def test_painel_engole_erro_http(credenciais: None) -> None:
    respx.get(f"{_URL}/api/campaigns/summary").mock(return_value=httpx.Response(502))
    painel = gophish.painel()
    assert painel["configurado"] is True and painel["campanhas"] == []
    assert "GoPhish" in painel["erro"]


def test_endpoint_phishing_responde_sem_configuracao(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOPHISH_API_URL", raising=False)
    monkeypatch.delenv("GOPHISH_API_KEY", raising=False)
    dados = authed_client.get("/api/v1/cyber/phishing").get_json()
    assert dados == {"configurado": False, "erro": "", "campanhas": [], "resumo": {}}


def test_endpoint_phishing_exige_login(factory_client) -> None:
    assert factory_client.get("/api/v1/cyber/phishing").status_code == 401


def test_pagina_cyber_tem_aba_phishing(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_cyber_page import _mock_fontes

    monkeypatch.setenv("ACRONIS_BASE_URL", "https://acronis.test")
    _mock_fontes(monkeypatch)
    html = authed_client.get("/gov/cyber/phishing").get_data(as_text=True)
    assert "Phishing" in html and "/api/v1/cyber/phishing" in html


# ── Escrita (montar e disparar campanhas) ───────────────────────────────────


@respx.mock
def test_listar_smtp_devolve_nomes(credenciais: None) -> None:
    respx.get(f"{_URL}/api/smtp/").mock(
        return_value=httpx.Response(200, json=[{"name": "M365"}, {"name": "Teste"}, {"id": 3}])
    )
    assert gophish.listar_smtp() == ["M365", "Teste"]


def test_criar_smtp_exige_campos(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError):
        gophish.criar_smtp("", "h", "u", "s", "r")


def test_criar_smtp_rejeita_email_sem_arroba(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError, match="e-mail"):
        gophish.criar_smtp("M365", "smtp.office365.com:587", "u", "s", "apenas-texto")


@respx.mock
def test_criar_smtp_posta_perfil_com_remetente_sanitizado(credenciais: None) -> None:
    rota = respx.post(f"{_URL}/api/smtp/").mock(return_value=httpx.Response(201, json={"id": 1}))
    # Formatos RFC 5322 e prefixos "De:" devem ser sanitizados para o e-mail puro que o GoPhish aceita
    gophish.criar_smtp("M365", "smtp.office365.com:587", "u@x", "senha", "De: Avisos TI <ti@x.com>")
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["interface_type"] == "SMTP" and corpo["from_address"] == "ti@x.com"


@respx.mock
def test_garantir_material_cria_quando_falta(credenciais: None) -> None:
    respx.get(f"{_URL}/api/templates/").mock(return_value=httpx.Response(200, json=[]))
    respx.get(f"{_URL}/api/pages/").mock(return_value=httpx.Response(200, json=[]))
    pt = respx.post(f"{_URL}/api/templates/").mock(return_value=httpx.Response(201, json={"id": 1}))
    pp = respx.post(f"{_URL}/api/pages/").mock(return_value=httpx.Response(201, json={"id": 1}))
    gophish.garantir_material(phishing_material.ISCA_SENHA_M365, "https://noc/phishing/educativo")
    assert pt.called and pp.called
    pagina = json.loads(pp.calls.last.request.content)
    assert pagina["name"] == _M365.landing_nome
    # Fluxo A: a landing é a própria educativa, não captura nada e usa o token do GoPhish.
    assert pagina["capture_credentials"] is False and pagina["capture_passwords"] is False
    assert "era um <em>teste</em>" in pagina["html"]
    assert "{{.FirstName}}" in pagina["html"] and "%%NOME%%" not in pagina["html"]
    assert 'name="password"' not in pagina["html"]


@respx.mock
def test_garantir_material_rh_nao_captura_credenciais(credenciais: None) -> None:
    respx.get(f"{_URL}/api/templates/").mock(return_value=httpx.Response(200, json=[]))
    respx.get(f"{_URL}/api/pages/").mock(return_value=httpx.Response(200, json=[]))
    pt = respx.post(f"{_URL}/api/templates/").mock(return_value=httpx.Response(201, json={"id": 1}))
    pp = respx.post(f"{_URL}/api/pages/").mock(return_value=httpx.Response(201, json={"id": 1}))
    gophish.garantir_material(phishing_material.ISCA_RH_PREMIO, "https://noc/phishing/educativo/rh-premio-surpresa")
    template = json.loads(pt.calls.last.request.content)
    pagina = json.loads(pp.calls.last.request.content)
    assert template["name"] == _RH.template_nome and template["subject"] == _RH.assunto
    # Isca do RH não guarda NADA do que a pessoa digita (nem senha, nem nome/e-mail).
    assert pagina["name"] == _RH.landing_nome
    assert pagina["capture_credentials"] is False and pagina["capture_passwords"] is False
    assert "era um <em>teste</em>" in pagina["html"]


@respx.mock
def test_garantir_material_landing_e_a_educativa_sem_formulario(credenciais: None) -> None:
    """Fluxo A: a landing é a educativa (sem campo de senha) e cai direto no clique."""
    respx.get(f"{_URL}/api/templates/").mock(return_value=httpx.Response(200, json=[]))
    respx.get(f"{_URL}/api/pages/").mock(return_value=httpx.Response(200, json=[]))
    respx.post(f"{_URL}/api/templates/").mock(return_value=httpx.Response(201, json={"id": 1}))
    pp = respx.post(f"{_URL}/api/pages/").mock(return_value=httpx.Response(201, json={"id": 1}))
    gophish.garantir_material(phishing_material.ISCA_SENHA_M365)
    pagina = json.loads(pp.calls.last.request.content)
    esperada = gophish._com_marca(phishing_material.educativa_html_gophish(phishing_material.ISCA_SENHA_M365))
    assert pagina["html"] == esperada
    assert 'type="password"' not in pagina["html"] and 'name="password"' not in pagina["html"]


def test_garantir_material_isca_desconhecida(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError):
        gophish.garantir_material("nao-existe", "https://noc/educativo")


@respx.mock
def test_garantir_material_nao_duplica(credenciais: None) -> None:
    respx.get(f"{_URL}/api/templates/").mock(return_value=httpx.Response(200, json=[{"name": _M365.template_nome}]))
    em_dia = {
        "id": 7,
        "name": _M365.landing_nome,
        "html": _como_gophish_salva(
            gophish._com_marca(phishing_material.educativa_html_gophish(phishing_material.ISCA_SENHA_M365))
        ),
        "capture_credentials": False,
        "capture_passwords": False,
    }
    respx.get(f"{_URL}/api/pages/").mock(return_value=httpx.Response(200, json=[em_dia]))
    pt = respx.post(f"{_URL}/api/templates/")
    pp = respx.post(f"{_URL}/api/pages/")
    pu = respx.put(f"{_URL}/api/pages/7")
    gophish.garantir_material(phishing_material.ISCA_SENHA_M365, "https://noc/educativo")
    assert not pt.called and not pp.called and not pu.called


@respx.mock
def test_garantir_material_atualiza_landing_antiga_que_capturava_senha(credenciais: None) -> None:
    """Landing criada antes do fluxo A (login falso com captura) é trocada pela educativa."""
    respx.get(f"{_URL}/api/templates/").mock(return_value=httpx.Response(200, json=[{"name": _M365.template_nome}]))
    antiga = {
        "id": 1,
        "name": _M365.landing_nome,
        "html": '<form><input type="password" name="password"></form>',
        "capture_credentials": True,
        "capture_passwords": False,
    }
    respx.get(f"{_URL}/api/pages/").mock(return_value=httpx.Response(200, json=[antiga]))
    pp = respx.post(f"{_URL}/api/pages/")
    pu = respx.put(f"{_URL}/api/pages/1").mock(return_value=httpx.Response(200, json={"id": 1}))
    gophish.garantir_material(phishing_material.ISCA_SENHA_M365)
    assert pu.called and not pp.called
    pagina = json.loads(pu.calls.last.request.content)
    assert pagina["id"] == 1 and pagina["name"] == _M365.landing_nome
    assert pagina["capture_credentials"] is False and pagina["capture_passwords"] is False
    assert pagina["html"] == gophish._com_marca(
        phishing_material.educativa_html_gophish(phishing_material.ISCA_SENHA_M365)
    )


def _como_gophish_salva(html: str) -> str:
    """Imita a reformatação do GoPhish ao salvar: DOCTYPE maiúsculo, sem quebras de linha, ``<meta/>``."""
    import re as _re

    saida = html.replace("<!doctype html>", "<!DOCTYPE html>").replace("\n", "")
    return _re.sub(r"<meta([^>]*?)>", r"<meta\1/>", saida)


def test_marca_sobrevive_a_reformatacao_do_gophish() -> None:
    html = phishing_material.educativa_html_gophish(phishing_material.ISCA_SENHA_M365)
    marcado = gophish._com_marca(html)
    assert gophish._marca(marcado) and gophish._marca(_como_gophish_salva(marcado)) == gophish._marca(marcado)
    assert marcado.count('name="itgov-landing"') == 1 and "<head" in marcado.split("itgov-landing")[0]
    # outro conteúdo, outra marca; sem marca (página antiga), vazio
    assert gophish._marca(gophish._com_marca(html + " ")) != gophish._marca(marcado)
    assert gophish._marca(html) == ""
    assert gophish._com_marca("<p>sem head</p>").startswith('<meta name="itgov-landing"')


@respx.mock
def test_garantir_material_atualiza_landing_sem_marca_ou_de_versao_antiga(credenciais: None) -> None:
    """Página igual mas sem a marca (salva antes desta versão) ou com marca velha: regrava uma vez."""
    html = phishing_material.educativa_html_gophish(phishing_material.ISCA_SENHA_M365)
    for salvo in (_como_gophish_salva(html), _como_gophish_salva(gophish._com_marca(html + "<!-- v0 -->"))):
        respx.reset()
        respx.get(f"{_URL}/api/templates/").mock(return_value=httpx.Response(200, json=[{"name": _M365.template_nome}]))
        atual = {
            "id": 1,
            "name": _M365.landing_nome,
            "html": salvo,
            "capture_credentials": False,
            "capture_passwords": False,
        }
        respx.get(f"{_URL}/api/pages/").mock(return_value=httpx.Response(200, json=[atual]))
        pu = respx.put(f"{_URL}/api/pages/1").mock(return_value=httpx.Response(200, json={"id": 1}))
        gophish.garantir_material(phishing_material.ISCA_SENHA_M365)
        assert pu.called


def test_criar_grupo_exige_email_valido(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError):
        gophish.criar_grupo("grupo", ["sem-arroba", "   "])


@respx.mock
def test_criar_grupo_monta_alvos(credenciais: None) -> None:
    respx.get(f"{_URL}/api/groups/").mock(return_value=httpx.Response(200, json=[]))
    rota = respx.post(f"{_URL}/api/groups/").mock(return_value=httpx.Response(201, json={"id": 1}))
    gophish.criar_grupo("Piloto", ["a@x.com", "ruim", "b@x.com", "a@x.com"], {"a@x.com": ("Ana Lima", "RH")})
    corpo = json.loads(rota.calls.last.request.content)
    assert [t["email"] for t in corpo["targets"]] == ["a@x.com", "b@x.com"]
    assert corpo["targets"][0]["first_name"] == "Ana" and corpo["targets"][0]["last_name"] == "Lima"
    assert corpo["targets"][0]["position"] == "RH"


@respx.mock
def test_criar_grupo_atualiza_quando_ja_existe(credenciais: None) -> None:
    respx.get(f"{_URL}/api/groups/").mock(return_value=httpx.Response(200, json=[{"id": 7, "name": "Piloto"}]))
    rota = respx.put(f"{_URL}/api/groups/7").mock(return_value=httpx.Response(200, json={"id": 7}))
    gophish.criar_grupo("Piloto", ["a@x.com"])
    assert rota.called
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["id"] == 7 and corpo["targets"][0]["email"] == "a@x.com"


def test_disparar_campanha_exige_campos(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError):
        gophish.disparar_campanha("c", "g", "", "http://x", phishing_material.ISCA_SENHA_M365)


def test_disparar_campanha_rejeita_isca_desconhecida(credenciais: None) -> None:
    with pytest.raises(gophish.PhishingError):
        gophish.disparar_campanha("c", "g", "M365", "http://x", "nao-existe")


@respx.mock
def test_disparar_campanha_usa_material_da_isca(credenciais: None) -> None:
    rota = respx.post(f"{_URL}/api/campaigns/").mock(return_value=httpx.Response(201, json={"id": 42}))
    cid = gophish.disparar_campanha(
        "Piloto", "Piloto — alvos", "M365", "http://172.29.2.11:8080/", phishing_material.ISCA_SENHA_M365
    )
    assert cid == 42
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["template"]["name"] == _M365.template_nome and corpo["page"]["name"] == _M365.landing_nome
    assert corpo["url"] == "http://172.29.2.11:8080"


@respx.mock
def test_disparar_campanha_rh_usa_material_do_rh(credenciais: None) -> None:
    rota = respx.post(f"{_URL}/api/campaigns/").mock(return_value=httpx.Response(201, json={"id": 7}))
    gophish.disparar_campanha(
        "Piloto RH", "Piloto RH — alvos", "RH", "http://172.29.2.11:8080", phishing_material.ISCA_RH_PREMIO
    )
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["template"]["name"] == _RH.template_nome and corpo["page"]["name"] == _RH.landing_nome


def test_opcoes_lista_as_duas_iscas() -> None:
    ids = {o["id"] for o in phishing_material.opcoes()}
    assert phishing_material.ISCA_SENHA_M365 in ids and phishing_material.ISCA_RH_PREMIO in ids


def test_obter_cai_na_padrao_quando_vazio_e_none_quando_invalida() -> None:
    assert phishing_material.obter("").id == phishing_material.ISCA_PADRAO
    assert phishing_material.obter("xpto") is None


@respx.mock
def test_disparar_campanha_agendada_envia_launch_date_em_utc(credenciais: None) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    rota = respx.post(f"{_URL}/api/campaigns/").mock(return_value=httpx.Response(201, json={"id": 9}))
    quando = datetime(2026, 12, 10, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
    gophish.disparar_campanha("C", "C — alvos", "M365", "http://x:8080", phishing_material.ISCA_SENHA_M365, quando)
    corpo = json.loads(rota.calls.last.request.content)
    assert corpo["launch_date"] == "2026-12-10T12:00:00Z"


def test_disparar_campanha_agendada_exige_fuso(credenciais: None) -> None:
    from datetime import datetime

    with pytest.raises(gophish.PhishingError):
        gophish.disparar_campanha(
            "C", "g", "M365", "http://x", phishing_material.ISCA_SENHA_M365, datetime(2026, 12, 10, 9, 0)
        )


def test_montar_resultados_cruza_timeline_e_status() -> None:
    dado = {
        "results": [
            {
                "email": "a@x.com",
                "first_name": "Ana",
                "last_name": "Lima",
                "status": "Clicked Link",
                "reported": False,
                "position": "grupo:SEDE_HAUER",
            },
            {"email": "b@x.com", "first_name": "Beto", "last_name": "", "status": "Email Sent", "reported": True},
            {"email": "c@x.com", "first_name": "Cida", "last_name": "", "status": "Error", "reported": False},
        ],
        "timeline": [
            {"email": "a@x.com", "message": "Email Sent"},
            {"email": "a@x.com", "message": "Submitted Data"},
        ],
    }
    pessoas = {p.email: p for p in gophish.montar_resultados(dado)}
    assert pessoas["a@x.com"].enviou_dados and pessoas["a@x.com"].clicou and pessoas["a@x.com"].nome == "Ana Lima"
    assert pessoas["b@x.com"].enviado and pessoas["b@x.com"].reportou and not pessoas["b@x.com"].clicou
    assert pessoas["c@x.com"].erro
    assert pessoas["a@x.com"].posicao == "grupo:SEDE_HAUER" and pessoas["b@x.com"].posicao == ""


@respx.mock
def test_resultados_campanha_404_vira_phishing_error(credenciais: None) -> None:
    respx.get(f"{_URL}/api/campaigns/5/results").mock(return_value=httpx.Response(404, json={}))
    with pytest.raises(gophish.PhishingError):
        gophish.resultados_campanha(5)


def test_todas_as_iscas_tem_material_e_educativa_valida() -> None:
    for isca_id in phishing_material.ISCAS:
        isca = phishing_material.obter(isca_id)
        assert isca is not None
        assert "{{.URL}}" in isca.email_html and "{{.Tracker}}" in isca.email_html
        assert isca.template_nome and isca.landing_nome and isca.assunto
        html = phishing_material.educativa_html(isca_id, "Ana Maria")
        assert "simulação" in html and "Olá, Ana" in html
        assert "Reportar" in html and "Phishing" in html
        assert "era um <em>teste</em>" in html  # abertura pós-clique
        assert "{{" not in html.replace("{{.URL}}", "")


def test_iscas_novas_nao_capturam_credenciais() -> None:
    novas = [
        phishing_material.ISCA_ARQUIVO,
        phishing_material.ISCA_NOTA_FISCAL,
        phishing_material.ISCA_HOLERITE,
        phishing_material.ISCA_CHAT,
        phishing_material.ISCA_ENTREGA,
        phishing_material.ISCA_MFA_QR,
    ]
    for isca_id in novas:
        assert phishing_material.ISCAS[isca_id].captura_credenciais is False


def test_isca_entrega_nao_pede_cartao_nem_pagamento() -> None:
    landing = phishing_material.ISCAS[phishing_material.ISCA_ENTREGA].landing_html.lower()
    assert "cartão" not in landing and "cartao" not in landing and "cvv" not in landing
    assert 'name="cep"' in landing and 'name="telefone"' in landing


def test_educativa_sem_nome_nao_mostra_variavel() -> None:
    html = phishing_material.educativa_html(phishing_material.ISCA_ARQUIVO, "{{.FirstName}}")
    assert "{{.FirstName}}" not in html and "Olá." in html


def test_educativa_nome_malicioso_nao_vira_html() -> None:
    """XSS refletido: o ``?nome=`` do GoPhish nunca pode voltar como HTML cru."""
    html = phishing_material.educativa_html(phishing_material.ISCA_PADRAO, "<script>alert(1)</script>")
    # a entrada maliciosa some por inteiro (o filtro só deixa passar letras); o
    # payload não aparece em lugar nenhum (a página tem o próprio <script> do quiz).
    assert "alert(1)" not in html and "onerror" not in html
    assert "Olá." in html


def test_educativa_e_autocontida_para_rodar_no_gophish() -> None:
    """A educativa é servida no app E no GoPhish (:8080): imagens embutidas, sem /static."""
    import re

    html = phishing_material.educativa_html(phishing_material.ISCA_PADRAO, "Ana")
    assert "data:image/png;base64," in html  # logo
    assert "data:image/jpeg;base64," in html  # fotos
    assert "/static/" not in html
    assert re.search(r'<img[^>]+src="(?!data:)', html) is None  # nenhuma imagem externa
    # conteúdo aparece sem JS: o texto-chave está no HTML, não gerado por script
    sem_script = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    assert "Reportar" in sem_script and "Seis sinais" in sem_script


def test_educativa_usa_sinais_e_titulo_da_isca() -> None:
    html = phishing_material.educativa_html(phishing_material.ISCA_RH_PREMIO, "Ana")
    assert "prêmio" in html  # vem dos sinais/abertura da isca do RH


def test_educativa_gophish_usa_token_firstname() -> None:
    """Versão da educativa para a landing do GoPhish: nome pelo token, sem %%NOME%%."""
    html = phishing_material.educativa_html_gophish(phishing_material.ISCA_SENHA_M365)
    assert "{{if .FirstName}}, {{.FirstName}}{{end}}" in html
    assert "%%NOME%%" not in html
    assert "era um <em>teste</em>" in html  # mesma página pós-clique
    assert "data:image/png;base64," in html and "/static/" not in html  # autocontida


def test_educativa_gophish_cai_na_padrao_quando_invalida() -> None:
    assert phishing_material.educativa_html_gophish("nao-existe").count("<h1>") >= 1


def test_rota_educativo_escapa_nome_do_query(factory_client) -> None:
    """A rota pública /phishing/educativo não reflete o ``?nome=`` sem escapar."""
    resp = factory_client.get('/gov/phishing/educativo?nome=<img src=x onerror="alert(1)">')
    corpo = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "<img src=x" not in corpo and "onerror=" not in corpo


def test_educativa_tem_versao_para_celular() -> None:
    # Tela pequena: menos respiro, sem as fotos decorativas (o e-mail falso fica) e botões cheios.
    for html in (phishing_material.educativa_html(None, "Ana"), phishing_material.educativa_html_gophish(None)):
        assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
        assert "@media(max-width:640px)" in html
        assert "figure:not(.mail){display:none}" in html
