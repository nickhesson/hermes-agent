from __future__ import annotations

import sqlite3

import pytest

from hermes_cli.autonomy.control_db import (
    connect,
    init_db,
    insert_receipt,
    list_open_inbox,
    retire_stale_inbox_items,
    retire_stale_packets,
    upsert_inbox_item,
    upsert_job_health,
    upsert_packet,
    upsert_signal,
)
from hermes_cli.autonomy.kanban_readonly import connect_readonly, read_tasks
from hermes_cli.autonomy.models import AutonomyLane, AutonomyPacket, AutonomySignal, InboxStatus, JobHealth, NickInboxItem, PacketType


def test_sidecar_db_creation_and_upserts(tmp_path):
    db_path = tmp_path / "autonomy_control.db"
    conn = connect(str(db_path))
    init_db(conn)

    names = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "autonomy_signals",
        "autonomy_packets",
        "nick_inbox_items",
        "autonomy_job_health",
        "autonomy_receipts",
        "autonomy_decisions",
    } <= names

    signal_id = upsert_signal(
        conn,
        AutonomySignal(
            source_kind="kanban",
            source_id="t_1",
            signal_type="blocked_task",
            title="Blocked task",
        ),
    )
    packet_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Deep reasoning: blocked task",
            lane=AutonomyLane.APPROVAL_CARD,
        ),
    )
    inbox_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Ready to Review",
            title="Review blocked task",
            why_it_matters="It is blocking follow-on work.",
            suggested_action="review",
            lane=AutonomyLane.APPROVAL_CARD,
            linked_packet_id=int(packet_id),
        ),
    )

    assert int(signal_id) > 0
    assert int(packet_id) > 0
    assert int(inbox_id) > 0
    assert [item.title for item in list_open_inbox(conn)] == ["Review blocked task"]


def test_kanban_readonly_mode_never_writes(tmp_path):
    db_path = tmp_path / "kanban.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at INTEGER
        )
        """
    )
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at) VALUES (?, ?, ?, ?)",
        ("t_1", "read only", "blocked", 1),
    )
    conn.commit()
    conn.close()
    before = db_path.read_bytes()

    tasks = read_tasks(db_path, include_archived=True)

    assert tasks[0]["title"] == "read only"
    assert db_path.read_bytes() == before
    with connect_readonly(db_path) as ro:
        with pytest.raises(sqlite3.OperationalError):
            ro.execute(
                "INSERT INTO tasks (id, title, status, created_at) VALUES ('t_2', 'write', 'ready', 2)"
            )


def test_kanban_missing_columns_do_not_crash(tmp_path):
    db_path = tmp_path / "legacy-kanban.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            status TEXT NOT NULL
        )
        """
    )
    conn.execute("INSERT INTO tasks (id, title, status) VALUES ('t_legacy', 'old shape', 'blocked')")
    conn.commit()
    conn.close()

    tasks = read_tasks(db_path, statuses=["blocked"])

    assert tasks == [
        {
            "id": "t_legacy",
            "title": "old shape",
            "body": None,
            "assignee": None,
            "status": "blocked",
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
    ]


def test_upsert_signal_refreshes_logical_signal_without_duplicates(tmp_path):
    db_path = tmp_path / "autonomy_control.db"
    conn = connect(str(db_path))
    init_db(conn)
    first = AutonomySignal(source_kind="kanban", source_id=None, signal_type="blocked_task", title="old", body="old")
    second = AutonomySignal(source_kind="kanban", source_id=None, signal_type="blocked_task", title="new", body="new")
    first_id = upsert_signal(conn, first)
    second_id = upsert_signal(conn, second)
    rows = conn.execute("SELECT id, title, body FROM autonomy_signals").fetchall()
    assert first_id == second_id
    assert len(rows) == 1
    assert rows[0]["title"] == "new"
    assert rows[0]["body"] == "new"


def test_upsert_signal_refreshes_same_source_across_signal_type_changes(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)

    first_id = upsert_signal(
        conn,
        AutonomySignal(source_kind="kanban", source_id="t1", signal_type="blocked_task", title="blocked"),
    )
    second_id = upsert_signal(
        conn,
        AutonomySignal(source_kind="kanban", source_id="t1", signal_type="repeated_failure", title="repeated"),
    )

    assert second_id == first_id
    row = conn.execute("SELECT COUNT(*), signal_type, title FROM autonomy_signals").fetchone()
    assert tuple(row) == (1, "repeated_failure", "repeated")


def test_packet_and_inbox_upserts_refresh_existing_rows(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)

    packet_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Old packet title",
            lane=AutonomyLane.APPROVAL_CARD,
        ),
    )
    refreshed_packet_id = upsert_packet(
        conn,
        AutonomyPacket(
            id=int(packet_id),
            packet_type=PacketType.DEEP_REASONING,
            title="New packet title",
            lane=AutonomyLane.ASK_NICK,
        ),
    )
    assert refreshed_packet_id == packet_id
    assert conn.execute("SELECT COUNT(*) FROM autonomy_packets").fetchone()[0] == 1
    assert tuple(conn.execute("SELECT title, lane FROM autonomy_packets").fetchone()) == ("New packet title", "ASK_NICK")

    inbox_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Ready to Review",
            title="Old inbox title",
            why_it_matters="review needed",
            suggested_action="review",
            lane=AutonomyLane.APPROVAL_CARD,
        ),
    )
    refreshed_inbox_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            id=int(inbox_id),
            bucket="Needs Nick",
            title="New inbox title",
            why_it_matters="decision needed",
            suggested_action="decide",
            lane=AutonomyLane.ASK_NICK,
        ),
    )
    assert refreshed_inbox_id == inbox_id
    assert conn.execute("SELECT COUNT(*) FROM nick_inbox_items").fetchone()[0] == 1
    assert tuple(conn.execute("SELECT title, lane FROM nick_inbox_items").fetchone()) == ("New inbox title", "ASK_NICK")


