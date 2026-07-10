from __future__ import annotations

import json
import stat
import sqlite3

from hermes_cli.autonomy.inbox import build_inbox_items, highest_roi_item
from hermes_cli.autonomy.markdown import render_report_markdown
from hermes_cli.autonomy.models import AutonomyLane, JobHealth, PacketType, enum_value
from hermes_cli.autonomy.snapshot import build_packets, run_snapshot


def test_run_snapshot_writes_reports_and_sidecar_without_kanban_mutation(tmp_path):
    profile = tmp_path / "profile"
    cron_dir = profile / "cron"
    cron_dir.mkdir(parents=True)
    (cron_dir / "jobs.json").write_text(json.dumps({"jobs": [{"id": "j1", "name": "Paused KVS job", "enabled": False, "schedule": "0 8 * * *"}]}))
    kanban = tmp_path / "kanban.db"
    conn = sqlite3.connect(kanban)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT)")
    fixture_secret = "token=" + "fixture-secret-value-12345"
    fixture_title = "OAuth blocked task " + fixture_secret
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("t1", fixture_title, fixture_secret, "blocked", 2, 1, "/tmp/ws"),
    )
    conn.commit(); conn.close()
    before = kanban.read_bytes()
    result = run_snapshot(profile_path=profile, kanban_db_path=kanban, sidecar_db_path=tmp_path/'autonomy.db', output_dir=tmp_path/'out')
    assert kanban.read_bytes() == before
    assert (tmp_path/'autonomy.db').exists()
    assert result['packet_count'] >= 1
    report = (tmp_path/'out'/'NICK-INBOX-AUTONOMY-CONTROL-PLANE.md').read_text()
    payload = json.loads((tmp_path/'out'/'nick_inbox_autonomy_control_plane.json').read_text())
    receipt_payload = json.loads((tmp_path / result["receipt_path"]).read_text())
    sidecar_conn = sqlite3.connect(tmp_path / "autonomy.db")
    sidecar_conn.row_factory = sqlite3.Row
    sidecar_rows = {
        "signals": [dict(row) for row in sidecar_conn.execute("SELECT title, body, raw_json FROM autonomy_signals")],
        "packets": [dict(row) for row in sidecar_conn.execute("SELECT title, summary, assumptions, failure_history FROM autonomy_packets")],
        "inbox": [dict(row) for row in sidecar_conn.execute("SELECT title, hermes_already_did, nick_needs_to_do FROM nick_inbox_items")],
    }
    sidecar_conn.close()
    sidecar_text = json.dumps(sidecar_rows)
    assert 'Nick Inbox' in report
    for persisted_text in (sidecar_text, report, json.dumps(payload)):
        assert fixture_secret not in persisted_text
        assert "fixture-secret-value-12345" not in persisted_text
        assert "[REDACTED]" in persisted_text
    for path in [
        tmp_path / "autonomy.db",
        tmp_path / "out" / "NICK-INBOX-AUTONOMY-CONTROL-PLANE.md",
        tmp_path / "out" / "nick_inbox_autonomy_control_plane.json",
    ]:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert payload["v1_scope"] == {
        "autonomy_decisions": "reserved_out_of_scope_v1_no_decision_rows_written",
        "linked_receipt_id": "reserved_out_of_scope_v1_inbox_receipt_links_not_populated",
    }
    assert set(payload["inbox_views"]) == {"appendix_view", "executive_view", "raw_signal_view", "validation"}
    assert payload["inbox_views"]["validation"]["ok"] is True
    assert payload["inbox_views"]["raw_signal_view"]["format"] == "json_only"
    assert receipt_payload["v1_scope"] == payload["v1_scope"]


def test_run_snapshot_redacts_legacy_opt_data_from_all_generated_artifacts(tmp_path):
    profile = tmp_path / "profile"
    (profile / "cron").mkdir(parents=True)
    (profile / "cron" / "jobs.json").write_text(json.dumps({"jobs": []}))
    kanban = tmp_path / "kanban.db"
    conn = sqlite3.connect(kanban)
    conn.execute(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT)"
    )
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "t_legacy_path",
            "Local report preview with legacy workspace",
            "Review generated report at /opt/data/old/report.md before continuing.",
            "ready",
            2,
            1,
            "/opt/data/kanban/workspaces/t_legacy_path",
        ),
    )
    conn.commit()
    conn.close()

    result = run_snapshot(
        profile_path=profile,
        kanban_db_path=kanban,
        sidecar_db_path=tmp_path / "autonomy.db",
        output_dir=tmp_path / "out",
    )

    generated_paths = [path for path in (tmp_path / "out").rglob("*") if path.is_file()]
    assert generated_paths
    for path in generated_paths:
        if path.suffix.lower() in {".json", ".md", ".txt"}:
            text = path.read_text()
            assert "/opt/data" not in text, path
            assert "Not recorded" not in text, path

    payload = json.loads((tmp_path / "out" / "nick_inbox_autonomy_control_plane.json").read_text())
    payload_text = json.dumps(payload)
    assert "/opt/data" not in payload_text
    assert "[LEGACY_PATH_REDACTED]" in payload_text
    assert "legacy_unavailable" in payload_text
    assert "legacy_opt_data" in payload_text
    assert stat.S_IMODE((tmp_path / "autonomy.db").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / result["receipt_path"]).stat().st_mode) == 0o600


