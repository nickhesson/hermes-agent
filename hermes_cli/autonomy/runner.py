"""Dry-run-only Autonomy Runner v1.

The runner reads the latest promoted autonomy snapshot plus the active Kanban
DB in SQLite read-only mode, selects at most one task, classifies it, and
writes a receipt. It never mutates Kanban, sidecar state, cron, dashboard, or
runtime configuration.
"""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hermes_cli.autonomy.kanban_readonly import connect_readonly, read_tasks
from hermes_cli.autonomy.runner_receipts import write_runner_receipts
from hermes_cli.autonomy.sanitizer import SAFE_TASK_KEYS, redact_payload, redact_text
from hermes_cli.autonomy.scoring import should_deep_reason, should_research_first

RUNNER_VERSION = "autonomy-runner-v1.1-dry-run"
CANDIDATE_LIST_VERSION = "autonomy-runner-v1.1-candidates"
CANDIDATE_SUMMARY_CAP = 10
SNAPSHOT_ROOT_REL = Path("mission-control/receipts/autonomy-control-plane")
STALE_AFTER = timedelta(hours=72)

ROUTE_GPT55 = "GPT-5.5 High planner"
ROUTE_CODEX = "Codex implementation lane"
ROUTE_CLAUDE = "Claude review lane"
ROUTE_FABLE = "Fable 5 escalation lane"

INELIGIBLE_STATUSES = {
    "archived",
    "cancelled",
    "canceled",
    "closed",
    "complete",
    "completed",
    "done",
    "resolved",
}

RUNTIME_TERMS = (
    "runtime",
    "config",
    "configuration",
    "mcp",
    "provider",
    "gateway",
    "cron",
    "watcher",
    "watchers",
    "service restart",
    "restart service",
    "service reload",
    "reload service",
    "launchd",
)
SECRET_AUTH_TERMS = (
    "secret",
    "credential",
    "credentials",
    "oauth",
    "api key",
    "api-key",
    "token",
    "private key",
    "client secret",
)
FORBIDDEN_TERMS = (
    "production",

    "kvs",
    "pos",
    "lightspeed",
    "customer",
    "customers",
    "staff",
    "family",
    "money",
    "payment",
    "payroll",
    "legal",
    "human resources",
    "home assistant",
    "rachio",
    "physical device",
    "device actuator",
    "public post",
    "publish",
    "external send",
    "send email",
    "send sms",
    "webhook post",
)
VENDOR_HARD_STOP_PATTERNS = (
    ("choose vendor", r"\b(?:choose|select|approve|hire|onboard|replace|switch)\s+(?:a\s+|the\s+|new\s+)?vendor\b"),
    ("pay vendor", r"\b(?:pay|paying|paid)\s+(?:a\s+|the\s+)?vendor\b"),
    ("sign vendor contract", r"\b(?:sign|review|negotiate|execute)\s+(?:a\s+|the\s+)?vendor\s+(?:contract|agreement)\b"),
    ("vendor decision", r"\bvendor\s+(?:payment|invoice|contract|agreement|pricing|procurement|purchase|onboarding|integration|record|records|data)\b"),
    (
        "sensitive vendor scope",
        r"\bvendor\b.{0,40}\b(?:contract|agreement|invoice|payment|procurement|purchase|pricing|customer|production|kvs|pos|lightspeed|staff|hr|legal)\b",
    ),
    (
        "sensitive vendor scope",
        r"\b(?:contract|agreement|invoice|payment|procurement|purchase|pricing|customer|production|kvs|pos|lightspeed|staff|hr|legal)\b.{0,40}\bvendor\b",
    ),
)
EDUCATION_APPROVAL_TERMS = (
    "exam prep",
    "test prep",
    "course claims",
    "public course",
    "code-cited",
    "nec-cited",
    "compliance-sensitive",
    "jurisdiction",
)
LOCAL_WORKTREE_TERMS = (
    "local",
    "worktree",
    "repo",
    "repository",
    "patch",
    "test",
    "tests",
    "pytest",
    "docs",
    "markdown",
)
ARCHITECTURE_TERMS = ("architecture", "autonomy policy", "model routing", "approval gate")
PATCH_GT_FIVE_TERMS = ("large refactor", "multi-file", "many files", ">5 files", "more than five files")


