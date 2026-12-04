"""Alvos de phishing a partir do M365 e o resultado por pessoa/unidade."""

from __future__ import annotations

from itgov.services import phishing_alvos as pa
from itgov.services import phishing_resultados as pr
from itgov.services.gophish import ResultadoPessoa


def _u(upn: str, dep: str = "", office: str = "", company: str = "", ativo: bool = True, lic: bool = True) -> dict:
    return {
        "userPrincipalName": upn,
        "mail": upn,
        "displayName": upn.split("@")[0].replace(".", " ").title(),
        "accountEnabled": ativo,
        "userType": "Member",
        "assignedLicenses": [{"skuId": "x"}] if lic else [],
        "department": dep,
        "officeLocation": office,
        "companyName": company,
    }


def test_indexar_so_contas_ativas_internas_e_licenciadas() -> None:
    usuarios = [
        _u("ana@x.com", office="Sede Centro"),
        _u("inativo@x.com", office="Sede Centro", ativo=False),
        _u("semlic@x.com", office="Sede Centro", lic=False),
        {"userPrincipalName": "guest#EXT#@x.com", "userType": "Guest", "accountEnabled": True, "assignedLicenses": [1]},
    ]
    pessoas = pa.indexar(usuarios)
    assert [p.email for p in pessoas] == ["ana@x.com"]


def test_indexar_usa_office_senao_company_e_unifica_grafia() -> None:
    usuarios = [
        _u("a@x.com", office="SEDE HAUER"),
        _u("b@x.com", office="Sede Hauer"),
        _u("c@x.com", company="Shopping"),
        _u("d@x.com"),
    ]
    pessoas = {p.email: p for p in pa.indexar(usuarios)}
    # "SEDE HAUER" aparece 2x, vence como grafia canônica
    assert pessoas["a@x.com"].unidade == "SEDE HAUER" and pessoas["b@x.com"].unidade == "SEDE HAUER"
    assert pessoas["c@x.com"].unidade == "Shopping"
    assert pessoas["d@x.com"].unidade == pa.SEM_UNIDADE


def test_opcoes_conta_por_unidade_e_departamento() -> None:
    pessoas = pa.indexar(
        [_u("a@x.com", dep="RH", office="Sede"), _u("b@x.com", dep="RH", office="Sede"), _u("c@x.com", dep="TI")]
    )
    op = pa.opcoes(pessoas)
    assert op.total == 3
    assert {c.nome: c.total for c in op.unidades}["Sede"] == 2
    assert {c.nome: c.total for c in op.departamentos}["RH"] == 2
    assert op.sem_unidade == 1


def test_selecionar_cruza_unidade_e_departamento() -> None:
    pessoas = pa.indexar(
        [
            _u("a@x.com", dep="RH", office="Sede"),
            _u("b@x.com", dep="TI", office="Sede"),
            _u("c@x.com", dep="RH", office="Hauer"),
        ]
    )
    assert {p.email for p in pa.selecionar(pessoas, ["Sede"], [])} == {"a@x.com", "b@x.com"}
    assert {p.email for p in pa.selecionar(pessoas, ["Sede"], ["RH"])} == {"a@x.com"}
    # sem filtro nenhum: ninguém (não manda para a empresa toda sem querer)
    assert pa.selecionar(pessoas, [], []) == []


def test_detalhar_cruza_com_m365_e_ordena_caiu_primeiro() -> None:
    pessoas = pa.indexar([_u("a@x.com", dep="RH", office="Sede"), _u("b@x.com", dep="TI", office="Sede")])
    mapa = pa.por_email(pessoas)
    resultados = [
        ResultadoPessoa(email="b@x.com", enviado=True, abriu=True),
        ResultadoPessoa(email="a@x.com", enviado=True, abriu=True, clicou=True, enviou_dados=True),
        ResultadoPessoa(email="z@x.com", enviado=True),  # fora do M365
    ]
    det = pr.detalhar(resultados, mapa)
    assert det.pessoas[0].email == "a@x.com"  # caiu, vem primeiro
    assert det.pessoas[0].unidade == "Sede" and det.pessoas[0].departamento == "RH"
    assert det.pessoas[-1].unidade == pa.SEM_UNIDADE  # sem M365
    sede = next(g for g in det.por_unidade if g.nome == "Sede")
    assert sede.alvos == 2 and sede.cairam == 1 and sede.taxa_clique == 0.5


def test_csv_tem_cabecalho_e_blinda_formula() -> None:
    resultados = [ResultadoPessoa(email="=cmd@x.com", nome="=Fulano", enviado=True, clicou=True)]
    det = pr.detalhar(resultados, None)
    csv = pr.para_csv(det)
    assert "Nome;E-mail;Unidade" in csv
    assert "'=Fulano" in csv and "'=cmd@x.com" in csv  # prefixo que evita injeção de fórmula
    assert "sim" in csv  # clicou
