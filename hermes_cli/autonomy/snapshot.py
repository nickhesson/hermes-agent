"""Sidecar-first Autonomy Control Plane snapshot runner.

This module performs local file/SQLite work only. It reads kanban.db through
kanban_readonly.connect_readonly(), reads cron inventory JSON without mutating it,
and writes only the caller-supplied sidecar DB and report/receipt artifacts.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hermes_cli.autonomy.control_db import (
    connect,
    init_db,
    insert_receipt,
    retire_stale_inbox_items,
    retire_stale_packets,
    upsert_inbox_item,
    upsert_job_health,
    upsert_packet,
    upsert_signal,
)
from hermes_cli.autonomy.cron_health import read_cron_job_health
from hermes_cli.autonomy.inbox import build_executive_inbox_views, build_inbox_items, serialize_executive_inbox_views
from hermes_cli.autonomy.kanban_readonly import read_blocked_tasks, read_tasks
from hermes_cli.autonomy.markdown import render_packet_markdown, render_report_markdown
from hermes_cli.autonomy.models import ActionClass, AutonomyLane, AutonomyPacket, PacketType, enum_value, to_jsonable
from hermes_cli.autonomy.packets import create_deep_reasoning_packet, create_failure_reflection_packet, create_research_first_packet
from hermes_cli.autonomy.sanitizer import SAFE_TASK_KEYS, redact_payload, redact_text
from hermes_cli.autonomy.scoring import classify_autonomy_lane, should_deep_reason, should_research_first
from hermes_cli.autonomy.signals import signals_from_job_health, signals_from_tasks

def _chmod_private(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError:
        pass

def _write_private(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if isinstance(content, bytes) else "w"
    kwargs = {} if isinstance(content, bytes) else {"encoding": "utf-8"}
    with path.open(mode, **kwargs) as fh:
        fh.write(content)
    _chmod_private(path)

def _packet_slug(packet: AutonomyPacket, index: int) -> str:
    safe = "".join(ch.lower() if ch.isalnum() else "-" for ch in packet.title)
    safe = "-".join(part for part in safe.split("-") if part)[:80] or "packet"
    return f"{index:03d}-{enum_value(packet.packet_type)}-{safe}.md"

def _task_text(task: dict[str, Any]) -> str:
    return " ".join(str(task.get(key) or "") for key in ("title", "body", "result", "last_failure_error", "block_kind"))

_HIGH_STAKES_TERMS = (
    "kvs", "pos", "lightspeed", "customer", "staff", "secret", "token", "credential",
    "oauth", "production", "prod", "payment", "legal", "tax", "compliance", "runtime",
    "service restart", "deploy", "database", "migration",
)
_SECRET_TERMS = ("secret", "token", "credential", "password", "oauth", "api key", "private key")
_PRODUCTION_TERMS = (
    "kvs", "pos", "lightspeed", "customer", "staff", "production", "prod",
    "payment", "legal", "tax", "compliance", "deploy", "database", "migration",
)
_RUNTIME_CONFIG_TERMS = ("runtime", "service restart", "mcp", "cron", "config")
V1_SCOPE_METADATA = {
    "autonomy_decisions": "reserved_out_of_scope_v1_no_decision_rows_written",
    "linked_receipt_id": "reserved_out_of_scope_v1_inbox_receipt_links_not_populated",
}

def _risk_aware_lane(task: dict[str, Any], *, failures: int, is_blocked: bool, text: str) -> AutonomyLane:
    haystack = text.casefold()
    requires_secret = any(term in haystack for term in _SECRET_TERMS)
    touches_production = any(term in haystack for term in _PRODUCTION_TERMS)
    touches_runtime = any(term in haystack for term in _RUNTIME_CONFIG_TERMS)
    if any(term in haystack for term in ("legal", "tax", "compliance", "money", "payroll", "hr")):
        action = ActionClass.MONEY_LEGAL_HR
    elif requires_secret:
        action = ActionClass.SECRET_OR_AUTH
    elif any(term in haystack for term in ("kvs", "pos", "lightspeed")):
        action = ActionClass.KVS_PRODUCTION
    elif touches_production:
        action = ActionClass.PRODUCTION_WRITE
    elif touches_runtime:
        action = ActionClass.RUNTIME_CONFIG
    else:
        action = ActionClass.READ_ONLY
    risk = "high" if (requires_secret or touches_production or is_blocked or failures >= 2) else "medium"
    return classify_autonomy_lane(
        action,
        risk=risk,
        requires_secret=requires_secret,
        touches_runtime=touches_runtime,
        touches_production=touches_production,
        physical_world=False,
        failure_count=failures,
    )

def _task_needs_hard_gate(text: str) -> bool:
    haystack = text.casefold()
    return any(term in haystack for term in _HIGH_STAKES_TERMS)

def _deep_trigger_reasons(
    *,
    confidence: float,
    failures: int,
    touches_sensitive: bool,
    source_research_need: bool,
    tests_failed: bool,
    lane: AutonomyLane,
) -> list[str]:
    reasons: list[str] = []
    if confidence < 0.8:
        reasons.append("low confidence")
    if failures >= 2:
        reasons.append("repeated failure threshold")
    if touches_sensitive:
        reasons.append("sensitive/high-stakes domain")
    if source_research_need:
        reasons.append("source/research need")
    if tests_failed:
        reasons.append("tests failed")
    if enum_value(lane) in {AutonomyLane.ASK_NICK.value, AutonomyLane.APPROVAL_CARD.value, AutonomyLane.BLOCKED.value}:
        reasons.append("blocked approval gate")
    return reasons

def _deep_inspect_next(
    task: dict[str, Any],
    *,
    failures: int,
    touches_sensitive: bool,
    source_research_need: bool,
    lane: AutonomyLane,
) -> list[str]:
    inspect = ["current task state"]
    if task.get("last_failure_error") or task.get("result"):
        inspect.append("logs")
    if failures:
        inspect.append("prior failures")
    if touches_sensitive or source_research_need:
        inspect.append("docs")
    if failures or enum_value(lane) == AutonomyLane.BLOCKED.value:
        inspect.append("rollback constraints")
    return inspect

def build_packets(tasks: list[dict[str, Any]], *, workspace_path: str | None = None) -> list[AutonomyPacket]:
    packets: list[AutonomyPacket] = []
    seen: set[tuple[str, str, str]] = set()
    def add(packet: AutonomyPacket, source_id: str | None) -> None:
        key = (enum_value(packet.packet_type), source_id or packet.title, packet.title)
        if key not in seen:
            seen.add(key)
            packets.append(packet)

    for task in tasks:
        title = redact_text(task.get("title") or task.get("id") or "Kanban task") or "Kanban task"
        task_id = str(task.get("id") or "")
        text = _task_text(task)
        failures = int(task.get("consecutive_failures") or 0)
        is_blocked = str(task.get("status") or "").lower() == "blocked"
        if failures >= 2:
            add(create_failure_reflection_packet(
                title,
                "kanban",
                failures,
                error_excerpts=[redact_text(task.get("last_failure_error") or task.get("result") or "No failure excerpt recorded") or "No failure excerpt recorded"],
                environment_snapshot=[f"task_id={task_id}", f"status={task.get('status')}", f"workspace={redact_text(task.get('workspace_path')) or 'not recorded'}"],
                new_plan=["Stop automatic retry; require a materially changed plan before continuing."],
                approval_needs=["Nick or reviewer should approve the changed plan before retry."],
                workspace_path=redact_text(task.get("workspace_path")) or workspace_path,
            ), task_id)
        research_needed = should_research_first(text, project=str(task.get("project_id") or ""))
        confidence = 0.7 if is_blocked or failures else 0.9
        touches_sensitive = research_needed or _task_needs_hard_gate(text)
        source_research_need = bool(task.get("source_conflict") or task.get("source_doc_list"))
        tests_failed = failures >= 2
        deep_needed = should_deep_reason(
            confidence=confidence,
            failure_count=failures,
            source_conflict=source_research_need,
            touches_sensitive=touches_sensitive,
            patch_file_count=0,
            tests_failed=tests_failed,
            user_requested=False,
        )
        lane = _risk_aware_lane(task, failures=failures, is_blocked=is_blocked, text=text)
        if research_needed:
            packet = create_research_first_packet(
                title,
                redact_text(text) or title,
                project=str(task.get("project_id") or "Hermes/Kanban"),
                domain_tags=["auto-detected"],
                high_stakes_flags=["blocked" if is_blocked else "external/current-source"],
                hard_gates=[f"Review the research packet and choose keep, revise, or defer: {title}"],
                lane=lane,
                workspace_path=redact_text(task.get("workspace_path")) or workspace_path,
            )
            packet.known_facts = f"{packet.known_facts}\n- task_id={task_id}" if packet.known_facts else f"- task_id={task_id}"
            add(packet, task_id)
        elif deep_needed:
            add(create_deep_reasoning_packet(
                title,
                known_facts=[f"task_id={task_id}", f"status={task.get('status')}", f"failure_count={failures}"],
                unknowns=["Whether the next action is safe without Nick approval."],
                assumptions=[redact_text(task.get("body")) or "No task body recorded."],
                source_doc_list=["read-only kanban.db snapshot", "cron inventory snapshot if relevant"],
                failure_history=[redact_text(task.get("last_failure_error") or task.get("result")) or "No failure history recorded."],
                candidate_approaches=["continue read-only analysis", "prepare approval card", "mark blocked until decision"],
                selected_plan=["Use the safest lane classification before action."],
                rejected_approaches=["Do not silently retry blocked/high-risk work."],
                implementation_steps=["Review packet; only proceed inside approved scope."],
                test_plan=["No live mutation; verify with local tests or read-only checks."],
                rollback_plan=["No live change to roll back from packet generation."],
                nick_decision_needed=[f"Approve isolated worktree continuation, request revisions, or defer: {title}"],
                trigger_reasons=_deep_trigger_reasons(
                    confidence=confidence,
                    failures=failures,
                    touches_sensitive=touches_sensitive,
                    source_research_need=source_research_need,
                    tests_failed=tests_failed,
                    lane=lane,
                ),
                inspect_next=_deep_inspect_next(
                    task,
                    failures=failures,
                    touches_sensitive=touches_sensitive,
                    source_research_need=source_research_need,
                    lane=lane,
                ),
                lane=lane,
                workspace_path=redact_text(task.get("workspace_path")) or workspace_path,
            ), task_id)
    return packets

def run_snapshot(*, profile_path: str | Path, kanban_db_path: str | Path, sidecar_db_path: str | Path, output_dir: str | Path, limit: int | None = 250) -> dict[str, Any]:
    profile = Path(profile_path).expanduser()
    sidecar = Path(sidecar_db_path).expanduser()
    out = Path(output_dir).expanduser()
    packets_dir = out / "packets"
    receipts_dir = out / "receipts"
    out.mkdir(parents=True, exist_ok=True)
    packets_dir.mkdir(parents=True, exist_ok=True)
    receipts_dir.mkdir(parents=True, exist_ok=True)

    all_tasks = read_tasks(kanban_db_path, include_archived=False, limit=limit)
    blocked_tasks = [task for task in all_tasks if str(task.get("status") or "").lower() == "blocked"]
    job_health = read_cron_job_health(profile_path=profile)
    packets = build_packets(all_tasks, workspace_path=str(out))
    signals = [*signals_from_tasks(all_tasks), *signals_from_job_health(job_health)]

    conn = connect(str(sidecar))
    init_db(conn)
    signal_ids = [upsert_signal(conn, signal) for signal in signals]
    for job in job_health:
        upsert_job_health(conn, job)
    active_packet_ids: set[int] = set()
    for packet in packets:
        packet.id = int(upsert_packet(conn, packet))
        active_packet_ids.add(packet.id)
    retired_packet_count = retire_stale_packets(conn, active_packet_ids)
    inbox_items = build_inbox_items(blocked_tasks=blocked_tasks, packets=packets, job_health=job_health)
    active_inbox_ids: set[int] = set()
    for item in inbox_items:
        item.id = int(upsert_inbox_item(conn, item))
        active_inbox_ids.add(item.id)
    retired_inbox_count = retire_stale_inbox_items(conn, active_inbox_ids)

    md_path = out / "NICK-INBOX-AUTONOMY-CONTROL-PLANE.md"
    json_path = out / "nick_inbox_autonomy_control_plane.json"
    inbox_views = build_executive_inbox_views(inbox_items)
    markdown = render_report_markdown(blocked_tasks=blocked_tasks, inbox_items=inbox_items, packets=packets, job_health=job_health)
    payload = redact_payload({
        "sidecar_db_path": str(sidecar),
        "report_path": str(md_path),
        "json_path": str(json_path),
        "blocked_tasks": [redact_payload(task, allowed_keys=SAFE_TASK_KEYS) for task in blocked_tasks],
        "job_health_count": len(job_health),
        "signals_count": len(signals),
        "signal_ids": signal_ids,
        "packets": [to_jsonable(packet) for packet in packets],
        "inbox_items": [to_jsonable(item) for item in inbox_items],
        "inbox_views": serialize_executive_inbox_views(inbox_views),
        "retired_packet_count": retired_packet_count,
        "retired_inbox_count": retired_inbox_count,
        "v1_scope": V1_SCOPE_METADATA,
    })
    _write_private(md_path, markdown)
    _write_private(json_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")

    packet_paths: list[str] = []
    for idx, packet in enumerate(packets, start=1):
        packet_path = packets_dir / _packet_slug(packet, idx)
        _write_private(packet_path, render_packet_markdown(packet))
        packet_paths.append(str(packet_path))

    receipt_id = insert_receipt(
        conn,
        receipt_type="snapshot",
        action="generated autonomy control plane sidecar snapshot",
        result_status="ok",
        inputs={"kanban_db_path": str(kanban_db_path), "profile_path": str(profile), "limit": limit},
        outputs={
            "report_path": str(md_path),
            "json_path": str(json_path),
            "packet_count": len(packet_paths),
            "inbox_count": len(inbox_items),
            "retired_packet_count": retired_packet_count,
            "retired_inbox_count": retired_inbox_count,
        },
        evidence_paths=[str(md_path), str(json_path), *packet_paths[:20]],
        risk_level="low",
        lane="AUTO_CONTINUE",
    )
    receipt_path = receipts_dir / f"receipt-{receipt_id}.json"
    _write_private(receipt_path, json.dumps({
        "receipt_id": receipt_id,
        "action": "generated autonomy control plane sidecar snapshot",
        "sidecar_db_path": str(sidecar),
        "report_path": str(md_path),
        "json_path": str(json_path),
        "packet_count": len(packet_paths),
        "inbox_count": len(inbox_items),
        "retired_packet_count": retired_packet_count,
        "retired_inbox_count": retired_inbox_count,
        "v1_scope": V1_SCOPE_METADATA,
    }, indent=2, sort_keys=True) + "\n")
    _chmod_private(sidecar)
    conn.close()
    return {
        "sidecar_db_path": str(sidecar),
        "report_path": str(md_path),
        "json_path": str(json_path),
        "packet_dir": str(packets_dir),
        "receipt_path": str(receipt_path),
        "packet_count": len(packet_paths),
        "inbox_count": len(inbox_items),
        "retired_packet_count": retired_packet_count,
        "retired_inbox_count": retired_inbox_count,
        "signals_count": len(signals),
        "blocked_task_count": len(blocked_tasks),
        "job_health_count": len(job_health),
    }