def test_packet_and_inbox_upserts_refresh_by_stable_logical_keys(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)

    first_packet_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Deep reasoning: repeated blocker",
            lane=AutonomyLane.APPROVAL_CARD,
            workspace_path="/tmp/report-out",
            summary="old summary",
        ),
    )
    second_packet_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Deep reasoning: repeated blocker",
            lane=AutonomyLane.BLOCKED,
            workspace_path="/tmp/report-out",
            summary="new summary",
        ),
    )

    assert second_packet_id == first_packet_id
    packet_row = conn.execute("SELECT COUNT(*), summary, lane FROM autonomy_packets").fetchone()
    assert tuple(packet_row) == (1, "new summary", "BLOCKED")

    first_inbox_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Ready to Review",
            title="Deep reasoning: repeated blocker",
            why_it_matters="old why",
            suggested_action="review",
            lane=AutonomyLane.APPROVAL_CARD,
            linked_task_id="t_repeat",
        ),
    )
    second_inbox_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Ready to Review",
            title="Deep reasoning: repeated blocker",
            why_it_matters="new why",
            suggested_action="review updated packet",
            lane=AutonomyLane.BLOCKED,
            linked_task_id="t_repeat",
        ),
    )

    assert second_inbox_id == first_inbox_id
    inbox_row = conn.execute("SELECT COUNT(*), why_it_matters, lane FROM nick_inbox_items").fetchone()
    assert tuple(inbox_row) == (1, "new why", "BLOCKED")


def test_task_id_packet_upsert_escapes_like_wildcards(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)

    first_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Task tXblk",
            lane=AutonomyLane.ASK_NICK,
            known_facts="task_id=tXblk\nstatus=blocked",
        ),
    )
    second_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Task t_blk",
            lane=AutonomyLane.ASK_NICK,
            known_facts="task_id=t_blk\nstatus=blocked",
        ),
    )

    assert second_id != first_id
    assert conn.execute("SELECT COUNT(*) FROM autonomy_packets").fetchone()[0] == 2


def test_inbox_upsert_allows_multiple_buckets_for_same_task(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)

    blocked_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Blocked",
            title="Blocked task card",
            why_it_matters="blocked",
            suggested_action="choose retry plan, defer, or retire",
            lane=AutonomyLane.BLOCKED,
            linked_task_id="t_blk",
        ),
    )
    review_id = upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Ready to Review",
            title="Reflection card",
            why_it_matters="review",
            suggested_action="review reflection",
            lane=AutonomyLane.APPROVAL_CARD,
            linked_task_id="t_blk",
        ),
    )

    assert review_id != blocked_id
    assert conn.execute("SELECT COUNT(*) FROM nick_inbox_items WHERE linked_task_id = 't_blk'").fetchone()[0] == 2


def test_retire_stale_packets_and_inbox_items_resolves_absent_open_rows(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)
    keep_packet = int(upsert_packet(conn, AutonomyPacket(packet_type=PacketType.DEEP_REASONING, title="Keep", lane=AutonomyLane.ASK_NICK)))
    stale_packet = int(upsert_packet(conn, AutonomyPacket(packet_type=PacketType.DEEP_REASONING, title="Stale", lane=AutonomyLane.ASK_NICK)))
    keep_inbox = int(upsert_inbox_item(conn, NickInboxItem(bucket="Ready to Review", title="Keep", why_it_matters="keep", suggested_action="review", lane=AutonomyLane.ASK_NICK)))
    stale_inbox = int(upsert_inbox_item(conn, NickInboxItem(bucket="Ready to Review", title="Stale", why_it_matters="stale", suggested_action="review", lane=AutonomyLane.ASK_NICK)))

    assert retire_stale_packets(conn, {keep_packet}) == 1
    assert retire_stale_inbox_items(conn, {keep_inbox}) == 1

    assert conn.execute("SELECT status FROM autonomy_packets WHERE id = ?", (keep_packet,)).fetchone()[0] == "open"
    assert conn.execute("SELECT status FROM autonomy_packets WHERE id = ?", (stale_packet,)).fetchone()[0] == "resolved"
    assert conn.execute("SELECT status FROM nick_inbox_items WHERE id = ?", (keep_inbox,)).fetchone()[0] == InboxStatus.OPEN.value
    assert conn.execute("SELECT status FROM nick_inbox_items WHERE id = ?", (stale_inbox,)).fetchone()[0] == InboxStatus.RESOLVED.value


