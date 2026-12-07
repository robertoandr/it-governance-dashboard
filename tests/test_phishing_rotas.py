"""Rotas do assistente de phishing: alvos por grupo de e-mail (M365) e resultado/CSV por pessoa."""

from __future__ import annotations

import httpx
import pytest

from itgov.services import gophish, phishing_alvos
from itgov.services.gophish import ResultadoPessoa
from itgov.services.phishing_alvos import GrupoEmail, Indice, PessoaAlvo


def test_alvos_exige_login(factory_client) -> None:
    assert factory_client.get("/gov/cyber/phishing/alvos").status_code == 302


def test_alvos_sem_m365(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phishing_alvos, "configurado", lambda: False)
    r = authed_client.get("/gov/cyber/phishing/alvos")
    assert r.status_code == 200 and r.get_json() == {
        "configurado": False,
        "carregando": False,
        "opcoes": None,
        "pessoas": [],
    }


def _indice() -> Indice:
    return Indice(
        pessoas=[
            PessoaAlvo(email="a@x.com", nome="Ana Lima", unidade="Sede", departamento="RH", grupos=["g1"]),
            PessoaAlvo(email="b@x.com", nome="Beto", unidade="Hauer", departamento="TI", grupos=["g2"]),
        ],
        grupos=[GrupoEmail(id="g1", nome="SEDE_CENTRO", total=1), GrupoEmail(id="g2", nome="SEDE_HAUER", total=1)],
    )


def test_alvos_carregando(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phishing_alvos, "configurado", lambda: True)
    monkeypatch.setattr(phishing_alvos, "obter_indice", lambda: None)
    monkeypatch.setattr(phishing_alvos, "carregando", lambda: True)
    corpo = authed_client.get("/gov/cyber/phishing/alvos").get_json()
    assert corpo["carregando"] and corpo["opcoes"] is None


def test_alvos_sem_filtro_traz_opcoes_e_ninguem(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phishing_alvos, "configurado", lambda: True)
    monkeypatch.setattr(phishing_alvos, "obter_indice", _indice)
    corpo = authed_client.get("/gov/cyber/phishing/alvos").get_json()
    assert corpo["opcoes"]["total"] == 2 and [g["nome"] for g in corpo["opcoes"]["grupos"]] == [
        "SEDE_CENTRO",
        "SEDE_HAUER",
    ]
    assert corpo["pessoas"] == []


def test_alvos_filtra_por_grupo(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phishing_alvos, "configurado", lambda: True)
    monkeypatch.setattr(phishing_alvos, "obter_indice", _indice)
    corpo = authed_client.get("/gov/cyber/phishing/alvos?grupo=g2").get_json()
    assert corpo["opcoes"] is None  # a tela já tem as opções
    assert [(p["email"], p["grupo"]) for p in corpo["pessoas"]] == [("b@x.com", "SEDE_HAUER")]
    assert "grupos" not in corpo["pessoas"][0]


def test_disparar_grava_grupo_no_position(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import aprovacoes

    monkeypatch.setattr(aprovacoes, "aprovacao_ativa", lambda: False)
    monkeypatch.setattr(phishing_alvos, "obter_indice", _indice)
    monkeypatch.setattr(gophish, "garantir_material", lambda isca, url: None)
    criados: dict = {}
    monkeypatch.setattr(gophish, "criar_grupo", lambda nome, emails, detalhes: criados.update(detalhes))
    monkeypatch.setattr(gophish, "disparar_campanha", lambda *a, **k: 7)
    r = authed_client.post(
        "/gov/cyber/phishing/disparar",
        json={
            "nome": "Teste",
            "smtp": "M365",
            "isca": "senha_expirando",
            "emails": ["a@x.com", "b@x.com"],
            "grupos": ["g1"],
        },
    )
    assert r.get_json() == {"ok": True, "campanha_id": 7}
    assert criados["a@x.com"] == ("Ana Lima", "grupo:SEDE_CENTRO")
    assert criados["b@x.com"] == ("Beto", "TI")  # não veio por grupo: departamento


def test_resultados_json_por_pessoa(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gophish, "configurado", lambda: True)
    monkeypatch.setattr(
        gophish, "resultados_campanha", lambda cid: [ResultadoPessoa(email="a@x.com", enviado=True, clicou=True)]
    )
    monkeypatch.setattr(phishing_alvos, "obter", lambda: [PessoaAlvo(email="a@x.com", nome="Ana", unidade="Sede")])
    r = authed_client.get("/gov/cyber/phishing/campanhas/3/resultados")
    corpo = r.get_json()
    assert corpo["ok"] and corpo["pessoas"][0]["email"] == "a@x.com" and corpo["pessoas"][0]["unidade"] == "Sede"
    assert corpo["por_unidade"][0]["clicaram"] == 1


def test_resultados_csv_anexo(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gophish, "configurado", lambda: True)
    monkeypatch.setattr(gophish, "resultados_campanha", lambda cid: [ResultadoPessoa(email="a@x.com", enviado=True)])
    monkeypatch.setattr(phishing_alvos, "obter", lambda: None)
    r = authed_client.get("/gov/cyber/phishing/campanhas/3/resultados.csv")
    assert r.status_code == 200
    assert r.mimetype == "text/csv"
    assert "attachment" in r.headers["Content-Disposition"]
    assert r.get_data(as_text=True).startswith("﻿")


def test_resultados_campanha_inexistente_404(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    def _nao(cid: int) -> list[ResultadoPessoa]:
        raise gophish.PhishingError("não achou")

    monkeypatch.setattr(gophish, "configurado", lambda: True)
    monkeypatch.setattr(gophish, "resultados_campanha", _nao)
    r = authed_client.get("/gov/cyber/phishing/campanhas/9/resultados")
    assert r.status_code == 404 and r.get_json()["ok"] is False


def test_resultados_gophish_fora_502(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(cid: int) -> list[ResultadoPessoa]:
        raise httpx.ConnectError("sem rede")

    monkeypatch.setattr(gophish, "configurado", lambda: True)
    monkeypatch.setattr(gophish, "resultados_campanha", _boom)
    r = authed_client.get("/gov/cyber/phishing/campanhas/9/resultados")
    assert r.status_code == 502
