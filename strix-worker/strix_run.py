"""Lógica pura do worker de pentest (sem Docker, sem banco) — fácil de testar.

Reúne o que não depende de efeito colateral: ler a allowlist, revalidar o alvo,
classificar o código de saída do Strix, resumir os achados de um diretório de
run e escolher quais sandboxes sobraram. O loop com Docker/banco fica em
:mod:`worker`.
"""

from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

# Códigos de saída do Strix headless: 0 limpo, 2 achou vulnerabilidades, 1 erro.
_EXIT_OK = {0, 2}

# Normalização de severidade (inglês/português → chave única usada na tela).
_SEVERIDADE = {
    "critical": "critica",
    "critica": "critica",
    "crítica": "critica",
    "high": "alta",
    "alta": "alta",
    "medium": "media",
    "media": "media",
    "média": "media",
    "low": "baixa",
    "baixa": "baixa",
    "informational": "info",
    "info": "info",
}
_ORDEM = ("critica", "alta", "media", "baixa", "info")


def allowlist(env: dict[str, str] | None = None) -> dict[str, dict[str, str]]:
    """Allowlist de alvos a partir de ``PENTEST_ALVOS`` (JSON). Igual à do app.

    Args:
        env: Ambiente a usar (padrão: ``os.environ``).

    Returns:
        Mapa ``chave → {"label", "url"}``, só com entradas bem-formadas.
    """
    bruto = (env or os.environ).get("PENTEST_ALVOS", "{}")
    try:
        dados = json.loads(bruto or "{}")
    except ValueError:
        return {}
    if not isinstance(dados, dict):
        return {}
    saida: dict[str, dict[str, str]] = {}
    for chave, info in dados.items():
        if isinstance(info, dict) and str(info.get("url", "")).strip():
            url = str(info["url"]).strip()
            saida[str(chave)] = {"label": str(info.get("label", chave)).strip() or str(chave), "url": url}
    return saida


def url_do_alvo(chave: str, url_esperada: str, env: dict[str, str] | None = None) -> str | None:
    """Revalida o alvo pela allowlist antes de rodar (defesa em profundidade).

    Só devolve a URL se a chave existe na allowlist **e** bate com a URL gravada no
    run (o run não pode ter uma URL que a allowlist não reconhece hoje).

    Returns:
        A URL a varrer, ou ``None`` se o alvo não é mais válido.
    """
    alvo = allowlist(env).get(chave)
    if alvo is None:
        return None
    if url_esperada and url_esperada != alvo["url"]:
        return None
    return alvo["url"]