@dataclass
class SnapshotSource:
    path: Path | None
    summary_path: Path | None
    payload: dict[str, Any]
    mtime: datetime | None
    freshness: str
    reasons: list[str]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso_from_mtime(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).replace(microsecond=0).isoformat()


def _default_output_dir(profile_name: str) -> Path:
    stamp = _utcnow().strftime("%Y%m%dT%H%M%SZ")
    return Path(tempfile.gettempdir()) / "hermes-autonomy-runner" / profile_name / stamp


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _snapshot_candidates(profile_path: Path) -> list[Path]:
    root = profile_path / SNAPSHOT_ROOT_REL
    if not root.exists():
        return []
    summaries = [path for path in root.rglob("summary.json") if path.is_file()]
    return sorted(summaries, key=lambda path: (path.stat().st_mtime, str(path)), reverse=True)


def _find_latest_snapshot(profile_name: str, profile_path: Path) -> SnapshotSource:
    reasons: list[str] = []
    now = _utcnow()
    for summary_path in _snapshot_candidates(profile_path):
        payload = _load_json(summary_path)
        if not payload:
            reasons.append(f"ignored unreadable summary: {summary_path}")
            continue
        if payload.get("profile") not in {None, profile_name}:
            reasons.append(f"ignored profile mismatch: {summary_path}")
            continue
        if not (payload.get("acceptance_ok") is True or payload.get("ok") is True):
            reasons.append(f"ignored unaccepted snapshot: {summary_path}")
            continue
        mtime = datetime.fromtimestamp(summary_path.stat().st_mtime, tz=timezone.utc).replace(microsecond=0)
        freshness = "PASS"
        if now - mtime > STALE_AFTER:
            freshness = "STALE"
            reasons.append(f"latest accepted snapshot is older than {int(STALE_AFTER.total_seconds() // 3600)} hours")
        return SnapshotSource(
            path=summary_path.parent,
            summary_path=summary_path,
            payload=payload,
            mtime=mtime,
            freshness=freshness,
            reasons=reasons,
        )
    return SnapshotSource(
        path=None,
        summary_path=None,
        payload={},
        mtime=None,
        freshness="MISSING",
        reasons=reasons or ["no accepted autonomy snapshot summary found"],
    )


def _resolve_active_kanban(profile_path: Path) -> tuple[Path | None, str | None, str | None]:
    try:
        from hermes_cli.autonomy.cli import _resolve_kanban_db_path

        db_path, board, source = _resolve_kanban_db_path(profile_path)
        return db_path, board, source
    except Exception:
        return None, None, None


