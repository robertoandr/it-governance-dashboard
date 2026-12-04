"""Alvos das campanhas de phishing a partir das contas do M365.

Em vez de digitar e-mails, a pessoa escolhe **unidades** e **departamentos** e o
dashboard monta a lista. A unidade é o ``officeLocation`` da conta ("Escritório"
no M365) e, sem ele, o ``companyName`` ("Empresa"); o departamento é o
``department``. Só entram contas **ativas, internas e com licença** (caixa de
e-mail de verdade), com e-mail.

O mesmo índice serve para ler o resultado: e-mail → pessoa, unidade e
departamento.

Tudo aqui é leitura do Graph (``/users``), com cache de 6 h.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import httpx
import structlog
from pydantic import BaseModel

from itgov.services.graph_client import GraphAuthError, _fetch_token, _get_credentials
from itgov.utils.cache_swr import CacheSWR

log = structlog.get_logger(__name__)

SEM_UNIDADE = "(sem unidade)"
SEM_DEPARTAMENTO = "(sem departamento)"

_URL_USUARIOS = (
    "https://graph.microsoft.com/v1.0/users"
    "?$select=userPrincipalName,displayName,mail,accountEnabled,userType,assignedLicenses,"
    "department,officeLocation,companyName&$top=999"
)


class PessoaAlvo(BaseModel):
    """Uma pessoa que pode receber a simulação.

    Attributes:
        email: E-mail (``mail`` ou o UPN).
        nome: Nome de exibição.
        unidade: ``officeLocation``, ou ``companyName``, ou ``SEM_UNIDADE``.
        departamento: ``department`` ou ``SEM_DEPARTAMENTO``.
    """

    email: str
    nome: str
    unidade: str = SEM_UNIDADE
    departamento: str = SEM_DEPARTAMENTO


class Contagem(BaseModel):
    """Um valor de filtro e quantas pessoas ele tem."""

    nome: str
    total: int


class OpcoesAlvos(BaseModel):
    """O que o passo "Alvos" do assistente oferece.

    Attributes:
        total: Pessoas elegíveis.
        unidades: Unidades com a contagem, da maior para a menor.
        departamentos: Departamentos com a contagem.
        sem_unidade: Quantas pessoas não têm unidade no M365.
    """

    total: int
    unidades: list[Contagem]
    departamentos: list[Contagem]
    sem_unidade: int


def _texto(valor: object) -> str:
    return " ".join(str(valor or "").split())


def _chave(valor: str) -> str:
    return valor.casefold()


def indexar(usuarios: list[dict[str, object]]) -> list[PessoaAlvo]:
    """Pessoas elegíveis a partir de ``/users`` do Graph.

    A mesma unidade escrita com maiúsculas diferentes ("SEDE HAUER" e "Sede
    Hauer") vira uma só, com a grafia mais comum.

    Args:
        usuarios: Itens de ``/users`` (campos de ``_URL_USUARIOS``).

    Returns:
        As pessoas, em ordem de nome.
    """
    brutas: list[tuple[str, str, str, str]] = []
    grafias: dict[str, Counter[str]] = {}
    for u in usuarios:
        if not u.get("accountEnabled") or u.get("userType") == "Guest" or not u.get("assignedLicenses"):
            continue
        email = _texto(u.get("mail") or u.get("userPrincipalName")).lower()
        if "@" not in email or "#ext#" in email:
            continue
        unidade = _texto(u.get("officeLocation")) or _texto(u.get("companyName"))
        departamento = _texto(u.get("department"))
        for valor in (unidade, departamento):
            if valor:
                grafias.setdefault(_chave(valor), Counter())[valor] += 1
        brutas.append((email, _texto(u.get("displayName")) or email, unidade, departamento))

    def grafia(valor: str, vazio: str) -> str:
        return grafias[_chave(valor)].most_common(1)[0][0] if valor else vazio

    vistos: set[str] = set()
    pessoas: list[PessoaAlvo] = []
    for email, nome, unidade, departamento in brutas:
        if email in vistos:
            continue
        vistos.add(email)
        pessoas.append(
            PessoaAlvo(
                email=email,
                nome=nome,
                unidade=grafia(unidade, SEM_UNIDADE),
                departamento=grafia(departamento, SEM_DEPARTAMENTO),
            )
        )
    return sorted(pessoas, key=lambda p: p.nome.casefold())


def opcoes(pessoas: list[PessoaAlvo]) -> OpcoesAlvos:
    """Unidades e departamentos com quantas pessoas cada um tem.

    Args:
        pessoas: Saída de :func:`indexar`.
    """
    unidades = Counter(p.unidade for p in pessoas)
    departamentos = Counter(p.departamento for p in pessoas)
    return OpcoesAlvos(
        total=len(pessoas),
        unidades=[Contagem(nome=n, total=t) for n, t in unidades.most_common()],
        departamentos=[Contagem(nome=n, total=t) for n, t in departamentos.most_common()],
        sem_unidade=unidades.get(SEM_UNIDADE, 0),
    )


def selecionar(pessoas: list[PessoaAlvo], unidades: list[str], departamentos: list[str]) -> list[PessoaAlvo]:
    """Quem está nas unidades **e** nos departamentos escolhidos.

    Dentro de cada filtro vale qualquer um dos valores; filtro vazio não
    restringe. Sem nenhum filtro, não devolve ninguém (para não mandar para a
    empresa inteira sem querer).

    Args:
        pessoas: Saída de :func:`indexar`.
        unidades: Unidades escolhidas.
        departamentos: Departamentos escolhidos.
    """
    if not unidades and not departamentos:
        return []
    u = {_chave(x) for x in unidades}
    d = {_chave(x) for x in departamentos}
    return [p for p in pessoas if (not u or _chave(p.unidade) in u) and (not d or _chave(p.departamento) in d)]


def por_email(pessoas: list[PessoaAlvo]) -> dict[str, PessoaAlvo]:
    """Índice e-mail (minúsculo) → pessoa, para ler os resultados."""
    return {p.email: p for p in pessoas}


async def _buscar() -> list[PessoaAlvo]:
    async with httpx.AsyncClient(timeout=60) as client:
        token = await _fetch_token(client)
        usuarios: list[dict[str, object]] = []
        url: str | None = _URL_USUARIOS
        while url:
            resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
            resp.raise_for_status()
            pagina = resp.json()
            usuarios += pagina.get("value", [])
            url = pagina.get("@odata.nextLink")
    pessoas = indexar(usuarios)
    log.info("phishing_alvos.lidos", contas=len(usuarios), elegiveis=len(pessoas))
    return pessoas


def _carregar() -> list[PessoaAlvo] | None:
    try:
        return asyncio.run(_buscar())
    except (httpx.HTTPError, GraphAuthError, RuntimeError, ValueError, KeyError) as exc:
        log.warning("phishing_alvos.falhou", erro=type(exc).__name__, detalhe=str(exc)[:200])
        return None


_cache: CacheSWR[list[PessoaAlvo] | None] = CacheSWR(
    "m365.phishing_alvos", ttl=6 * 3600, valido=lambda v: v is not None, ttl_falha=600
)


def configurado() -> bool:
    """Há credencial do Graph no ambiente?"""
    return all(_get_credentials())


def obter() -> list[PessoaAlvo] | None:
    """Pessoas elegíveis (cache de 6 h).

    Returns:
        A lista; None sem Graph, durante a primeira leitura (roda em segundo
        plano) ou se a leitura falhou.
    """
    if not configurado():
        return None
    if not _cache.carregado:
        _cache.aquecer(_carregar)
        return None
    return _cache.get(_carregar)


def carregando() -> bool:
    """A primeira leitura do M365 ainda não terminou?"""
    return configurado() and not _cache.carregado