# Alvos do "pentest da unidade" (chave ``unidade:<id>:<ip>``): o app resolve a
# lista pelos ativos cadastrados da unidade, e o worker, que não acessa o Zabbix,
# confere por regra fixa. Mesma regra de ``app.services.pentest_unidade``.
PREFIXO_UNIDADE = "unidade:"
_FAIXAS_PADRAO = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def faixas_permitidas(env: dict[str, str] | None = None) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Faixas onde o pentest da unidade pode varrer (``PENTEST_FAIXAS``, CIDRs separados por vírgula).

    Args:
        env: Ambiente a usar (padrão: ``os.environ``).

    Returns:
        As redes válidas; sem a variável, as faixas privadas (RFC 1918).
    """
    bruto = (env or os.environ).get("PENTEST_FAIXAS", "") or _FAIXAS_PADRAO
    redes = []
    for parte in bruto.split(","):
        try:
            redes.append(ipaddress.ip_network(parte.strip(), strict=False))
        except ValueError:
            continue
    return redes


def url_de_unidade(chave: str, url: str, env: dict[str, str] | None = None) -> str | None:
    """Revalida um alvo do pentest da unidade antes de rodar.

    Só aceita ``http``/``https`` para um IP literal **privado** que é o mesmo da
    chave e está numa faixa de ``PENTEST_FAIXAS``. Nome de host, IP público,
    loopback ou URL com usuário/senha não passam.

    Args:
        chave: ``unidade:<id>:<ip>``.
        url: URL gravada no run.
        env: Ambiente a usar (padrão: ``os.environ``).

    Returns:
        A URL a varrer, ou ``None`` se o alvo não passa na regra.
    """
    partes = chave.split(":")
    if len(partes) != 3 or not chave.startswith(PREFIXO_UNIDADE) or not partes[1].isdigit():
        return None
    try:
        alvo = urlsplit(url)
        ip = ipaddress.ip_address(alvo.hostname or "")
        porta = alvo.port
    except ValueError:
        return None
    if alvo.scheme not in ("http", "https") or alvo.username or alvo.password or str(ip) != partes[2]:
        return None
    if porta is not None and not 0 < porta < 65536:
        return None
    if not ip.is_private or ip.is_loopback or ip.is_link_local:
        return None
    if not any(ip.version == rede.version and ip in rede for rede in faixas_permitidas(env)):
        return None
    return url


# Imagem dos containers-sandbox que o Strix sobe (qualquer tag).
SANDBOX_IMAGEM = "ghcr.io/usestrix/strix-sandbox"


def sandboxes_sobrando(linhas_docker_ps: str, imagem: str = SANDBOX_IMAGEM) -> list[str]:
    """IDs dos containers-sandbox do Strix numa saída de ``docker ps -a``.

    Args:
        linhas_docker_ps: saída de ``docker ps -a --format '{{.ID}} {{.Image}}'``.
        imagem: repositório da imagem do sandbox; casa com qualquer tag.

    Returns:
        IDs dos containers cuja imagem é ``imagem`` ou ``imagem:<tag>``.
    """
    ids: list[str] = []
    for linha in linhas_docker_ps.splitlines():
        partes = linha.split()
        if len(partes) < 2:
            continue
        cid, img = partes[0], partes[1]
        if img == imagem or img.startswith(imagem + ":") or img.startswith(imagem + "@"):
            ids.append(cid)
    return ids


def limpar_sandboxes(docker: Callable[[list[str]], str], imagem: str = SANDBOX_IMAGEM) -> list[str]:
    """Remove os containers-sandbox do Strix que ficaram para trás.

    Com o timeout do worker, o processo ``strix`` é morto, mas o sandbox que ele
    subiu pelo Docker continua ligado (10 sobraram em 04–05/12/2026). O worker
    roda um pentest por vez, então, fora de um run, todo sandbox é sobra.

    Args:
        docker: executa ``docker <args>`` e devolve o stdout.
        imagem: repositório da imagem do sandbox.

    Returns:
        IDs removidos.
    """
    ids = sandboxes_sobrando(docker(["ps", "-a", "--format", "{{.ID}} {{.Image}}"]), imagem)
    if ids:
        docker(["rm", "-f", *ids])
    return ids


def status_do_exit(code: int | None) -> str:
    """``concluido`` para saída limpa/com achados (0/2); ``falhou`` para o resto."""
    return "concluido" if code in _EXIT_OK else "falhou"


def _normalizar(sev: object) -> str | None:
    return _SEVERIDADE.get(str(sev).strip().lower()) if sev is not None else None


def resumir_achados(run_dir: str | Path) -> tuple[dict[str, int], str]:
    """Conta os achados por severidade num diretório de run do Strix.

    Varre os ``*.json`` do diretório procurando listas de achados com um campo de
    severidade (``severity``/``severidade``), tolerante a variações de esquema
    entre versões do Strix. Não acha nada → contagem vazia.

    Args:
        run_dir: Diretório do run (ex.: ``strix_runs/<nome>``).

    Returns:
        ``(contagem_por_severidade, caminho_relatorio)``. ``caminho_relatorio`` é o
        primeiro relatório legível encontrado (``.md`` preferido, senão o ``.json``).
    """
    base = Path(run_dir)
    contagem: dict[str, int] = {}
    relatorio = ""
    if not base.is_dir():
        return contagem, relatorio

    md = sorted(base.rglob("*.md"))
    if md:
        relatorio = str(md[0])

    for arquivo in sorted(base.rglob("*.json")):
        try:
            dados = json.loads(arquivo.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if not relatorio:
            relatorio = str(arquivo)
        for item in _achados_em(dados):
            chave = _normalizar(item.get("severity") or item.get("severidade"))
            if chave:
                contagem[chave] = contagem.get(chave, 0) + 1
    # Reordena para a ordem canônica de severidade.
    ordenada = {k: contagem[k] for k in _ORDEM if k in contagem}
    return ordenada, relatorio


def _achados_em(dados: object) -> list[dict[str, object]]:
    """Extrai a lista de achados de um JSON de formato incerto."""
    if isinstance(dados, list):
        return [x for x in dados if isinstance(x, dict)]
    if isinstance(dados, dict):
        for chave in ("vulnerabilities", "findings", "achados", "results", "issues"):
            valor = dados.get(chave)
            if isinstance(valor, list):
                return [x for x in valor if isinstance(x, dict)]
    return []
