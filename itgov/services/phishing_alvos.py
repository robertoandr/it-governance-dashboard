"""Alvos das campanhas de phishing a partir das contas do M365.

Em vez de digitar e-mails, a pessoa escolhe **grupos de e-mail** e
**departamentos** e o dashboard monta a lista. Os grupos são os grupos do M365
com e-mail (Microsoft 365, distribuição e segurança com e-mail), com os membros
lidos de forma transitiva (grupo dentro de grupo também conta). O campo
``officeLocation`` ("Escritório") está preenchido em só ~25% das contas, por
isso a unidade da seleção passou a ser o grupo (ex.: ``SEDE_HAUER``). O
departamento é o ``department``. Só entram contas **ativas, internas e com
licença** (caixa de e-mail de verdade), com e-mail.

O mesmo índice serve para ler o resultado: e-mail → pessoa, unidade
(``officeLocation``/``companyName``, usada só quando a campanha não gravou o
grupo) e departamento.

Tudo aqui é leitura do Graph (``/users`` e ``/groups``), com cache de 6 h.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

import httpx
import structlog
from pydantic import BaseModel

from itgov.services.graph_client import GraphAuthError, _fetch_token, _get_credentials
from itgov.utils.cache_swr import CacheSWR

log = structlog.get_logger(__name__)

SEM_UNIDADE = "(sem unidade)"
SEM_DEPARTAMENTO = "(sem departamento)"
PREFIXO_GRUPO = "grupo:"

_URL_USUARIOS = (
    "https://graph.microsoft.com/v1.0/users"
    "?$select=userPrincipalName,displayName,mail,accountEnabled,userType,assignedLicenses,"
    "department,officeLocation,companyName&$top=999"
)
_URL_GRUPOS = "https://graph.microsoft.com/v1.0/groups?$filter=mailEnabled eq true&$select=id,displayName,mail&$top=999"
_URL_MEMBROS = (
    "https://graph.microsoft.com/v1.0/groups/{id}/transitiveMembers/microsoft.graph.user"
    "?$select=mail,userPrincipalName&$top=999"
)
_LEITURAS_SIMULTANEAS = 8


class PessoaAlvo(BaseModel):
    """Uma pessoa que pode receber a simulação.

    Attributes:
        email: E-mail (``mail`` ou o UPN).
        nome: Nome de exibição.
        unidade: ``officeLocation``, ou ``companyName``, ou ``SEM_UNIDADE``.
        departamento: ``department`` ou ``SEM_DEPARTAMENTO``.
        grupos: Ids dos grupos de e-mail de que a pessoa é membro.
    """

    email: str
    nome: str
    unidade: str = SEM_UNIDADE
    departamento: str = SEM_DEPARTAMENTO
    grupos: list[str] = []


class GrupoEmail(BaseModel):
    """Um grupo de e-mail do M365 que serve de filtro.

    Attributes:
        id: Id do grupo no Entra ID.
        nome: Nome de exibição (pode repetir entre grupos; o e-mail diferencia).
        email: Endereço do grupo.
        total: Pessoas elegíveis no grupo.
    """

    id: str
    nome: str
    email: str = ""
    total: int = 0


class Indice(BaseModel):
    """Pessoas elegíveis e grupos de e-mail com ao menos uma delas."""

    pessoas: list[PessoaAlvo]
    grupos: list[GrupoEmail]


class Contagem(BaseModel):
    """Um valor de filtro e quantas pessoas ele tem."""

    nome: str
    total: int


class OpcoesAlvos(BaseModel):
    """O que o passo "Alvos" do assistente oferece.

    Attributes:
        total: Pessoas elegíveis.
        grupos: Grupos de e-mail com pessoas elegíveis, do maior para o menor.
        departamentos: Departamentos com a contagem.
        sem_grupo: Quantas pessoas não estão em nenhum grupo de e-mail.
    """

    total: int
    grupos: list[GrupoEmail]
    departamentos: list[Contagem]
    sem_grupo: int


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


def montar_indice(usuarios: list[dict[str, object]], grupos: list[dict[str, Any]]) -> Indice:
    """Pessoas elegíveis com os grupos de cada uma, e os grupos com a contagem.

    Args:
        usuarios: Itens de ``/users`` (campos de ``_URL_USUARIOS``).
        grupos: Grupos de ``/groups`` (``id``, ``displayName``, ``mail``) com
            ``membros``: e-mails (``mail`` ou UPN) dos membros transitivos.

    Returns:
        O índice; só entram grupos com ao menos uma pessoa elegível, do maior
        para o menor e, no empate, por nome.
    """
    pessoas = indexar(usuarios)
    por_email = {p.email: p for p in pessoas}
    saida: list[GrupoEmail] = []
    for g in grupos:
        gid = str(g.get("id") or "")
        membros = {_texto(m).lower() for m in g.get("membros") or []}
        dentro = [por_email[m] for m in membros if m in por_email]
        if not gid or not dentro:
            continue
        for p in dentro:
            p.grupos.append(gid)
        saida.append(
            GrupoEmail(
                id=gid,
                nome=_texto(g.get("displayName")) or _texto(g.get("mail")) or gid,
                email=_texto(g.get("mail")).lower(),
                total=len(dentro),
            )
        )
    saida.sort(key=lambda g: (-g.total, g.nome.casefold(), g.email))
    return Indice(pessoas=pessoas, grupos=saida)


def opcoes(pessoas: list[PessoaAlvo], grupos: list[GrupoEmail]) -> OpcoesAlvos:
    """Grupos de e-mail e departamentos com quantas pessoas cada um tem.

    Args:
        pessoas: Pessoas do índice (:func:`montar_indice`).
        grupos: Grupos do índice.
    """
    departamentos = Counter(p.departamento for p in pessoas)
    return OpcoesAlvos(
        total=len(pessoas),
        grupos=grupos,
        departamentos=[Contagem(nome=n, total=t) for n, t in departamentos.most_common()],
        sem_grupo=sum(1 for p in pessoas if not p.grupos),
    )


def selecionar(pessoas: list[PessoaAlvo], grupos: list[str], departamentos: list[str]) -> list[PessoaAlvo]:
    """Quem está nos grupos de e-mail **e** nos departamentos escolhidos.

    Dentro de cada filtro vale qualquer um dos valores; filtro vazio não
    restringe. Sem nenhum filtro, não devolve ninguém (para não mandar para a
    empresa inteira sem querer).

    Args:
        pessoas: Pessoas do índice.
        grupos: Ids dos grupos escolhidos.
        departamentos: Departamentos escolhidos.
    """
    if not grupos and not departamentos:
        return []
    g = set(grupos)
    d = {_chave(x) for x in departamentos}
    return [p for p in pessoas if (not g or g.intersection(p.grupos)) and (not d or _chave(p.departamento) in d)]


def rotulo_grupos(pessoa: PessoaAlvo, escolhidos: list[str], grupos: list[GrupoEmail]) -> str:
    """Nomes dos grupos escolhidos de que a pessoa faz parte, para o ``position`` do GoPhish.

    Vai com o prefixo :data:`PREFIXO_GRUPO` para o resultado distinguir de
    campanhas antigas, que gravavam o departamento nesse campo.

    Args:
        pessoa: A pessoa.
        escolhidos: Ids dos grupos escolhidos na campanha.
        grupos: Grupos do índice (id → nome).

    Returns:
        ``"grupo:SEDE_HAUER, TI"``, ou ``""`` se ela não veio por grupo.
    """
    nomes = {g.id: g.nome for g in grupos}
    meus = [nomes[gid] for gid in escolhidos if gid in pessoa.grupos and gid in nomes]
    return PREFIXO_GRUPO + ", ".join(dict.fromkeys(meus)) if meus else ""


def por_email(pessoas: list[PessoaAlvo]) -> dict[str, PessoaAlvo]:
    """Índice e-mail (minúsculo) → pessoa, para ler os resultados."""
    return {p.email: p for p in pessoas}


async def _paginas(client: httpx.AsyncClient, token: str, url: str) -> list[dict[str, Any]]:
    """Todos os itens de uma listagem do Graph, seguindo ``@odata.nextLink`` (espera no 429)."""
    itens: list[dict[str, Any]] = []
    proxima: str | None = url
    while proxima:
        for _ in range(5):
            resp = await client.get(proxima, headers={"Authorization": f"Bearer {token}"})
            if resp.status_code != 429:
                break
            await asyncio.sleep(min(30, int(resp.headers.get("Retry-After", "2") or 2)))
        resp.raise_for_status()
        pagina = resp.json()
        itens += pagina.get("value", [])
        proxima = pagina.get("@odata.nextLink")
    return itens


async def _buscar() -> Indice:
    async with httpx.AsyncClient(timeout=60) as client:
        token = await _fetch_token(client)
        usuarios = await _paginas(client, token, _URL_USUARIOS)
        grupos = await _paginas(client, token, _URL_GRUPOS)
        limite = asyncio.Semaphore(_LEITURAS_SIMULTANEAS)

        async def membros(gid: str) -> list[str]:
            async with limite:
                itens = await _paginas(client, token, _URL_MEMBROS.format(id=gid))
            return [str(m.get("mail") or m.get("userPrincipalName") or "") for m in itens]

        listas = await asyncio.gather(*(membros(str(g.get("id"))) for g in grupos))
    for g, lista in zip(grupos, listas, strict=True):
        g["membros"] = lista
    indice = montar_indice(usuarios, grupos)
    log.info(
        "phishing_alvos.lidos",
        contas=len(usuarios),
        elegiveis=len(indice.pessoas),
        grupos=len(grupos),
        grupos_com_pessoas=len(indice.grupos),
    )
    return indice


def _carregar() -> Indice | None:
    try:
        return asyncio.run(_buscar())
    except (httpx.HTTPError, GraphAuthError, RuntimeError, ValueError, KeyError) as exc:
        log.warning("phishing_alvos.falhou", erro=type(exc).__name__, detalhe=str(exc)[:200])
        return None


_cache: CacheSWR[Indice | None] = CacheSWR(
    "m365.phishing_alvos.v2", ttl=6 * 3600, valido=lambda v: v is not None, ttl_falha=600
)


def configurado() -> bool:
    """Há credencial do Graph no ambiente?"""
    return all(_get_credentials())


def obter_indice() -> Indice | None:
    """Pessoas elegíveis e grupos de e-mail (cache de 6 h).

    Returns:
        O índice; None sem Graph, durante a primeira leitura (roda em segundo
        plano) ou se a leitura falhou.
    """
    if not configurado():
        return None
    if not _cache.carregado:
        _cache.aquecer(_carregar)
        return None
    return _cache.get(_carregar)


def obter() -> list[PessoaAlvo] | None:
    """Pessoas elegíveis (ver :func:`obter_indice`)."""
    indice = obter_indice()
    return indice.pessoas if indice is not None else None


def carregando() -> bool:
    """A primeira leitura do M365 ainda não terminou?"""
    return configurado() and not _cache.carregado
