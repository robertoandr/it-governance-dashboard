"""Rotas do assistente de phishing: alvos por unidade (M365) e resultado/CSV por pessoa."""

from __future__ import annotations

import httpx
import pytest

from itgov.services import gophish, phishing_alvos
from itgov.services.gophish import ResultadoPessoa
from itgov.services.phishing_alvos import PessoaAlvo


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


def test_alvos_filtra_por_unidade(authed_client, monkeypatch: pytest.MonkeyPatch) -> None:
    pessoas = [
        PessoaAlvo(email="a@x.com", nome="Ana", unidade="Sede", departamento="RH"),
        PessoaAlvo(email="b@x.com", nome="Beto", unidade="Hauer", departamento="TI"),
    ]
    monkeypatch.setattr(phishing_alvos, "configurado", lambda: True)
    monkeypatch.setattr(phishing_alvos, "obter", lambda: pessoas)
    r = authed_client.get("/gov/cyber/phishing/alvos?unidade=Sede")
    corpo = r.get_json()
    assert corpo["configurado"] and corpo["opcoes"]["total"] == 2
    assert [p["email"] for p in corpo["pessoas"]] == ["a@x.com"]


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