def test_run_snapshot_refreshes_packets_and_inbox_on_repeat_runs(tmp_path):
    profile = tmp_path / "profile"
    (profile / "cron").mkdir(parents=True)
    (profile / "cron" / "jobs.json").write_text(json.dumps({"jobs": []}))
    kanban = tmp_path / "kanban.db"
    conn = sqlite3.connect(kanban)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT)")
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("t_repeat", "Repeated local failure", "same failure", "ready", 2, 1, "/tmp/ws"),
    )
    conn.commit()
    conn.close()

    kwargs = {
        "profile_path": profile,
        "kanban_db_path": kanban,
        "sidecar_db_path": tmp_path / "autonomy.db",
        "output_dir": tmp_path / "out",
    }
    first_result = run_snapshot(**kwargs)
    second_result = run_snapshot(**kwargs)

    sidecar_conn = sqlite3.connect(tmp_path / "autonomy.db")
    try:
        packet_count = sidecar_conn.execute("SELECT COUNT(*) FROM autonomy_packets").fetchone()[0]
        inbox_count = sidecar_conn.execute("SELECT COUNT(*) FROM nick_inbox_items").fetchone()[0]
    finally:
        sidecar_conn.close()

    assert packet_count == first_result["packet_count"] == second_result["packet_count"]
    assert inbox_count == first_result["inbox_count"] == second_result["inbox_count"]
    assert second_result["retired_packet_count"] == 0
    assert second_result["retired_inbox_count"] == 0


def test_run_snapshot_resolves_sidecar_rows_when_task_disappears(tmp_path):
    profile = tmp_path / "profile"
    (profile / "cron").mkdir(parents=True)
    (profile / "cron" / "jobs.json").write_text(json.dumps({"jobs": []}))
    kanban = tmp_path / "kanban.db"
    conn = sqlite3.connect(kanban)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT)")
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("t_stale", "Repeated stale failure", "same failure", "ready", 2, 1, "/tmp/ws"),
    )
    conn.commit()
    conn.close()
    kwargs = {
        "profile_path": profile,
        "kanban_db_path": kanban,
        "sidecar_db_path": tmp_path / "autonomy.db",
        "output_dir": tmp_path / "out",
    }

    first_result = run_snapshot(**kwargs)
    conn = sqlite3.connect(kanban)
    conn.execute("DELETE FROM tasks WHERE id = 't_stale'")
    conn.commit()
    conn.close()
    second_result = run_snapshot(**kwargs)

    sidecar_conn = sqlite3.connect(tmp_path / "autonomy.db")
    try:
        packet_statuses = [row[0] for row in sidecar_conn.execute("SELECT status FROM autonomy_packets")]
        inbox_statuses = [row[0] for row in sidecar_conn.execute("SELECT status FROM nick_inbox_items")]
    finally:
        sidecar_conn.close()

    assert first_result["packet_count"] > 0
    assert first_result["inbox_count"] > 0
    assert second_result["packet_count"] == 0
    assert second_result["inbox_count"] == 0
    assert second_result["retired_packet_count"] > 0
    assert second_result["retired_inbox_count"] > 0
    assert set(packet_statuses) == {"resolved"}
    assert set(inbox_statuses) == {"resolved"}


def test_high_stakes_research_packet_never_lands_in_safe_continue():
    packets = build_packets([
        {
            "id": "t_kvs_oauth",
            "title": "Remediate KVS hardcoded Google OAuth material",
            "body": "OAuth production credential remediation needs approval",
            "status": "ready",
            "consecutive_failures": 0,
        }
    ])

    assert packets
    assert all(enum_value(packet.lane) != AutonomyLane.AUTO_CONTINUE.value for packet in packets)
    items = build_inbox_items(packets=packets)
    assert items
    assert all(item.bucket != "Safe to Continue Autonomously" for item in items)


def test_snapshot_emits_one_packet_per_task_for_research_and_deep_overlap():
    packets = build_packets([
        {
            "id": "t_overlap",
            "title": "Research Google OAuth production blocker",
            "body": "external api oauth production auth issue",
            "status": "ready",
            "consecutive_failures": 0,
        }
    ])

    assert len(packets) == 1
    assert enum_value(packets[0].packet_type) == PacketType.RESEARCH_FIRST.value


