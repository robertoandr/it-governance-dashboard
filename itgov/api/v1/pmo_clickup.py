"""PMO dashboard — integração ClickUp + score manual de governança."""

from __future__ import annotations

import os
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import requests
import structlog

from app.services import clickup_tarefas

log = structlog.get_logger(__name__)

CLICKUP_LIST_ID = os.getenv("CLICKUP_LIST_ID", "1400450000019986")
CLICKUP_WORKSPACE_ID = os.getenv("CLICKUP_WORKSPACE_ID", "9013344143")


def _token() -> str:
    return os.getenv("CLICKUP_TOKEN", "")


_CACHE: dict[str, Any] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 300  # 5 minutos

# IDs de campos customizados da lista "TI | INFRA"
_FIELD_CONCLUIDO = "7e92d245-0237-48d3-9c64-685b56b415fa"
# Situação (pelo tipo do status, que não muda quando renomeiam o status no ClickUp)
_SITUACAO_STATUS = {"a_fazer": "todo", "andamento": "in_progress", "concluida": "done"}
_PRIORITY_MAP = {
    "1": "urgent",
    "2": "high",
    "3": "normal",
    "4": "low",
    None: "normal",
}


def _headers() -> dict[str, str]:
    return {"Authorization": _token(), "Content-Type": "application/json"}


def _fetch_tasks() -> list[dict]:
    """Busca todas as tarefas da lista ClickUp."""
    if not _token():
        return []

    tasks: list[dict] = []
    page = 0
    while True:
        try:
            resp = requests.get(
                f"https://api.clickup.com/api/v2/list/{CLICKUP_LIST_ID}/task",
                headers=_headers(),
                params={
                    "page": page,
                    "include_closed": True,
                    "subtasks": False,
                },
                timeout=15,
            )
            if resp.status_code == 401:
                log.error("pmo.clickup_auth_failed")
                break
            if resp.status_code != 200:
                log.warning("pmo.clickup_error", status=resp.status_code)
                break
            data = resp.json()
            batch = data.get("tasks", [])
            tasks.extend(batch)
            if not batch or data.get("last_page"):
                break
            page += 1
        except Exception as exc:
            log.warning("pmo.clickup_request_failed", erro=str(exc))
            break

    return tasks


def _parse_custom_field(task: dict, field_id: str) -> Any:
    for cf in task.get("custom_fields", []):
        if cf.get("id") == field_id:
            return cf.get("value")
    return None


def _opcao_dropdown(task: dict, nome: str) -> str | None:
    """Nome da opção escolhida em um campo dropdown (a API devolve só o índice)."""
    for cf in task.get("custom_fields", []):
        valor = cf.get("value")
        if cf.get("name", "").strip().lower() != nome or valor is None or isinstance(valor, list):
            continue
        for opcao in (cf.get("type_config") or {}).get("options", []):
            if valor in (opcao.get("orderindex"), opcao.get("id")):
                return str(opcao.get("name") or valor)
        return str(valor)
    return None


def _parse_task(task: dict) -> dict:
    """Converte uma tarefa ClickUp para o formato do dashboard."""
    convertida = clickup_tarefas.converter(task, datetime.now(clickup_tarefas.TZ).date())
    status_raw = convertida.status
    cancelada = status_raw.lower().startswith("cancel")
    status = "cancelled" if cancelada else _SITUACAO_STATUS[convertida.situacao]

    priority_raw = str((task.get("priority") or {}).get("orderindex", "3"))
    priority = _PRIORITY_MAP.get(priority_raw, "normal")

    assignees = [a.get("username", a.get("email", "?")) for a in task.get("assignees", [])]

    concluido_val = _parse_custom_field(task, _FIELD_CONCLUIDO)
    pct_complete = 0
    if isinstance(concluido_val, dict):
        pct_complete = int(concluido_val.get("percent_complete", 0) or 0)
    elif status == "done":
        pct_complete = 100

    area = _opcao_dropdown(task, "área")

    # Dois campos se chamam "Projeto": o antigo (labels) e o atual (dropdown).
    projeto_labels: list[str] = []
    for cf in task.get("custom_fields", []):
        if cf.get("name", "").strip().lower() == "projeto" and isinstance(cf.get("value"), list):
            options = cf.get("type_config", {}).get("options", [])
            id_to_label = {o["id"]: o["label"] for o in options}
            projeto_labels.extend(id_to_label.get(sid, sid) for sid in cf["value"])
    projeto = _opcao_dropdown(task, "projeto")
    if projeto:
        projeto_labels.append(projeto)

    return {
        "id": task.get("id"),
        "name": task.get("name", ""),
        "status": status,
        "status_raw": status_raw,
        "priority": priority,
        "assignees": assignees,
        "due_date": convertida.vencimento.strftime("%d/%m/%Y") if convertida.vencimento else None,
        "due_iso": convertida.vencimento.isoformat() if convertida.vencimento else None,
        "date_closed": convertida.concluida_em.strftime("%d/%m/%Y") if convertida.concluida_em else None,
        "closed_iso": convertida.concluida_em.isoformat() if convertida.concluida_em else None,
        "overdue": convertida.atrasada,
        "pct_complete": pct_complete,
        "area": area,
        "projeto": projeto_labels,
        "url": task.get("url", ""),
    }