def _table_counts(db_path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not db_path.exists():
        return counts
    with connect_readonly(db_path) as conn:
        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        for row in table_rows:
            table = str(row["name"])
            try:
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except sqlite3.Error:
                counts[table] = -1
    return counts


def _contains_any(text: str, terms: tuple[str, ...]) -> list[str]:
    haystack = text.casefold()
    return [term for term in terms if term in haystack]


def _vendor_hard_stop_hits(text: str) -> list[str]:
    haystack = text.casefold()
    hits: list[str] = []
    for label, pattern in VENDOR_HARD_STOP_PATTERNS:
        if re.search(pattern, haystack):
            hits.append(label)
    return sorted(set(hits))


def _task_text(task: dict[str, Any]) -> str:
    return " ".join(
        str(task.get(key) or "")
        for key in (
            "id",
            "title",
            "body",
            "status",
            "project_id",
            "workspace_path",
            "last_failure_error",
            "result",
            "block_kind",
        )
    )


def _eligible(task: dict[str, Any]) -> bool:
    status = str(task.get("status") or "").strip().casefold()
    if status in INELIGIBLE_STATUSES:
        return False
    if status == "blocked" and "approval" not in str(task.get("block_kind") or "").casefold():
        return False
    return bool(str(task.get("id") or "").strip() and str(task.get("title") or "").strip())


def _task_priority(task: dict[str, Any]) -> int:
    try:
        return int(task.get("priority") or 0)
    except (TypeError, ValueError):
        return 0


def _task_created_at(task: dict[str, Any]) -> int:
    try:
        return int(task.get("created_at") or 0)
    except (TypeError, ValueError):
        return 0


def _select_task(
    tasks: list[dict[str, Any]],
    *,
    card_id: str | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    reasons: list[str] = []
    eligible = _rank_eligible(tasks)
    if card_id:
        selected = next((task for task in eligible if str(task.get("id")) == str(card_id)), None)
        if selected is None:
            reasons.append(f"requested card id was not eligible: {card_id}")
        else:
            reasons.append(f"selected explicitly requested card id: {card_id}")
        return selected, eligible, reasons
    if eligible:
        reasons.append("selected deterministically by priority, age, and task id")
        return eligible[0], eligible, reasons
    reasons.append("no task passed eligibility filters")
    return None, eligible, reasons


def _classify(task: dict[str, Any] | None) -> tuple[str, list[str], float, bool]:
    if task is None:
        return "BLOCKED", ["no selected task"], 0.0, False
    text = _task_text(task)
    reasons: list[str] = []
    forbidden_hits = _contains_any(text, FORBIDDEN_TERMS)
    vendor_hard_stop_hits = _vendor_hard_stop_hits(text)
    secret_hits = _contains_any(text, SECRET_AUTH_TERMS)
    runtime_hits = _contains_any(text, RUNTIME_TERMS)
    education_approval_hits = _contains_any(text, EDUCATION_APPROVAL_TERMS)
    local_hits = _contains_any(text, LOCAL_WORKTREE_TERMS)
    failures = int(task.get("consecutive_failures") or 0)
    status = str(task.get("status") or "").casefold()

    hard_stop_hits = sorted(set(forbidden_hits + vendor_hard_stop_hits))
    if hard_stop_hits:
        reasons.append(f"hard-stop scope terms detected: {', '.join(hard_stop_hits)}")
        return "FORBIDDEN_WITHOUT_SCOPE", reasons, 0.55, True
    if secret_hits:
        reasons.append(f"secret/auth scope terms detected: {', '.join(sorted(set(secret_hits)))}")
        return "ASK_NICK", reasons, 0.6, True
    if runtime_hits:
        reasons.append(f"runtime/config scope terms detected: {', '.join(sorted(set(runtime_hits)))}")
        return "APPROVAL_CARD", reasons, 0.68, True
    if education_approval_hits:
        reasons.append(
            "education/compliance/public-claim scope requires approval: "
            f"{', '.join(sorted(set(education_approval_hits)))}"
        )
        return "APPROVAL_CARD", reasons, 0.72, True
    if failures >= 3 or status == "blocked":
        reasons.append("task is blocked or has reached repeated-failure stop threshold")
        return "BLOCKED", reasons, 0.45, False
    if local_hits:
        reasons.append(f"local worktree-safe terms detected: {', '.join(sorted(set(local_hits)))}")
        return "LOCAL_WORKTREE_SAFE", reasons, 0.86 if failures == 0 else 0.72, False
    reasons.append("task can be handled as read-only planning/review in dry-run")
    return "READ_ONLY", reasons, 0.84 if failures == 0 else 0.7, False


def _research_required(task: dict[str, Any] | None, confidence: float) -> tuple[bool, list[str]]:
    if task is None:
        return False, []
    text = _task_text(task)
    required = should_research_first(text, project=str(task.get("project_id") or ""), known_external_services=())
    reasons: list[str] = []
    if required:
        reasons.append("external/current-source trigger matched task text")
    if confidence < 0.8:
        required = True
        reasons.append("confidence below 80 percent")
    return required, reasons


def _deep_required(
    task: dict[str, Any] | None,
    *,
    confidence: float,
    high_stakes: bool,
    research_required: bool,
) -> tuple[bool, list[str]]:
    if task is None:
        return False, []
    text = _task_text(task)
    failures = int(task.get("consecutive_failures") or 0)
    source_conflict = bool(task.get("source_conflict") or "source conflict" in text.casefold())
    patch_file_count = 6 if _contains_any(text, PATCH_GT_FIVE_TERMS) else 0
    user_requested = bool(_contains_any(text, ("fable", "deep reasoning", "deep-reasoning")))
    architecture = bool(_contains_any(text, ARCHITECTURE_TERMS))
    deep = should_deep_reason(
        confidence=confidence,
        failure_count=failures,
        source_conflict=source_conflict,
        touches_sensitive=high_stakes or architecture,
        patch_file_count=patch_file_count,
        tests_failed=failures >= 2,
        user_requested=user_requested,
    )
    reasons: list[str] = []
    if confidence < 0.8:
        reasons.append("confidence below 80 percent")
    if failures >= 2:
        reasons.append("repeated failure")
    if source_conflict:
        reasons.append("source conflict")
    if patch_file_count > 5:
        reasons.append("patch likely touches more than five files")
    if architecture:
        reasons.append("architecture/autonomy policy trigger")
    if high_stakes:
        reasons.append("high-stakes safety gate")
    if user_requested:
        reasons.append("Nick/task explicitly requested Fable or deep reasoning")
    if research_required and confidence < 0.8 and "confidence below 80 percent" not in reasons:
        reasons.append("research required with low confidence")
    return deep, reasons


def _route(action_class: str, *, deep: bool) -> list[str]:
    route = [ROUTE_GPT55, ROUTE_CLAUDE]
    if action_class == "LOCAL_WORKTREE_SAFE":
        route.append(ROUTE_CODEX)
    if deep:
        route.append(ROUTE_FABLE)
    if action_class == "ASK_NICK":
        route.append("ASK_NICK")
    if action_class in {"BLOCKED", "FORBIDDEN_WITHOUT_SCOPE"}:
        route.append("BLOCKED")
    return route


def _safe_task(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if task is None:
        return None
    payload = redact_payload(task, allowed_keys=SAFE_TASK_KEYS)
    return payload if isinstance(payload, dict) else None


def _candidate_summary(task: dict[str, Any], *, rank: int) -> dict[str, Any]:
    action_class, class_reasons, confidence, high_stakes = _classify(task)
    research_required, research_reasons = _research_required(task, confidence)
    deep_required, deep_reasons = _deep_required(
        task,
        confidence=confidence,
        high_stakes=high_stakes,
        research_required=research_required,
    )
    summary = {
        "rank": rank,
        "id": str(task.get("id") or ""),
        "title": redact_text(task.get("title")) or "",
        "status": redact_text(task.get("status")) or "",
        "current_bucket": redact_text(task.get("status")) or "",
        "source": "kanban-active-board",
        "priority": _task_priority(task),
        "created_at": _task_created_at(task),
        "project_id": redact_text(task.get("project_id")) or "",
        "action_class_preview": action_class,
        "research_first_preview": research_required,
        "deep_reasoning_preview": deep_required,
        "eligible": True,
        "eligibility_reason": "task has id/title and is not archived/completed/cancelled; blocked tasks allowed only for approval blocks",
        "gating_reason": "; ".join(class_reasons) if class_reasons else "no gating reason detected",
        "classification_confidence": confidence,
        "high_stakes_preview": high_stakes,
        "research_reasons": research_reasons,
        "deep_reasoning_reasons": deep_reasons,
    }
    redacted = redact_payload(summary)
    assert isinstance(redacted, dict)
    return redacted


def _rank_eligible(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    eligible = [task for task in tasks if _eligible(task)]
    return sorted(
        eligible,
        key=lambda task: (-_task_priority(task), _task_created_at(task), str(task.get("id") or "")),
    )


def _candidate_summaries(eligible: list[dict[str, Any]], *, limit: int = CANDIDATE_SUMMARY_CAP) -> list[dict[str, Any]]:
    return [_candidate_summary(task, rank=index) for index, task in enumerate(eligible[:limit], start=1)]


def _base_receipt(
    *,
    profile_name: str,
    source: SnapshotSource,
    kanban_payload: dict[str, Any],
    receipt_type: str,
) -> dict[str, Any]:
    return {
        "runner_version": RUNNER_VERSION,
        "receipt_type": receipt_type,
        "profile": profile_name,
        "generated_at": _utcnow().isoformat(),
        "source_snapshot": {
            "path": str(source.path) if source.path else None,
            "summary_path": str(source.summary_path) if source.summary_path else None,
            "mtime": source.mtime.isoformat() if source.mtime else None,
            "acceptance_ok": bool(source.payload.get("acceptance_ok") or source.payload.get("ok")),
            "reasons": source.reasons,
        },
        "kanban_source": kanban_payload,
        "selected_task": None,
        "selection": {"candidate_count": 0, "selected_count": 0, "max_candidates": 1, "reasons": [], "eligible_candidates": []},
        "action_class": "BLOCKED",
        "classification_reasons": [],
        "research_first_required": False,
        "research_reasons": [],
        "deep_reasoning_escalation": False,
        "deep_reasoning_reasons": [],
        "model_route": [ROUTE_GPT55, ROUTE_CLAUDE, "BLOCKED"],
        "plan": [],
        "research_plan": [],
        "tests": [],
        "verification_plan": [],
        "rollback": ["No rollback needed; dry-run performed no mutation."],
        "safety_gates": [
            "dry-run only",
            "read-only Kanban and snapshot reads",
            "no dashboard actions",
            "no Kanban or sidecar writes",
            "no cron/runtime/config/MCP/provider/gateway changes",
            "no model calls",
        ],
        "stop_conditions": [],
        "exact_nick_decision_needed": "",
        "mutations_performed": [],
        "dashboard_actions_invoked": [],
        "db_writes": [],
        "cron_changes": [],
        "runtime_changes": [],
        "model_calls_performed": [],
        "no_model_calls": True,
        "verdict": "DRY_RUN_ONLY",
    }


def _finalize_receipt(receipt: dict[str, Any], output_dir: str | Path) -> dict[str, Any]:
    redacted = redact_payload(receipt)
    assert isinstance(redacted, dict)
    out = Path(output_dir).expanduser().resolve()
    paths = {
        "json": str(out / "autonomy-runner-dry-run.json"),
        "markdown": str(out / "autonomy-runner-dry-run.md"),
    }
    redacted["receipt_paths"] = paths
    write_runner_receipts(redacted, output_dir)
    return redacted


def _kanban_payload(
    *,
    source: SnapshotSource,
    profile_path: Path,
) -> tuple[dict[str, Any], Path | None, list[str]]:
    reasons: list[str] = []
    summary = source.payload
    db_value = summary.get("kanban_db_path")
    db_path = Path(str(db_value)).expanduser().resolve() if db_value else None
    board = summary.get("kanban_board")
    source_name = summary.get("kanban_source")
    freshness = source.freshness if source.freshness in {"PASS", "STALE"} else "CONFLICT"
    active_db, active_board, active_source = _resolve_active_kanban(profile_path)
    if source.freshness in {"MISSING", "STALE"}:
        pass
    elif not db_path or not db_path.exists():
        freshness = "CONFLICT"
        reasons.append("snapshot kanban_db_path is missing or does not exist")
    elif source_name != "boards-store":
        freshness = "CONFLICT"
        reasons.append("snapshot source is not the board-store primary source")
    elif active_db and active_db.exists() and active_db.resolve() != db_path:
        freshness = "CONFLICT"
        reasons.append(f"active board DB disagrees with snapshot: {active_db}")
    elif active_board and board and str(active_board) != str(board):
        freshness = "CONFLICT"
        reasons.append(f"active board name disagrees with snapshot: {active_board}")
    payload = {
        "board": board,
        "db_path": str(db_path) if db_path else None,
        "read_only": True,
        "source": source_name,
        "active_board": active_board,
        "active_source": active_source,
        "freshness": freshness,
        "db_mtime": _iso_from_mtime(db_path),
        "table_counts": _table_counts(db_path) if db_path and db_path.exists() else {},
        "reasons": reasons,
    }
    return payload, db_path, reasons


def _build_plans(
    *,
    action_class: str,
    selected: dict[str, Any] | None,
    research_required: bool,
) -> tuple[list[str], list[str], list[str], list[str], str, list[str]]:
    title = redact_text(selected.get("title")) if selected else None
    stop_conditions: list[str] = ["stop before any mutation; this runner only emits receipts"]
    research_plan: list[str] = []
    if research_required:
        research_plan = [
            "Identify current primary documentation or source-of-truth anchors before implementation.",
            "Summarize constraints and unknowns without sending data externally.",
            "Return a decision-ready research summary before any patch or live action.",
        ]
    tests = [
        "Verify receipt schema and selected task ID.",
        "Verify mutation arrays remain empty.",
        "Run the relevant local tests only after scoped implementation approval.",
    ]
    rollback = ["No rollback needed; dry-run performed no mutation."]
    if action_class == "LOCAL_WORKTREE_SAFE":
        plan = [
            f"Prepare an isolated local worktree plan for {title or 'the selected task'}.",
            "Preserve the current branch/worktree state before editing.",
            "Limit implementation to local files and local tests until Nick approves any external action.",
        ]
        decision = "Approve or decline scoped local worktree implementation for this selected task only."
    elif action_class == "READ_ONLY":
        plan = [
            f"Continue with read-only analysis for {title or 'the selected task'}.",
            "Produce findings and a next-step recommendation without modifying state.",
        ]
        decision = "No Nick decision is required for read-only planning; ask before any scope expansion."
    elif action_class == "APPROVAL_CARD":
        plan = [
            "Draft an approval card with exact scope, commands or diff, blast radius, and rollback.",
            "Do not execute the gated action until Nick approves this instance.",
        ]
        decision = "Approve, revise, or decline the exact approval-card scope for this task."
        stop_conditions.append("runtime/config/cron/service/provider/MCP scope requires approval")
    elif action_class == "ASK_NICK":
        plan = [
            "Ask Nick for an explicit per-instance decision before preparing any live action.",
            "Keep all secrets and auth material out of receipts and prompts.",
        ]
        decision = "Nick must name the approved scope explicitly before any continuation."
        stop_conditions.append("secret/auth ambiguity requires Nick")
    elif action_class == "FORBIDDEN_WITHOUT_SCOPE":
        plan = [
            "Do not prepare a live payload or executable command.",
            "Provide only a blocked summary and the exact scope Nick would need to authorize separately.",
        ]
        decision = "Nick must provide a new explicit instruction naming the high-stakes scope; default is stop."
        stop_conditions.append("hard-stop production/people/money/device/public-send scope detected")
    else:
        plan = ["Stop; source, task state, or prior failures prevent safe continuation."]
        decision = "Resolve the blocker or choose a different card before continuing."
        stop_conditions.append("blocked task or stale/conflicting evidence")
    return plan, research_plan, tests, rollback, decision, stop_conditions


def list_candidates(
    *,
    profile_name: str,
    profile_path: str | Path | None = None,
    source: str = "latest-snapshot",
    limit: int = CANDIDATE_SUMMARY_CAP,
) -> dict[str, Any]:
    """Return read-only eligible Autonomy Runner candidates."""
    if source != "latest-snapshot":
        raise ValueError("Autonomy Runner v1.1 only supports --source latest-snapshot")
    profile = Path(profile_path).expanduser().resolve() if profile_path else None
    if profile is None:
        from hermes_cli.autonomy.cli import _resolve_profile_path

        profile = _resolve_profile_path(profile_name)
    snapshot = _find_latest_snapshot(profile_name, profile)
    kanban_payload, kanban_db, kanban_reasons = _kanban_payload(source=snapshot, profile_path=profile)
    payload: dict[str, Any] = {
        "runner_version": CANDIDATE_LIST_VERSION,
        "receipt_type": "CANDIDATE_LIST",
        "profile": profile_name,
        "generated_at": _utcnow().isoformat(),
        "source_snapshot": {
            "path": str(snapshot.path) if snapshot.path else None,
            "summary_path": str(snapshot.summary_path) if snapshot.summary_path else None,
            "mtime": snapshot.mtime.isoformat() if snapshot.mtime else None,
            "acceptance_ok": bool(snapshot.payload.get("acceptance_ok") or snapshot.payload.get("ok")),
            "reasons": snapshot.reasons,
        },
        "kanban_source": kanban_payload,
        "candidate_count": 0,
        "eligible_candidates": [],
        "eligible_candidate_summary_cap": int(limit),
        "query": "read_tasks(include_archived=False, limit=250) + v1 eligibility filters",
        "safety_gates": [
            "candidate-list only",
            "read-only Kanban and snapshot reads",
            "no dashboard actions",
            "no Kanban or sidecar writes",
            "no cron/runtime/config/MCP/provider/gateway changes",
            "no model calls",
        ],
        "mutations_performed": [],
        "dashboard_actions_invoked": [],
        "db_writes": [],
        "cron_changes": [],
        "runtime_changes": [],
        "model_calls_performed": [],
        "no_model_calls": True,
        "ok": False,
        "reasons": [],
    }
    if snapshot.freshness != "PASS" or kanban_payload["freshness"] != "PASS" or not kanban_db:
        payload["reasons"] = snapshot.reasons + kanban_reasons + [
            "source snapshot is missing, stale, or conflicts with the active board"
        ]
        redacted = redact_payload(payload)
        assert isinstance(redacted, dict)
        return redacted
    tasks = read_tasks(kanban_db, include_archived=False, limit=250)
    eligible = _rank_eligible(tasks)
    payload["candidate_count"] = len(eligible)
    payload["eligible_candidates"] = _candidate_summaries(eligible, limit=int(limit))
    payload["ok"] = True
    payload["reasons"] = ["listed eligible candidates without mutation"]
    redacted = redact_payload(payload)
    assert isinstance(redacted, dict)
    return redacted


def run_dry_run(
    *,
    profile_name: str,
    output_dir: str | Path | None = None,
    profile_path: str | Path | None = None,
    card_id: str | None = None,
    source: str = "latest-snapshot",
    no_model_calls: bool = True,
    max_candidates: int = 1,
) -> dict[str, Any]:
    if source != "latest-snapshot":
        raise ValueError("Autonomy Runner v1 only supports --source latest-snapshot")
    if not no_model_calls:
        raise ValueError("Autonomy Runner v1 dry-run does not support model calls")
    if int(max_candidates) != 1:
        raise ValueError("Autonomy Runner v1 dry-run selects exactly one candidate")

    profile = Path(profile_path).expanduser().resolve() if profile_path else None
    if profile is None:
        from hermes_cli.autonomy.cli import _resolve_profile_path

        profile = _resolve_profile_path(profile_name)
    out = Path(output_dir).expanduser().resolve() if output_dir else _default_output_dir(profile_name).resolve()

    snapshot = _find_latest_snapshot(profile_name, profile)
    kanban_payload, kanban_db, kanban_reasons = _kanban_payload(source=snapshot, profile_path=profile)
    if snapshot.freshness != "PASS" or kanban_payload["freshness"] != "PASS" or not kanban_db:
        receipt = _base_receipt(
            profile_name=profile_name,
            source=snapshot,
            kanban_payload=kanban_payload,
            receipt_type="BLOCKED",
        )
        receipt["classification_reasons"] = snapshot.reasons + kanban_reasons
        receipt["stop_conditions"] = ["source snapshot is missing, stale, or conflicts with the active board"]
        receipt["exact_nick_decision_needed"] = "Refresh or repair the autonomy snapshot source before runner continuation."
        return _finalize_receipt(receipt, out)

    tasks = read_tasks(kanban_db, include_archived=False, limit=250)
    selected, eligible, selection_reasons = _select_task(tasks, card_id=card_id)
    if selected is None:
        receipt = _base_receipt(
            profile_name=profile_name,
            source=snapshot,
            kanban_payload=kanban_payload,
            receipt_type="NO_ELIGIBLE_TASK",
        )
        receipt["selection"] = {
            "candidate_count": len(eligible),
            "selected_count": 0,
            "max_candidates": 1,
            "reasons": selection_reasons,
            "query": "read_tasks(include_archived=False, limit=250) + v1 eligibility filters",
            "eligible_candidates": _candidate_summaries(eligible),
            "eligible_candidate_summary_cap": CANDIDATE_SUMMARY_CAP,
        }
        receipt["action_class"] = "BLOCKED"
        receipt["classification_reasons"] = ["no eligible candidate selected"]
        receipt["stop_conditions"] = ["no eligible task available"]
        receipt["exact_nick_decision_needed"] = "Choose a specific card with --card-id or refresh the active board."
        return _finalize_receipt(receipt, out)

    action_class, class_reasons, confidence, high_stakes = _classify(selected)
    research_required, research_reasons = _research_required(selected, confidence)
    deep_required, deep_reasons = _deep_required(
        selected,
        confidence=confidence,
        high_stakes=high_stakes,
        research_required=research_required,
    )
    plan, research_plan, tests, rollback, decision, stop_conditions = _build_plans(
        action_class=action_class,
        selected=selected,
        research_required=research_required,
    )
    receipt = _base_receipt(
        profile_name=profile_name,
        source=snapshot,
        kanban_payload=kanban_payload,
        receipt_type="DRY_RUN_SELECTION",
    )
    receipt.update(
        {
            "selected_task": _safe_task(selected),
            "selection": {
                "candidate_count": len(eligible),
                "selected_count": 1,
                "max_candidates": 1,
                "selected_id": str(selected.get("id")),
                "reasons": selection_reasons,
                "query": "read_tasks(include_archived=False, limit=250) + v1 eligibility filters",
                "eligible_candidates": _candidate_summaries(eligible),
                "eligible_candidate_summary_cap": CANDIDATE_SUMMARY_CAP,
            },
            "action_class": action_class,
            "classification_reasons": class_reasons,
            "confidence": confidence,
            "research_first_required": research_required,
            "research_reasons": research_reasons,
            "deep_reasoning_escalation": deep_required,
            "deep_reasoning_reasons": deep_reasons,
            "model_route": _route(action_class, deep=deep_required),
            "plan": plan,
            "research_plan": research_plan,
            "tests": tests,
            "verification_plan": tests,
            "rollback": rollback,
            "stop_conditions": stop_conditions,
            "exact_nick_decision_needed": decision,
        }
    )
    return _finalize_receipt(receipt, out)