def test_security_blocker_outranks_routine_cron_hygiene():
    blocked_task = {
        "id": "t_oauth",
        "title": "Remediate KVS hardcoded Google OAuth material",
        "status": "blocked",
        "block_kind": "approval required",
        "consecutive_failures": 0,
    }
    routine_job = JobHealth(
        job_id="cron_1",
        name="Authenticated Facebook sod watcher",
        enabled=False,
        hygiene_status="paused",
        lane=AutonomyLane.AUTO_CONTINUE,
        notes="paused routine watcher",
    )

    items = build_inbox_items(blocked_tasks=[blocked_task], job_health=[routine_job])

    assert highest_roi_item(items).title == "Remediate KVS hardcoded Google OAuth material"
    assert highest_roi_item(items).risk_level == "high"


def test_report_default_inbox_is_capped_and_moves_overflow_to_appendix():
    jobs = [
        JobHealth(job_id=f"cron_{idx}", name=f"Routine watcher {idx}", enabled=False, hygiene_status="paused", lane=AutonomyLane.AUTO_CONTINUE)
        for idx in range(12)
    ]
    items = build_inbox_items(job_health=jobs)

    report = render_report_markdown(blocked_tasks=[], inbox_items=items, packets=[], job_health=jobs)

    assert report.count("### Cron hygiene: Routine watcher") <= 10
    assert "APPENDIX_VIEW" in report
    assert "+" in report and "more" in report


def test_report_redacts_blocked_task_titles_in_open_blocked_tasks():
    report = render_report_markdown(
        blocked_tasks=[{"id": "t_secret", "title": "Fix " + "token=" + "abc123" + " leak"}],
        inbox_items=[],
        packets=[],
        job_health=[],
    )

    assert "abc123" not in report
    assert "[REDACTED]" in report


def test_sensitive_blocked_card_risk_label_uses_gate_not_roi_multiplier():
    items = build_inbox_items(blocked_tasks=[
        {
            "id": "t_kvs_only",
            "title": "Remediate KVS production blocker",
            "status": "blocked",
            "block_kind": "approval required",
            "consecutive_failures": 1,
        }
    ])

    assert items[0].risk_multiplier < 3
    assert items[0].risk_level in {"high", "approval-gated"}
    assert items[0].risk_level != "medium"


def test_two_and_three_failure_thresholds_surface_visible_actions():
    tasks = [
        {
            "id": "t_two",
            "title": "Repair delivery route after repeated test failure",
            "body": "local retry failed twice; inspect logs before retry",
            "status": "ready",
            "consecutive_failures": 2,
            "last_failure_error": "pytest failed in the same assertion twice",
        },
        {
            "id": "t_three",
            "title": "Repair sidecar generation after repeated failure",
            "body": "snapshot generation keeps failing; current task state needs review",
            "status": "blocked",
            "consecutive_failures": 3,
            "last_failure_error": "same generation error three times",
        },
        {
            "id": "t_sources",
            "title": "Resolve unclear local helper behavior",
            "body": "conflicting source notes require docs check",
            "status": "ready",
            "consecutive_failures": 0,
            "source_conflict": True,
            "source_doc_list": ["local design note", "test expectation"],
        },
    ]

    packets = build_packets(tasks)
    items = build_inbox_items(packets=packets)
    by_task = {item.linked_task_id: item for item in items if item.linked_task_id in {"t_two", "t_three"}}

    assert by_task["t_two"].bucket == "Ready to Review"
    assert by_task["t_two"].lane == AutonomyLane.APPROVAL_CARD
    assert by_task["t_two"].suggested_action == "approve changed plan"
    assert by_task["t_two"].risk_level == "approval-gated"
    assert by_task["t_three"].bucket == "Blocked"
    assert by_task["t_three"].lane == AutonomyLane.BLOCKED
    assert by_task["t_three"].suggested_action == "choose retry plan, defer, or retire"
    assert by_task["t_three"].risk_level == "high"
    markdown = render_report_markdown(blocked_tasks=[], inbox_items=items, packets=packets, job_health=[])
    assert "Reflection required: Repair delivery route after repeated test failure" in markdown
    assert "Blocked after repeated failures: Repair sidecar generation after repeated failure" in markdown
    assert "- Risk level: approval-gated" in markdown
    assert "- Risk level: high" in markdown
    deep_summary = " ".join(
        packet.summary or ""
        for packet in packets
        if enum_value(packet.packet_type) == PacketType.DEEP_REASONING.value
    )
    for expected in [
        "low confidence",
        "repeated failure threshold",
        "source/research need",
        "tests failed",
        "blocked approval gate",
        "current task state",
        "logs",
        "prior failures",
        "docs",
        "rollback constraints",
    ]:
        assert expected in deep_summary
