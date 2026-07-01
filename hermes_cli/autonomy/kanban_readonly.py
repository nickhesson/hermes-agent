"""Read-only Kanban DB snapshots for the autonomy sidecar."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


DEFAULT_COLUMNS = {
    "id": None,
    "title": "",
    "body": None,
    "assignee": None,
    "status": "unknown",
    "priority": 0,
    "created_by": None,
    "created_at": None,
    "started_at": None,
    "completed_at": None,
    "finished_at": None,
    "workspace_kind": None,
    "workspace_path": None,
    "branch_name": None,
    "project_id": None,
    "tenant": None,
    "result": None,
    "consecutive_failures": 0,
    "spawn_failures": 0,
    "last_failure_error": None,
    "last_spawn_error": None,
    "block_kind": None,
    "block_recurrences": 0,
}


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    resolved = Path(path).expanduser().resolve()
    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _normalize_task(row: sqlite3.Row, selected: list[str]) -> dict[str, Any]:
    data = dict(DEFAULT_COLUMNS)
    data.update({column: row[column] for column in selected})
    if data["completed_at"] is None and data.get("finished_at") is not None:
        data["completed_at"] = data["finished_at"]
    if not data["consecutive_failures"] and data.get("spawn_failures"):
        data["consecutive_failures"] = data["spawn_failures"]
    if not data["last_failure_error"] and data.get("last_spawn_error"):
        data["last_failure_error"] = data["last_spawn_error"]
    return data


def read_tasks(
    db_path: str | Path,
    *,
    statuses: list[str] | tuple[str, ...] | set[str] | None = None,
    include_archived: bool = False,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Read tasks from kanban.db with SQLite URI mode=ro.

    The query introspects available columns first, so older boards missing
    additive fields such as finished_at, completed_at, or failure counters do
    not crash the autonomy snapshot.
    """
    path = Path(db_path).expanduser()
    if not path.exists():
        return []
    with connect_readonly(path) as conn:
        available = _columns(conn, "tasks")
        if not available:
            return []
        selected = [column for column in DEFAULT_COLUMNS if column in available]
        sql = f"SELECT {', '.join(selected)} FROM tasks WHERE 1 = 1"
        params: list[Any] = []
        if "status" in available:
            if statuses:
                status_values = list(statuses)
                placeholders = ", ".join("?" for _ in status_values)
                sql += f" AND status IN ({placeholders})"
                params.extend(status_values)
            elif not include_archived:
                sql += " AND status != ?"
                params.append("archived")
        if "created_at" in available:
            sql += " ORDER BY created_at DESC"
        elif "id" in available:
            sql += " ORDER BY id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
        return [_normalize_task(row, selected) for row in rows]


def read_blocked_tasks(db_path: str | Path, *, limit: int | None = None) -> list[dict[str, Any]]:
    return read_tasks(db_path, statuses=["blocked"], include_archived=True, limit=limit)