def get_cached_pmo() -> dict:
    """Retorna dados PMO com cache TTL 5 min."""
    with _CACHE_LOCK:
        if _CACHE.get("ts") and time.monotonic() - _CACHE["ts"] < _CACHE_TTL:
            return _CACHE["data"]

    log.info("pmo.cache.miss")
    raw_tasks = _fetch_tasks()

    if not raw_tasks and not _token():
        result = _empty_result(reason="token_missing")
    elif not raw_tasks:
        result = _empty_result(reason="no_tasks")
    else:
        tasks = [_parse_task(t) for t in raw_tasks]
        result = _build_summary(tasks)
        result.update(_por_usuario(raw_tasks))

    with _CACHE_LOCK:
        _CACHE["data"] = result
        _CACHE["ts"] = time.monotonic()

    return result


def _por_usuario(raw_tasks: list[dict]) -> dict[str, Any]:
    """Totais por responsável com as regras da aba ClickUp de /gov/tarefas.

    Abertas/concluídas vêm do tipo do status no ClickUp (e "cancelado" conta
    como encerrada), o mesmo critério do trigger do Zabbix para atraso.
    """
    hoje = datetime.now(clickup_tarefas.TZ).date()
    tarefas = [clickup_tarefas.converter(t, hoje) for t in raw_tasks]
    grupos = clickup_tarefas.agrupar_por_responsavel(tarefas, concluidas_max=0)
    sem = [t for t in tarefas if not t.responsaveis and t.situacao != "concluida"]
    return {
        "por_usuario": [
            {
                "nome": g.nome,
                "abertas": len(g.abertas),
                "concluidas": g.total_concluidas,
                "atrasadas": g.atrasadas,
            }
            for g in grupos
        ],
        "sem_responsavel_abertas": len(sem),
        "sem_responsavel_atrasadas": sum(1 for t in sem if t.atrasada),
    }


def _build_summary(tasks: list[dict]) -> dict:
    # Cancelado não é entrega nem pendência: fica fora do total e da taxa.
    cancelled = sum(1 for t in tasks if t["status"] == "cancelled")
    tasks = [t for t in tasks if t["status"] != "cancelled"]
    total = len(tasks)
    done = sum(1 for t in tasks if t["status"] == "done")
    in_progress = sum(1 for t in tasks if t["status"] == "in_progress")
    todo = sum(1 for t in tasks if t["status"] == "todo")
    overdue = sum(1 for t in tasks if t["overdue"])
    pct_medio = int(sum(t["pct_complete"] for t in tasks) / total) if total else 0

    por_area = Counter(t["area"] for t in tasks if t["area"]).most_common()
    sem_area = sum(1 for t in tasks if not t["area"])

    # Projetos ativos (in_progress) ordenados por vencimento
    ativos = sorted(
        [t for t in tasks if t["status"] == "in_progress"],
        key=lambda x: (not x["overdue"], x["due_iso"] or "9999"),
    )

    # Últimos concluídos
    concluidos = sorted(
        [t for t in tasks if t["status"] == "done" and t["date_closed"]],
        key=lambda x: x["closed_iso"],
        reverse=True,
    )[:5]

    return {
        "has_data": True,
        "token_ok": bool(_token()),
        "total": total,
        "done": done,
        "in_progress": in_progress,
        "todo": todo,
        "overdue": overdue,
        "pct_medio": pct_medio,
        "taxa_conclusao": round(done / total * 100, 1) if total else 0,
        "cancelled": cancelled,
        "por_area": [{"nome": nome, "total": qtd} for nome, qtd in por_area],
        "sem_area_count": sem_area,
        "ativos": ativos,
        "concluidos": concluidos,
        "todas_tarefas": tasks,
        "updated_at": datetime.now(UTC).strftime("%d/%m %H:%M"),
    }


def _empty_result(reason: str = "") -> dict:
    return {
        "has_data": False,
        "token_ok": bool(_token()),
        "reason": reason,
        "total": 0,
        "done": 0,
        "in_progress": 0,
        "todo": 0,
        "overdue": 0,
        "pct_medio": 0,
        "taxa_conclusao": 0,
        "cancelled": 0,
        "por_area": [],
        "sem_area_count": 0,
        "ativos": [],
        "concluidos": [],
        "todas_tarefas": [],
        "por_usuario": [],
        "sem_responsavel_abertas": 0,
        "sem_responsavel_atrasadas": 0,
        "updated_at": datetime.now(UTC).strftime("%d/%m %H:%M"),
    }


def invalidar_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.pop("ts", None)
