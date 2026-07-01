"""SQLite sidecar database for autonomy-derived state.

This module only manages the sidecar DB. It never opens or migrates kanban.db.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from hermes_cli.autonomy.models import (
    AutonomyPacket,
    AutonomySignal,
    InboxStatus,
    JobHealth,
    NickInboxItem,
    enum_value,
    to_jsonable,
)
from hermes_cli.autonomy.sanitizer import redact_payload, redact_text


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS autonomy_signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  source_kind TEXT NOT NULL,
  source_id TEXT,
  source_path TEXT,
  signal_type TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT,
  severity TEXT NOT NULL DEFAULT 'info',
  confidence REAL NOT NULL DEFAULT 0.5,
  content_hash TEXT NOT NULL,
  raw_json TEXT,
  UNIQUE(source_kind, source_id, signal_type, content_hash)
);

CREATE TABLE IF NOT EXISTS autonomy_packets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  packet_type TEXT NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  lane TEXT NOT NULL,
  summary TEXT,
  goal TEXT,
  known_facts TEXT,
  unknowns TEXT,
  assumptions TEXT,
  source_doc_list TEXT,
  failure_history TEXT,
  candidate_approaches TEXT,
  selected_plan TEXT,
  rejected_approaches TEXT,
  implementation_steps TEXT,
  test_plan TEXT,
  rollback_plan TEXT,
  nick_decision_needed TEXT,
  workspace_path TEXT,
  receipt_id INTEGER,
  FOREIGN KEY(receipt_id) REFERENCES autonomy_receipts(id)
);

CREATE TABLE IF NOT EXISTS nick_inbox_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  bucket TEXT NOT NULL,
  title TEXT NOT NULL,
  why_it_matters TEXT NOT NULL,
  hermes_already_did TEXT,
  nick_needs_to_do TEXT,
  estimated_nick_minutes INTEGER NOT NULL DEFAULT 0,
  risk_level TEXT NOT NULL DEFAULT 'low',
  roi_score REAL NOT NULL DEFAULT 0,
  impact INTEGER NOT NULL DEFAULT 1 CHECK (impact BETWEEN 1 AND 5),
  urgency INTEGER NOT NULL DEFAULT 1 CHECK (urgency BETWEEN 1 AND 5),
  leverage INTEGER NOT NULL DEFAULT 1 CHECK (leverage BETWEEN 1 AND 5),
  confidence INTEGER NOT NULL DEFAULT 1 CHECK (confidence BETWEEN 1 AND 5),
  effort_hours REAL NOT NULL DEFAULT 1,
  risk_multiplier REAL NOT NULL DEFAULT 1,
  nick_dependency INTEGER NOT NULL DEFAULT 1 CHECK (nick_dependency BETWEEN 1 AND 5),
  suggested_action TEXT NOT NULL,
  lane TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  linked_receipt_id INTEGER,
  linked_packet_id INTEGER,
  linked_task_id TEXT,
  linked_workspace_path TEXT,
  linked_log_path TEXT,
  freshness_at TEXT,
  FOREIGN KEY(linked_receipt_id) REFERENCES autonomy_receipts(id),
  FOREIGN KEY(linked_packet_id) REFERENCES autonomy_packets(id)
);

CREATE TABLE IF NOT EXISTS autonomy_job_health (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  observed_at TEXT NOT NULL DEFAULT (datetime('now')),
  job_id TEXT NOT NULL,
  name TEXT NOT NULL,
  enabled INTEGER NOT NULL,
  state TEXT,
  schedule TEXT,
  deliver TEXT,
  last_run_at TEXT,
  last_status TEXT,
  last_delivery_error TEXT,
  lane TEXT,
  sensitivity TEXT,
  hygiene_status TEXT NOT NULL DEFAULT 'unknown',
  notes TEXT,
  UNIQUE(job_id, observed_at)
);

CREATE TABLE IF NOT EXISTS autonomy_receipts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  receipt_type TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT 'hermes',
  action TEXT NOT NULL,
  inputs_json TEXT,
  outputs_json TEXT,
  evidence_paths_json TEXT,
  risk_level TEXT,
  lane TEXT,
  result_status TEXT NOT NULL,
  content_hash TEXT NOT NULL
);

-- Reserved for post-v1 approval workflows. The v1 snapshot records packets,
-- inbox cards, and receipts, but it intentionally does not write decisions.
CREATE TABLE IF NOT EXISTS autonomy_decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  decision_type TEXT NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'proposed',
  exact_approval_phrase TEXT,
  scope TEXT,
  expires_at TEXT,
  risk TEXT,
  rollback_plan TEXT,
  decided_by TEXT,
  decided_at TEXT,
  linked_inbox_item_id INTEGER,
  linked_packet_id INTEGER,
  linked_receipt_id INTEGER,
  notes TEXT,
  FOREIGN KEY(linked_inbox_item_id) REFERENCES nick_inbox_items(id),
  FOREIGN KEY(linked_packet_id) REFERENCES autonomy_packets(id),
  FOREIGN KEY(linked_receipt_id) REFERENCES autonomy_receipts(id)
);

CREATE INDEX IF NOT EXISTS idx_autonomy_signals_type_created ON autonomy_signals(signal_type, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_autonomy_packets_status_lane ON autonomy_packets(status, lane, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_nick_inbox_bucket_roi ON nick_inbox_items(bucket, roi_score DESC, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_job_health_job_observed ON autonomy_job_health(job_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_receipts_created ON autonomy_receipts(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_decisions_status ON autonomy_decisions(status, created_at DESC);
"""


