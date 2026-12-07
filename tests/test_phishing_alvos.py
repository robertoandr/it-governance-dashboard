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


def _g(gid: str, nome: str, *membros: str) -> dict:
    return {"id": gid, "displayName": nome, "mail": f"{nome.lower()}@x.com", "membros": list(membros)}


def test_montar_indice_liga_pessoas_aos_grupos_e_ignora_grupo_vazio() -> None:
    usuarios = [_u("a@x.com", dep="RH"), _u("b@x.com", dep="TI"), _u("c@x.com", dep="RH"), _u("x@x.com", ativo=False)]
    grupos = [
        _g("g1", "SEDE_HAUER", "A@x.com", "b@x.com"),  # e-mail do membro em maiúsculas também casa
        _g("g2", "TI", "b@x.com"),
        _g("g3", "Vazio", "x@x.com", "fora@y.com"),  # só conta inativa e de fora: não entra
    ]
    indice = pa.montar_indice(usuarios, grupos)
    assert [g.id for g in indice.grupos] == ["g1", "g2"]  # maior primeiro
    assert indice.grupos[0].total == 2 and indice.grupos[0].email == "sede_hauer@x.com"
    pessoas = pa.por_email(indice.pessoas)
    assert sorted(pessoas["b@x.com"].grupos) == ["g1", "g2"]
    assert pessoas["c@x.com"].grupos == []


def test_opcoes_conta_grupos_departamentos_e_sem_grupo() -> None:
    indice = pa.montar_indice(
        [_u("a@x.com", dep="RH"), _u("b@x.com", dep="RH"), _u("c@x.com", dep="TI")],
        [_g("g1", "SEDE", "a@x.com", "b@x.com")],
    )
    op = pa.opcoes(indice.pessoas, indice.grupos)
    assert op.total == 3
    assert [(g.nome, g.total) for g in op.grupos] == [("SEDE", 2)]
    assert {c.nome: c.total for c in op.departamentos}["RH"] == 2
    assert op.sem_grupo == 1


def test_selecionar_cruza_grupo_e_departamento() -> None:
    indice = pa.montar_indice(
        [_u("a@x.com", dep="RH"), _u("b@x.com", dep="TI"), _u("c@x.com", dep="RH")],
        [_g("g1", "SEDE", "a@x.com", "b@x.com"), _g("g2", "HAUER", "c@x.com")],
    )
    pessoas = indice.pessoas
    assert {p.email for p in pa.selecionar(pessoas, ["g1"], [])} == {"a@x.com", "b@x.com"}
    assert {p.email for p in pa.selecionar(pessoas, ["g1"], ["rh"])} == {"a@x.com"}  # departamento sem caixa
    assert {p.email for p in pa.selecionar(pessoas, ["g1", "g2"], [])} == {"a@x.com", "b@x.com", "c@x.com"}
    assert {p.email for p in pa.selecionar(pessoas, [], ["RH"])} == {"a@x.com", "c@x.com"}
    # sem filtro nenhum: ninguém (não manda para a empresa toda sem querer)
    assert pa.selecionar(pessoas, [], []) == []


def test_rotulo_grupos_so_com_os_escolhidos() -> None:
    indice = pa.montar_indice(
        [_u("a@x.com")], [_g("g1", "SEDE", "a@x.com"), _g("g2", "TI", "a@x.com"), _g("g3", "RH", "a@x.com")]
    )
    pessoa = indice.pessoas[0]
    assert pa.rotulo_grupos(pessoa, ["g2", "g1"], indice.grupos) == "grupo:TI, SEDE"
    assert pa.rotulo_grupos(pessoa, ["gX"], indice.grupos) == ""
    assert pa.rotulo_grupos(pessoa, [], indice.grupos) == ""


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
    assert "Nome;E-mail;Grupo / unidade;Departamento" in csv
    assert "'=Fulano" in csv and "'=cmd@x.com" in csv  # prefixo que evita injeção de fórmula
    assert "sim" in csv  # clicou


def test_detalhar_usa_o_grupo_gravado_na_campanha() -> None:
    pessoas = pa.indexar([_u("a@x.com", dep="RH", office="Sede"), _u("b@x.com", dep="TI", office="Sede")])
    resultados = [
        ResultadoPessoa(email="a@x.com", enviado=True, clicou=True, posicao="grupo:SEDE_HAUER"),
        ResultadoPessoa(email="b@x.com", enviado=True, posicao="TI"),  # campanha antiga: departamento
    ]
    det = pr.detalhar(resultados, pa.por_email(pessoas))
    por = {p.email: p.unidade for p in det.pessoas}
    assert por == {"a@x.com": "SEDE_HAUER", "b@x.com": "Sede"}
    assert {g.nome for g in det.por_unidade} == {"SEDE_HAUER", "Sede"}
