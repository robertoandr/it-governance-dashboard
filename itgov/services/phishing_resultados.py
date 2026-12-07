"""Resultado de uma campanha de phishing por pessoa, unidade e departamento.

Junta o que o GoPhish registrou de cada alvo (enviado, abriu, clicou, caiu,
reportou) com a unidade e o departamento da conta no M365, e gera o CSV.

A "unidade" de cada pessoa é o grupo de e-mail pelo qual ela entrou na
campanha (gravado no ``position`` do GoPhish como ``grupo:NOME``); em campanhas
antigas, sem isso, é a unidade do cadastro no M365.
"""

from __future__ import annotations

import csv
import io

from pydantic import BaseModel

from itgov.services.gophish import ResultadoPessoa
from itgov.services.phishing_alvos import PREFIXO_GRUPO, SEM_DEPARTAMENTO, SEM_UNIDADE, PessoaAlvo


class LinhaPessoa(BaseModel):
    """Resultado de uma pessoa, já com unidade e departamento."""

    email: str
    nome: str
    unidade: str
    departamento: str
    enviado: bool
    abriu: bool
    clicou: bool
    enviou_dados: bool
    reportou: bool
    erro: bool
    status: str


class LinhaGrupo(BaseModel):
    """Totais de uma unidade ou departamento.

    Attributes:
        nome: Unidade ou departamento.
        alvos: Pessoas que receberam a campanha.
        clicaram: Quantas clicaram.
        cairam: Quantas enviaram o formulário.
        reportaram: Quantas reportaram.
        taxa_clique: ``clicaram / alvos``.
        taxa_reporte: ``reportaram / alvos``.
    """

    nome: str
    alvos: int
    clicaram: int
    cairam: int
    reportaram: int
    taxa_clique: float
    taxa_reporte: float


class ResultadoDetalhado(BaseModel):
    """Resultado da campanha para a tela e o CSV."""

    pessoas: list[LinhaPessoa]
    por_unidade: list[LinhaGrupo]
    por_departamento: list[LinhaGrupo]


def _agrupar(pessoas: list[LinhaPessoa], campo: str) -> list[LinhaGrupo]:
    grupos: dict[str, list[LinhaPessoa]] = {}
    for p in pessoas:
        grupos.setdefault(getattr(p, campo), []).append(p)
    linhas = []
    for nome, lista in grupos.items():
        alvos = len(lista)
        clicaram = sum(p.clicou for p in lista)
        reportaram = sum(p.reportou for p in lista)
        linhas.append(
            LinhaGrupo(
                nome=nome,
                alvos=alvos,
                clicaram=clicaram,
                cairam=sum(p.enviou_dados for p in lista),
                reportaram=reportaram,
                taxa_clique=clicaram / alvos if alvos else 0.0,
                taxa_reporte=reportaram / alvos if alvos else 0.0,
            )
        )
    return sorted(linhas, key=lambda g: (-g.taxa_clique, -g.alvos, g.nome.casefold()))


def _unidade(r: ResultadoPessoa, pessoa: PessoaAlvo | None) -> str:
    """Grupo de e-mail gravado na campanha; senão a unidade do M365."""
    if r.posicao.startswith(PREFIXO_GRUPO):
        grupos = r.posicao.removeprefix(PREFIXO_GRUPO).strip()
        if grupos:
            return grupos
    return pessoa.unidade if pessoa else SEM_UNIDADE


def detalhar(resultados: list[ResultadoPessoa], pessoas_m365: dict[str, PessoaAlvo] | None) -> ResultadoDetalhado:
    """Cruza o resultado do GoPhish com o M365.

    Quem caiu vem primeiro, depois quem clicou, quem abriu e o resto; em cada
    faixa, por nome.

    Args:
        resultados: Saída de :func:`itgov.services.gophish.resultados_campanha`.
        pessoas_m365: E-mail (minúsculo) → pessoa do M365; None se o M365 não
            estiver disponível (unidade e departamento ficam vazios).
    """
    m365 = pessoas_m365 or {}
    linhas: list[LinhaPessoa] = []
    for r in resultados:
        pessoa = m365.get(r.email.lower())
        linhas.append(
            LinhaPessoa(
                email=r.email,
                nome=(pessoa.nome if pessoa else "") or r.nome or r.email,
                unidade=_unidade(r, pessoa),
                departamento=pessoa.departamento if pessoa else SEM_DEPARTAMENTO,
                enviado=r.enviado,
                abriu=r.abriu,
                clicou=r.clicou,
                enviou_dados=r.enviou_dados,
                reportou=r.reportou,
                erro=r.erro,
                status=r.status,
            )
        )
    linhas.sort(key=lambda p: (not p.enviou_dados, not p.clicou, not p.abriu, p.nome.casefold()))
    return ResultadoDetalhado(
        pessoas=linhas,
        por_unidade=_agrupar(linhas, "unidade"),
        por_departamento=_agrupar(linhas, "departamento"),
    )


_COLUNAS = (
    ("nome", "Nome"),
    ("email", "E-mail"),
    ("unidade", "Grupo / unidade"),
    ("departamento", "Departamento"),
    ("enviado", "Enviado"),
    ("abriu", "Abriu"),
    ("clicou", "Clicou"),
    ("enviou_dados", "Caiu (enviou dados)"),
    ("reportou", "Reportou"),
    ("erro", "Erro no envio"),
)


def _celula(valor: object) -> str:
    if isinstance(valor, bool):
        return "sim" if valor else "não"
    texto = str(valor)
    # Evita que o Excel interprete o texto como fórmula (CSV injection)
    return "'" + texto if texto[:1] in ("=", "+", "-", "@") else texto


def para_csv(detalhe: ResultadoDetalhado) -> str:
    """CSV (separado por ``;``, para abrir direto no Excel em português).

    Args:
        detalhe: Saída de :func:`detalhar`.

    Returns:
        O texto do CSV, com cabeçalho.
    """
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow([titulo for _, titulo in _COLUNAS])
    for p in detalhe.pessoas:
        escritor.writerow([_celula(getattr(p, campo)) for campo, _ in _COLUNAS])
    return saida.getvalue()