def connect(path: str) -> sqlite3.Connection:
    """Open a sidecar DB connection, creating parent directories as needed."""
    if path != ":memory:":
        Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.commit()


def _json_dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(to_jsonable(value), sort_keys=True, separators=(",", ":"))


def _safe_text(value: Any) -> Any:
    if value is None:
        return None
    return redact_text(str(value))


def _safe_json(value: Any) -> Any:
    return redact_payload(value)


def _packet_task_id(packet: AutonomyPacket) -> str | None:
    for value in (packet.known_facts, packet.source_doc_list):
        match = re.search(r"task_id=([^\s,;]+)", str(value or ""))
        if match:
            return match.group(1)
    return None


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _task_id_like_patterns(task_id: str) -> tuple[str, str]:
    escaped = _like_escape(task_id)
    return (f"%task_id={escaped}\n%", f"%task_id={escaped}")


def _hash_payload(payload: dict[str, Any]) -> str:
    encoded = json.dumps(to_jsonable(payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _signal_hash(signal: AutonomySignal) -> str:
    if signal.content_hash:
        return signal.content_hash
    # Stable logical key: content changes should refresh the same signal row,
    # not create an unbounded stream of near-duplicates.
    stable_key: dict[str, Any] = {
        "source_kind": signal.source_kind,
        "source_id": signal.source_id or "",
    }
    if not signal.source_id:
        stable_key["signal_type"] = signal.signal_type
    return _hash_payload(stable_key)


def upsert_signal(conn: sqlite3.Connection, signal: AutonomySignal) -> str:
    """Insert or refresh a signal and return its sidecar row id."""
    content_hash = _signal_hash(signal)
    raw_json = _json_dumps(_safe_json(signal.raw_json))
    params = (
        _safe_text(signal.source_kind),
        _safe_text(signal.source_id) or "",
        _safe_text(signal.source_path),
        _safe_text(signal.signal_type),
        _safe_text(signal.title) or "[REDACTED]",
        _safe_text(signal.body),
        _safe_text(signal.severity),
        float(signal.confidence),
        content_hash,
        raw_json,
    )
    with conn:
        if signal.source_id:
            existing = conn.execute(
                """
                SELECT id FROM autonomy_signals
                WHERE source_kind = ? AND COALESCE(source_id, '') = ? AND content_hash = ?
                ORDER BY id ASC LIMIT 1
                """,
                (_safe_text(signal.source_kind), _safe_text(signal.source_id) or "", content_hash),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    """
                    UPDATE autonomy_signals
                    SET source_path = ?, signal_type = ?, title = ?, body = ?, severity = ?,
                        confidence = ?, raw_json = ?
                    WHERE id = ?
                    """,
                    (
                        _safe_text(signal.source_path),
                        _safe_text(signal.signal_type),
                        _safe_text(signal.title) or "[REDACTED]",
                        _safe_text(signal.body),
                        _safe_text(signal.severity),
                        float(signal.confidence),
                        raw_json,
                        existing["id"],
                    ),
                )
                return str(existing["id"])
        conn.execute(
            """
            INSERT OR IGNORE INTO autonomy_signals (
              source_kind, source_id, source_path, signal_type, title, body,
              severity, confidence, content_hash, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            params,
        )
        conn.execute(
            """
            UPDATE autonomy_signals
            SET source_path = ?, title = ?, body = ?, severity = ?,
                confidence = ?, raw_json = ?
            WHERE source_kind = ? AND COALESCE(source_id, '') = ? AND signal_type = ? AND content_hash = ?
            """,
            (
                _safe_text(signal.source_path),
                _safe_text(signal.title) or "[REDACTED]",
                _safe_text(signal.body),
                _safe_text(signal.severity),
                float(signal.confidence),
                raw_json,
                _safe_text(signal.source_kind),
                _safe_text(signal.source_id) or "",
                _safe_text(signal.signal_type),
                content_hash,
            ),
        )
        row = conn.execute(
            """
            SELECT id FROM autonomy_signals
            WHERE source_kind = ? AND COALESCE(source_id, '') = ? AND signal_type = ? AND content_hash = ?
            """,
            (_safe_text(signal.source_kind), _safe_text(signal.source_id) or "", _safe_text(signal.signal_type), content_hash),
        ).fetchone()
    return str(row["id"])


_PACKET_COLUMNS = [
    "packet_type",
    "title",
    "status",
    "lane",
    "summary",
    "goal",
    "known_facts",
    "unknowns",
    "assumptions",
    "source_doc_list",
    "failure_history",
    "candidate_approaches",
    "selected_plan",
    "rejected_approaches",
    "implementation_steps",
    "test_plan",
    "rollback_plan",
    "nick_decision_needed",
    "workspace_path",
    "receipt_id",
]


def _packet_values(packet: AutonomyPacket) -> list[Any]:
    return [
        enum_value(packet.packet_type),
        _safe_text(packet.title) or "[REDACTED]",
        _safe_text(packet.status) or "open",
        enum_value(packet.lane),
        _safe_text(packet.summary),
        _safe_text(packet.goal),
        _safe_text(packet.known_facts),
        _safe_text(packet.unknowns),
        _safe_text(packet.assumptions),
        _safe_text(packet.source_doc_list),
        _safe_text(packet.failure_history),
        _safe_text(packet.candidate_approaches),
        _safe_text(packet.selected_plan),
        _safe_text(packet.rejected_approaches),
        _safe_text(packet.implementation_steps),
        _safe_text(packet.test_plan),
        _safe_text(packet.rollback_plan),
        _safe_text(packet.nick_decision_needed),
        _safe_text(packet.workspace_path),
        packet.receipt_id,
    ]


def upsert_packet(conn: sqlite3.Connection, packet: AutonomyPacket) -> str:
    values = _packet_values(packet)
    task_id = _packet_task_id(packet)
    with conn:
        if packet.id is not None:
            assignments = ", ".join(f"{col} = ?" for col in _PACKET_COLUMNS)
            cur = conn.execute(
                f"UPDATE autonomy_packets SET updated_at = datetime('now'), {assignments} WHERE id = ?",
                [*values, packet.id],
            )
            if cur.rowcount:
                return str(packet.id)
        if task_id:
            task_id_with_newline, task_id_at_end = _task_id_like_patterns(task_id)
            existing = conn.execute(
                """
                SELECT id FROM autonomy_packets
                WHERE packet_type = ?
                  AND (
                    known_facts LIKE ? ESCAPE '\\' OR known_facts LIKE ? ESCAPE '\\'
                    OR source_doc_list LIKE ? ESCAPE '\\' OR source_doc_list LIKE ? ESCAPE '\\'
                  )
                ORDER BY id ASC LIMIT 1
                """,
                (
                    enum_value(packet.packet_type),
                    task_id_with_newline,
                    task_id_at_end,
                    task_id_with_newline,
                    task_id_at_end,
                ),
            ).fetchone()
        else:
            existing = conn.execute(
                """
                SELECT id FROM autonomy_packets
                WHERE packet_type = ? AND title = ? AND COALESCE(workspace_path, '') = ?
                ORDER BY id ASC LIMIT 1
                """,
                (enum_value(packet.packet_type), _safe_text(packet.title) or "[REDACTED]", _safe_text(packet.workspace_path) or ""),
            ).fetchone()
        if existing is not None:
            packet.id = int(existing["id"])
            assignments = ", ".join(f"{col} = ?" for col in _PACKET_COLUMNS)
            conn.execute(
                f"UPDATE autonomy_packets SET updated_at = datetime('now'), {assignments} WHERE id = ?",
                [*values, packet.id],
            )
            return str(packet.id)
        placeholders = ", ".join("?" for _ in _PACKET_COLUMNS)
        columns = ", ".join(_PACKET_COLUMNS)
        cur = conn.execute(
            f"INSERT INTO autonomy_packets ({columns}) VALUES ({placeholders})",
            values,
        )
    return str(cur.lastrowid)


_INBOX_COLUMNS = [
    "bucket",
    "title",
    "why_it_matters",
    "hermes_already_did",
    "nick_needs_to_do",
    "estimated_nick_minutes",
    "risk_level",
    "roi_score",
    "impact",
    "urgency",
    "leverage",
    "confidence",
    "effort_hours",
    "risk_multiplier",
    "nick_dependency",
    "suggested_action",
    "lane",
    "status",
    "linked_receipt_id",
    "linked_packet_id",
    "linked_task_id",
    "linked_workspace_path",
    "linked_log_path",
    "freshness_at",
]


def _inbox_values(item: NickInboxItem) -> list[Any]:
    return [
        _safe_text(item.bucket) or "Ready to Review",
        _safe_text(item.title) or "[REDACTED]",
        _safe_text(item.why_it_matters) or "Review needed.",
        _safe_text(item.hermes_already_did),
        _safe_text(item.nick_needs_to_do),
        int(item.estimated_nick_minutes),
        _safe_text(item.risk_level) or "medium",
        float(item.roi_score),
        int(item.impact),
        int(item.urgency),
        int(item.leverage),
        int(item.confidence),
        float(item.effort_hours),
        float(item.risk_multiplier),
        int(item.nick_dependency),
        _safe_text(item.suggested_action) or "review",
        enum_value(item.lane),
        enum_value(item.status),
        item.linked_receipt_id,
        item.linked_packet_id,
        _safe_text(item.linked_task_id),
        _safe_text(item.linked_workspace_path),
        _safe_text(item.linked_log_path),
        _safe_text(item.freshness_at),
    ]


def upsert_inbox_item(conn: sqlite3.Connection, item: NickInboxItem) -> str:
    values = _inbox_values(item)
    with conn:
        if item.id is not None:
            assignments = ", ".join(f"{col} = ?" for col in _INBOX_COLUMNS)
            cur = conn.execute(
                f"UPDATE nick_inbox_items SET updated_at = datetime('now'), {assignments} WHERE id = ?",
                [*values, item.id],
            )
            if cur.rowcount:
                return str(item.id)
        if item.linked_task_id:
            existing = conn.execute(
                """
                SELECT id FROM nick_inbox_items
                WHERE COALESCE(linked_task_id, '') = ? AND bucket = ?
                ORDER BY id ASC LIMIT 1
                """,
                (_safe_text(item.linked_task_id) or "", _safe_text(item.bucket) or "Ready to Review"),
            ).fetchone()
        else:
            existing = conn.execute(
                """
                SELECT id FROM nick_inbox_items
                WHERE bucket = ? AND title = ? AND COALESCE(linked_task_id, '') = ?
                ORDER BY id ASC LIMIT 1
                """,
                (_safe_text(item.bucket) or "Ready to Review", _safe_text(item.title) or "[REDACTED]", ""),
            ).fetchone()
        if existing is not None:
            item.id = int(existing["id"])
            assignments = ", ".join(f"{col} = ?" for col in _INBOX_COLUMNS)
            conn.execute(
                f"UPDATE nick_inbox_items SET updated_at = datetime('now'), {assignments} WHERE id = ?",
                [*values, item.id],
            )
            return str(item.id)
        placeholders = ", ".join("?" for _ in _INBOX_COLUMNS)
        columns = ", ".join(_INBOX_COLUMNS)
        cur = conn.execute(
            f"INSERT INTO nick_inbox_items ({columns}) VALUES ({placeholders})",
            values,
        )
    return str(cur.lastrowid)


def _retire_absent_rows(
    conn: sqlite3.Connection,
    *,
    table: str,
    active_ids: set[int],
    open_statuses: tuple[str, ...],
) -> int:
    where = f"status IN ({', '.join('?' for _ in open_statuses)})"
    params: list[Any] = list(open_statuses)
    if active_ids:
        where += f" AND id NOT IN ({', '.join('?' for _ in active_ids)})"
        params.extend(sorted(active_ids))
    with conn:
        cur = conn.execute(
            f"UPDATE {table} SET status = ?, updated_at = datetime('now') WHERE {where}",
            [InboxStatus.RESOLVED.value, *params],
        )
    return int(cur.rowcount)


def retire_stale_packets(conn: sqlite3.Connection, active_packet_ids: set[int]) -> int:
    """Resolve currently open packet rows that were not emitted by this snapshot."""
    return _retire_absent_rows(
        conn,
        table="autonomy_packets",
        active_ids=active_packet_ids,
        open_statuses=("open", "blocked"),
    )


def retire_stale_inbox_items(conn: sqlite3.Connection, active_inbox_ids: set[int]) -> int:
    """Resolve currently open inbox rows that were not emitted by this snapshot."""
    return _retire_absent_rows(
        conn,
        table="nick_inbox_items",
        active_ids=active_inbox_ids,
        open_statuses=(InboxStatus.OPEN.value,),
    )


def upsert_job_health(conn: sqlite3.Connection, job: JobHealth) -> str:
    values = (
        job.observed_at,
        job.job_id,
        redact_text(job.name) or job.name,
        1 if job.enabled else 0,
        redact_text(job.state),
        redact_text(job.schedule),
        redact_text(job.deliver),
        job.last_run_at,
        redact_text(job.last_status),
        redact_text(job.last_delivery_error),
        enum_value(job.lane),
        redact_text(job.sensitivity),
        job.hygiene_status,
        redact_text(job.notes),
    )
    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO autonomy_job_health (
              observed_at, job_id, name, enabled, state, schedule, deliver,
              last_run_at, last_status, last_delivery_error, lane, sensitivity,
              hygiene_status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        conn.execute(
            """
            UPDATE autonomy_job_health
            SET name = ?, enabled = ?, state = ?, schedule = ?, deliver = ?,
                last_run_at = ?, last_status = ?, last_delivery_error = ?,
                lane = ?, sensitivity = ?, hygiene_status = ?, notes = ?
            WHERE job_id = ? AND observed_at = ?
            """,
            (
                redact_text(job.name) or job.name,
                1 if job.enabled else 0,
                redact_text(job.state),
                redact_text(job.schedule),
                redact_text(job.deliver),
                job.last_run_at,
                redact_text(job.last_status),
                redact_text(job.last_delivery_error),
                enum_value(job.lane),
                redact_text(job.sensitivity),
                job.hygiene_status,
                redact_text(job.notes),
                job.job_id,
                job.observed_at,
            ),
        )
        row = conn.execute(
            "SELECT id FROM autonomy_job_health WHERE job_id = ? AND observed_at = ?",
            (job.job_id, job.observed_at),
        )
    return str(row.fetchone()["id"])


def insert_receipt(
    conn: sqlite3.Connection,
    *,
    receipt_type: str,
    action: str,
    result_status: str,
    inputs: Any | None = None,
    outputs: Any | None = None,
    evidence_paths: Any | None = None,
    risk_level: str | None = None,
    lane: str | None = None,
    actor: str = "hermes",
) -> str:
    safe_inputs = redact_payload(inputs)
    safe_outputs = redact_payload(outputs)
    safe_evidence_paths = redact_payload(evidence_paths)
    payload = {
        "receipt_type": receipt_type,
        "actor": actor,
        "action": action,
        "inputs": safe_inputs,
        "outputs": safe_outputs,
        "evidence_paths": safe_evidence_paths,
        "risk_level": risk_level,
        "lane": lane,
        "result_status": result_status,
    }
    content_hash = _hash_payload(payload)
    with conn:
        cur = conn.execute(
            """
            INSERT INTO autonomy_receipts (
              receipt_type, actor, action, inputs_json, outputs_json,
              evidence_paths_json, risk_level, lane, result_status, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_type,
                actor,
                action,
                _json_dumps(safe_inputs),
                _json_dumps(safe_outputs),
                _json_dumps(safe_evidence_paths),
                risk_level,
                lane,
                result_status,
                content_hash,
            ),
        )
    return str(cur.lastrowid)

def _inbox_from_row(row: sqlite3.Row) -> NickInboxItem:
    return NickInboxItem(
        id=row["id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        bucket=row["bucket"],
        title=row["title"],
        why_it_matters=row["why_it_matters"],
        hermes_already_did=row["hermes_already_did"],
        nick_needs_to_do=row["nick_needs_to_do"],
        estimated_nick_minutes=row["estimated_nick_minutes"],
        risk_level=row["risk_level"],
        roi_score=row["roi_score"],
        impact=row["impact"],
        urgency=row["urgency"],
        leverage=row["leverage"],
        confidence=row["confidence"],
        effort_hours=row["effort_hours"],
        risk_multiplier=row["risk_multiplier"],
        nick_dependency=row["nick_dependency"],
        suggested_action=row["suggested_action"],
        lane=row["lane"],
        status=InboxStatus(row["status"]) if row["status"] in {item.value for item in InboxStatus} else row["status"],
        linked_receipt_id=row["linked_receipt_id"],
        linked_packet_id=row["linked_packet_id"],
        linked_task_id=row["linked_task_id"],
        linked_workspace_path=row["linked_workspace_path"],
        linked_log_path=row["linked_log_path"],
        freshness_at=row["freshness_at"] or row["updated_at"],
    )


def list_open_inbox(conn: sqlite3.Connection) -> list[NickInboxItem]:
    rows = conn.execute(
        """
        SELECT * FROM nick_inbox_items
        WHERE status = ?
        ORDER BY bucket ASC, roi_score DESC, updated_at DESC, id ASC
        """,
        (InboxStatus.OPEN.value,),
    ).fetchall()
    return [_inbox_from_row(row) for row in rows]