def test_upsert_job_health_redacts_persisted_secret_shapes(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)
    raw_secret = "token=" + "fixture-secret-value-12345"

    upsert_job_health(
        conn,
        JobHealth(
            job_id="job_secret",
            name="Cron " + raw_secret,
            enabled=True,
            state="running " + raw_secret,
            schedule="0 8 * * *",
            deliver="telegram:" + raw_secret,
            last_status="failed " + raw_secret,
            last_delivery_error="bad auth " + raw_secret,
            sensitivity="secret " + raw_secret,
            hygiene_status="delivery_error",
            notes="notes " + raw_secret,
        ),
    )

    persisted = " ".join(str(value) for value in conn.execute("SELECT * FROM autonomy_job_health").fetchone())
    assert raw_secret not in persisted
    assert "fixture-secret-value-12345" not in persisted
    assert "[REDACTED]" in persisted


def test_sidecar_upserts_redact_signal_packet_and_inbox_boundaries(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)
    raw_secret = "token=" + "fixture-secret-value-12345"

    upsert_signal(
        conn,
        AutonomySignal(
            source_kind="kanban",
            source_id="t_secret",
            signal_type="blocked_task",
            title="Signal " + raw_secret,
            body="Body " + raw_secret,
            raw_json={"safe": "Body " + raw_secret, "unsafe": raw_secret},
        ),
    )
    packet_id = upsert_packet(
        conn,
        AutonomyPacket(
            packet_type=PacketType.DEEP_REASONING,
            title="Packet " + raw_secret,
            lane=AutonomyLane.ASK_NICK,
            summary="Summary " + raw_secret,
            known_facts="task_id=t_secret\n" + raw_secret,
        ),
    )
    upsert_inbox_item(
        conn,
        NickInboxItem(
            bucket="Needs Nick",
            title="Inbox " + raw_secret,
            why_it_matters="Why " + raw_secret,
            suggested_action="review " + raw_secret,
            lane=AutonomyLane.ASK_NICK,
            linked_packet_id=int(packet_id),
            linked_task_id="t_secret",
        ),
    )

    persisted = "\n".join(
        " ".join(str(value) for value in row)
        for table in ("autonomy_signals", "autonomy_packets", "nick_inbox_items")
        for row in conn.execute(f"SELECT * FROM {table}")
    )
    assert raw_secret not in persisted
    assert "fixture-secret-value-12345" not in persisted
    assert "[REDACTED]" in persisted


def test_insert_receipt_redacts_structured_secret_fields(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)

    insert_receipt(
        conn,
        receipt_type="snapshot",
        action="write sidecar",
        result_status="ok",
        inputs={
            "token": "opaque-value",
            "credential": "opaque-credential",
            "private_key": "opaque-private-key",
            "nested": {"client_secret": "also-opaque"},
        },
        outputs={"authorization": "Bearer opaque", "safe": "kept"},
        evidence_paths=[{"api_key": "another-opaque"}],
    )

    row = conn.execute(
        "SELECT inputs_json, outputs_json, evidence_paths_json FROM autonomy_receipts"
    ).fetchone()
    persisted = "\n".join(str(value) for value in row)
    assert "opaque-value" not in persisted
    assert "opaque-credential" not in persisted
    assert "opaque-private-key" not in persisted
    assert "also-opaque" not in persisted
    assert "Bearer opaque" not in persisted
    assert "another-opaque" not in persisted
    assert "[REDACTED]" in persisted
    assert "kept" in persisted


def test_list_open_inbox_excludes_resolved_and_archived_items(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)
    for status in (InboxStatus.RESOLVED, InboxStatus.ARCHIVED):
        upsert_inbox_item(
            conn,
            NickInboxItem(
                bucket="Ready to Review",
                title=f"{status.value} item",
                why_it_matters="already handled",
                suggested_action="none",
                lane=AutonomyLane.APPROVAL_CARD,
                status=status,
            ),
        )

    assert list_open_inbox(conn) == []


def test_upsert_job_health_same_observed_second_refreshes_row(tmp_path):
    conn = connect(str(tmp_path / "autonomy_control.db"))
    init_db(conn)
    observed_at = "2026-06-29T12:00:00+00:00"

    first_id = upsert_job_health(
        conn,
        JobHealth(
            job_id="job_1",
            name="old job name",
            enabled=True,
            hygiene_status="healthy",
            observed_at=observed_at,
        ),
    )
    second_id = upsert_job_health(
        conn,
        JobHealth(
            job_id="job_1",
            name="new job name",
            enabled=False,
            hygiene_status="paused",
            observed_at=observed_at,
        ),
    )

    row = conn.execute("SELECT name, enabled, hygiene_status FROM autonomy_job_health").fetchone()
    assert second_id == first_id
    assert conn.execute("SELECT COUNT(*) FROM autonomy_job_health").fetchone()[0] == 1
    assert tuple(row) == ("new job name", 0, "paused")
