"""Nick Inbox card generation helpers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from hermes_cli.autonomy.cron_health import REPEATED_FAILURE_STREAK, config_delivery_reason
from hermes_cli.autonomy.models import AutonomyLane, AutonomyPacket, JobHealth, NickInboxItem, PacketType, enum_value, to_jsonable
from hermes_cli.autonomy.sanitizer import LEGACY_PATH_REDACTION, redact_text
from hermes_cli.autonomy.scoring import compute_roi_score, should_research_first

_HIGH_IMPACT_TERMS = (
    "kvs",
    "customer",
    "staff",
    "pos",
    "lightspeed",
    "ecwid",
    "payment",
    "money",
    "legal",
    "tax",
    "secret",
    "oauth",
    "production",
    "deploy",
)
_SENSITIVE_RISK_TERMS = (
    "secret",
    "token",
    "credential",
    "password",
    "oauth",
    "api key",
    "private key",
    "client_secret",
    "customer",
    "staff",
    "payment",
    "money",
    "legal",
    "tax",
    "compliance",
    "payroll",
    "hr",
    "physical",
    "device",
    "rachio",
    "sprinkler",
    "home assistant",
)
_APPROVAL_RISK_TERMS = (
    "kvs",
    "pos",
    "lightspeed",
    "production",
    "prod",
    "deploy",
    "database",
    "migration",
    "runtime",
    "mcp",
    "cron",
    "config",
    "service restart",
)
_PLANNING_TERMS = (
    "spec",
    "specify",
    "planning",
    "plan",
    "document",
    "readme",
    "runbook",
    "draft",
    "recommend",
    "define",
    "extract",
    "triage",
    "audit",
    "report",
    "research",
    "playbook",
    "checklist",
    "read-only",
    "information architecture",
)
_HUMAN_ACTION_VERBS = ("approve", "provide", "choose", "review", "confirm", "decide")
_BUCKET_PRECEDENCE = {
    "Needs Nick": 0,
    "Blocked": 1,
    "Ready to Review": 2,
    "Optional Cleanup": 3,
    "Finished While Away": 4,
    "Hermes Running Now": 5,
    "Safe to Continue Autonomously": 6,
    "Appendix": 7,
}
_TIER_RANK = {
    "P0": 0,
    "P1": 1,
    "P2": 2,
    "P3": 3,
    "P4": 4,
    "P5": 5,
}
EXECUTIVE_BUCKET_ORDER = [
    "Needs Nick",
    "Blocked",
    "Ready to Review",
    "Optional Cleanup",
    "Finished While Away",
    "Hermes Running Now",
    "Safe to Continue Autonomously",
]
EXECUTIVE_BUCKET_CAPS = {
    "Needs Nick": 5,
    "Ready to Review": 3,
    "Blocked": 3,
    "Optional Cleanup": 3,
    "Safe to Continue Autonomously": 3,
    "Finished While Away": 3,
    "Hermes Running Now": 3,
}
EXECUTIVE_PRIMARY_CARD_LIMIT = 12
VISIBLE_P0_LIMIT = 5
CONCERN_TITLE_PREFIXES = (
    "research first:",
    "deep reasoning:",
    "reflection required:",
    "blocked after repeated failures:",
    "cron hygiene:",
    "approval-gated:",
    "human approval gate:",
    "route signal:",
    "research lane evidence_verify:",
    "research lane impact_assess:",
    "research lane safety_gate:",
)
RAW_MACHINE_STATUS_RE = re.compile(
    r"\b(?:pid|process)\s+\d+\s+(?:is\s+)?(?:not\s+alive|dead|exited|missing|stopped)\b",
    re.I,
)
RAW_PROCESS_ID_RE = re.compile(r"\b(?:pid|process)\s*(?:[:#=]\s*)?\d+\b", re.I)
BANNED_TOP_CARD_TEXT_RE = re.compile(
    # Standalone "review blocker" only — not "code-review blocker" /
    # "premium-preview blocker" compound copy in packets.
    r"(?<![\w-])review blocker\b"
    r"|\b(?:not recorded|machine health detail retained|appendix/raw json|selected by algorithm|selected by priority tier|tie[- ]breaker)\b"
    r"|\broi\s*(?:[:#=]?\s*)?\d+(?:\.\d+)?"
    r"|\bscore\s*(?:[:#=]?\s*)?\d+(?:\.\d+)?",
    re.I,
)
BANNED_NICK_ACTION_PHRASES = (
    "ok",
    "error",
    "paused",
    "last_run_failed",
    "delivery_error",
    "unknown platform",
    "review blocker",
    "do not mutate",
    "use read-only",
    "follow safety policy",
)
EXPLICIT_MEDIUM_RISK_REASON_TERMS = (
    "read-only",
    "planning",
    "spec",
    "test",
    "local worktree",
    "worktree-scoped",
    "local-only",
    "no production",
    "no customer",
    "no credential",
    "no mutation",
)
LOCAL_SCOPE_RISK_REASON = (
    "Local/worktree-scoped implementation or approval-gate work; no production, payment, customer, "
    "physical-world, runtime, cron, MCP, or service mutation is approved."
)
LOCAL_SCOPE_TERMS = (
    "local",
    "worktree",
    "worktree-scoped",
    "test",
    "tests",
    "report",
    "static report",
    "preview",
    "prototype",
    "receipt",
    "approval gate",
    "approval-gate",
    "explicit run gate",
    "run gate",
)
ALLOWED_EXECUTIVE_LINK_ROOTS = (
    Path("/Users/hermes/HermesCommandCenter"),
    Path("/Users/hermes/HermesProjects"),
    Path("/Users/hermes/.local"),
)
MACHINE_HEALTH_EXECUTIVE_COPY = (
    "The last run did not complete cleanly; Hermes can inspect logs, but needs approval before changing runtime/task state."
)
READY_REVIEW_EXECUTIVE_COPY = "Hermes has a concrete proposal ready for review before work continues."
NEEDS_NICK_EXECUTIVE_COPY = (
    "Hermes found a blocked implementation task that needs your approval before work can continue."
)


def _text(*values: object) -> str:
    return " ".join(str(v or "") for v in values).casefold()


def _contains_any(text: str, terms: Iterable[str]) -> bool:
    return any(term in text for term in terms)


def _term_pattern(term: str) -> str:
    escaped = re.escape(term.casefold())
    escaped = escaped.replace(r"\ ", r"[\s_-]+")
    return rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"


def _contains_term(text: str, term: str) -> bool:
    return re.search(_term_pattern(term), text.casefold()) is not None


def _contains_any_term(text: str, terms: Iterable[str]) -> bool:
    return any(_contains_term(text, term) for term in terms)


def _contains_unnegated_term(text: str, term: str) -> bool:
    folded = text.casefold()
    for match in re.finditer(_term_pattern(term), folded):
        prefix = folded[max(0, match.start() - 32) : match.start()]
        if re.search(r"(?:\bno\b|\bnot\b|\bwithout\b|\bdo not\b|\bdoes not\b|\bmust not\b|\bnever\b)[\s\w,;/.-]{0,32}$", prefix):
            continue
        return True
    return False


def _contains_any_unnegated_term(text: str, terms: Iterable[str]) -> bool:
    return any(_contains_unnegated_term(text, term) for term in terms)


def _has_raw_process_copy(value: object) -> bool:
    text = str(value or "")
    return bool(text) and (RAW_MACHINE_STATUS_RE.search(text) is not None or RAW_PROCESS_ID_RE.search(text) is not None)


def _has_banned_top_card_copy(value: object) -> bool:
    text = str(value or "")
    return bool(text) and (BANNED_TOP_CARD_TEXT_RE.search(text) is not None or _has_raw_process_copy(text))


def _default_why_it_matters(item: NickInboxItem) -> str:
    if item.bucket == "Needs Nick":
        return NEEDS_NICK_EXECUTIVE_COPY
    if item.bucket == "Blocked":
        return MACHINE_HEALTH_EXECUTIVE_COPY
    if item.bucket == "Ready to Review":
        return READY_REVIEW_EXECUTIVE_COPY
    if item.bucket == "Optional Cleanup":
        return "Hermes found a cleanup item that is safe to review when you have time."
    return "Hermes prepared this item from read-only autonomy signals for review."


def _default_already_did(item: NickInboxItem, *, machine_signal: bool = False) -> str:
    if machine_signal or item.bucket == "Blocked":
        return MACHINE_HEALTH_EXECUTIVE_COPY
    if item.bucket == "Needs Nick":
        return NEEDS_NICK_EXECUTIVE_COPY
    return "Hermes prepared this item from read-only autonomy signals for review."


def _default_risk_reason(item: NickInboxItem) -> str:
    risk = str(item.user_visible_risk or item.risk_level or "").casefold()
    if risk in {"high", "approval-gated", "approval_required"}:
        return "Review is required before the requested approval-gated action continues."
    if item.bucket == "Ready to Review":
        return "Review-only work stays local until Nick approves a concrete next step."
    return "Local or read-only review with no live mutation in the executive action."


def _strip_concern_prefixes(value: str) -> str:
    text = " ".join(str(value or "").split()).strip()
    changed = True
    while changed:
        changed = False
        folded = text.casefold()
        for prefix in CONCERN_TITLE_PREFIXES:
            if folded.startswith(prefix):
                text = text[len(prefix):].strip()
                changed = True
                break
    return text


def _strip_concern_status_suffixes(value: str) -> str:
    text = str(value or "").strip()
    changed = True
    while changed:
        changed = False
        stripped = text.strip()
        for pattern in (
            r"\s*\((?:paused)\)\s*$",
            r"(?:\s+|[-_:])last_run_failed\s*$",
            r"(?:\s+|[-_:])delivery_error\s*$",
        ):
            updated = re.sub(pattern, "", stripped, flags=re.I).strip(" -_:")
            if updated != stripped:
                text = updated
                changed = True
                break
    return text.strip()


def _normalize_concern_text(value: str) -> str:
    stripped = _strip_concern_status_suffixes(_strip_concern_prefixes(value))
    stripped = re.sub(r"\bphase\s+a\s+mvp\b", "phase a mvp", stripped, flags=re.I)
    return " ".join(stripped.split()).strip()


def _concern_haystack(value: str) -> str:
    normalized = _normalize_concern_text(value).casefold()
    normalized = re.sub(r"[/_-]+", " ", normalized)
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
    return " ".join(normalized.split())


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "unknown-concern"


def _common_concern_key(text: str) -> str | None:
    haystack = _concern_haystack(text)
    if "kvs" in haystack and "checkout" in haystack and any(term in haystack for term in ("friction", "cart", "payment", "conversion")):
        return "kvs_checkout_friction"
    if "google" in haystack and any(term in haystack for term in ("workspace", "trust store", "tls", "ecdsa", "certificate")):
        return "google_workspace_tls_trust"
    if "kvs" in haystack and "oauth" in haystack and any(term in haystack for term in ("commerce brain", "google", "hardcoded", "credential")):
        return "kvs_commerce_oauth"
    if "dispatch" in haystack and "preview" in haystack and any(term in haystack for term in ("kanban", "receipt", "run gate", "run flow", "phase a mvp")):
        return "kanban_dispatch_preview"
    if "desktop" in haystack and "gateway" in haystack and "watchdog" in haystack:
        return "desktop_gateway_watchdog"
    if "remote health watchdog" in haystack:
        return "desktop_gateway_watchdog"
    if "finance manager" in haystack and any(term in haystack for term in ("daily", "weekly", "monthly", "quarterly", "cron")):
        return "finance_manager_cron"
    if "hermes" in haystack and "finance" in haystack and "cron" in haystack:
        return "finance_manager_cron"
    if "hermes" in haystack and "runtime" in haystack and any(term in haystack for term in ("source", "repair", "reconcile", "recover", "python")):
        return "hermes_runtime_source_repair"
    if "hermes" in haystack and "intelligence" in haystack and "sentinel" in haystack:
        return "hermes_intelligence_sentinel"
    return None


def concern_key_for_item(item: NickInboxItem) -> str:
    """Return the deterministic semantic key used by executive view clustering."""

    text = _text(
        item.title,
        item.why_it_matters,
        item.hermes_already_did,
        item.nick_needs_to_do,
        item.suggested_action,
        item.linked_task_id,
    )
    common = _common_concern_key(text)
    if common:
        return common
    if item.linked_task_id:
        return _slug(str(item.linked_task_id))
    return _slug(_normalize_concern_text(item.title))


def _is_p0(item: NickInboxItem) -> bool:
    return str(item.priority_tier or "").startswith("P0")


def _risk_label(item: NickInboxItem) -> str:
    return str(item.user_visible_risk or item.risk_level or "").casefold()


def _high_stakes_text(item: NickInboxItem) -> str:
    return _text(
        item.title,
        item.why_it_matters,
        item.hermes_already_did,
        item.nick_needs_to_do,
        item.suggested_action,
        item.constraints,
        item.safety_notes,
        item.linked_task_id,
    )


def _is_high_stakes_item(item: NickInboxItem) -> bool:
    return _contains_any(
        _high_stakes_text(item),
        (
            "kvs",
            "oauth",
            "secret",
            "credential",
            "production",
            "prod",
            "runtime",
            "config",
            "cron",
            "mcp",
            "service",
            "customer",
            "payment",
            "legal",
            "device",
            "physical",
        ),
    )


def _has_explicit_medium_risk_reason(item: NickInboxItem) -> bool:
    reason = str(item.risk_reason or "").casefold()
    return _contains_any(reason, EXPLICIT_MEDIUM_RISK_REASON_TERMS)


def _is_bad_nick_action(value: object) -> bool:
    action = " ".join(str(value or "").casefold().split()).strip(" .:-")
    if not action:
        return True
    if _is_guardrail_line(action):
        return True
    for phrase in BANNED_NICK_ACTION_PHRASES:
        if action == phrase or (len(action.split()) <= 6 and phrase in action):
            return True
    return False


def _allowed_link_roots() -> tuple[Path, ...]:
    """Allowed roots in both literal and symlink-resolved form.

    Candidate paths are resolved before comparison, so a root that is itself a
    symlink (e.g. ~/HermesProjects -> /Volumes/HERMES DATA/...) must be
    compared by its target too, or every link under it reads as unavailable.
    """
    roots: list[Path] = []
    for root in ALLOWED_EXECUTIVE_LINK_ROOTS:
        roots.append(root)
        try:
            real = root.resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        if real != root:
            roots.append(real)
    return tuple(roots)


def _link_status_for_path(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("/opt/data") or text == LEGACY_PATH_REDACTION:
        return "legacy_unavailable"
    try:
        path = Path(text).expanduser()
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return "legacy_unavailable"
    if not path.exists():
        return "legacy_unavailable"
    for root in _allowed_link_roots():
        try:
            resolved.relative_to(root)
            return "available"
        except ValueError:
            continue
    return "legacy_unavailable"


def _combined_link_status(*values: object) -> str | None:
    statuses = [_link_status_for_path(value) for value in values if value]
    if not statuses:
        return None
    if any(status == "legacy_unavailable" for status in statuses):
        return "legacy_unavailable"
    return "available"


def _suppress_unavailable_links(item: NickInboxItem) -> None:
    statuses: list[str] = []
    for attr in ("linked_workspace_path", "linked_log_path"):
        value = getattr(item, attr)
        status = _link_status_for_path(value)
        if status is None:
            continue
        statuses.append(status)
        if status != "available":
            setattr(item, attr, None)
    if statuses:
        item.link_status = "legacy_unavailable" if any(status != "available" for status in statuses) else "available"


def nick_time_estimate_label(item: NickInboxItem) -> str:
    text = _text(
        item.title,
        item.why_it_matters,
        item.nick_needs_to_do,
        item.suggested_action,
        item.risk_reason,
        item.priority_tier,
        item.safety_notes,
    )
    if item.bucket == "Optional Cleanup" or "paused cron" in text:
        return "2-5 minutes"
    if _contains_any_term(text, ("missing credential", "provide credential", "api key", "account login", "oauth login")):
        return "10-20 minutes"
    if _contains_any_term(text, ("product direction", "business direction", "choose direction", "strategy decision")):
        return "10-15 minutes"
    if _contains_any_unnegated_term(text, ("production", "kvs", "customer", "legal", "payment", "tax", "compliance")) and not (
        _contains_any_term(text, LOCAL_SCOPE_TERMS) and "no production" in text
    ):
        return "15-30 minutes"
    if _contains_any_term(text, ("prototype", "static report", "report", "proposal", "ready for review")):
        return "5-10 minutes"
    if _contains_any_term(text, ("local", "worktree", "approval gate", "approval-gate", "run gate", "preview")):
        return "2-5 minutes"
    minutes = max(1, int(item.estimated_nick_minutes or 5))
    if minutes <= 5:
        return "about 5 minutes"
    return f"about {minutes} minutes"


def _nick_minutes_for_text(text: str, *, bucket: str, action: str | None = None) -> int:
    item = NickInboxItem(
        bucket=bucket,
        title=text[:120] or "Nick action",
        why_it_matters="",
        suggested_action=action or "",
        nick_needs_to_do=action,
        lane=AutonomyLane.APPROVAL_CARD,
    )
    label = nick_time_estimate_label(item)
    return {
        "2-5 minutes": 3,
        "5-10 minutes": 8,
        "10-15 minutes": 12,
        "10-20 minutes": 15,
        "15-30 minutes": 20,
    }.get(label, 5)


def _human_highest_roi_reason(item: NickInboxItem) -> str:
    goal = _goal_text(item.title)
    estimate = nick_time_estimate_label(item)
    if item.bucket == "Needs Nick":
        return f"This is the next concrete approval or decision needed to unblock {goal}. It asks for {estimate} from Nick and unlocks the next testable step."
    if str(item.priority_tier or "").startswith("P1"):
        return f"{goal} touches a high-impact security, revenue, compliance, or customer path, and the next action is clear."
    if item.bucket == "Blocked":
        return f"{goal} is stopped until Nick chooses the retry, defer, or retire path, which prevents blind retries."
    if item.bucket == "Ready to Review":
        return f"{goal} is ready for review and can move forward after a short keep, revise, or defer decision."
    if item.bucket == "Safe to Continue Autonomously":
        return f"Hermes can continue {goal} without Nick or high-risk approval gates."
    return f"{goal} is the most useful visible item to handle next."


def _lines(value: object) -> list[str]:
    if value is None:
        return []
    raw_lines = str(value).splitlines()
    cleaned: list[str] = []
    for line in raw_lines:
        stripped = line.strip()
        stripped = re.sub(r"^[-*]\s*", "", stripped).strip()
        if stripped:
            cleaned.append(stripped)
    return cleaned


def _is_guardrail_line(line: str) -> bool:
    text = line.casefold().strip()
    if not text:
        return False
    if text.startswith(("do not ", "don't ", "no live ", "no production ", "read-only ", "use read-only ", "follow safety ")):
        return True
    if text.startswith("only proceed") or text.startswith("stay inside"):
        return True
    if "source-of-truth" in text or "source of truth" in text:
        return True
    if "production/runtime/secret" in text:
        return True
    if text.startswith("approve any ") and "separately" in text:
        return True
    return False


def _looks_like_human_action(line: str) -> bool:
    text = line.casefold().strip()
    return bool(text) and not _is_guardrail_line(line) and text.startswith(_HUMAN_ACTION_VERBS)


def _split_decision_and_constraints(value: object) -> tuple[str | None, str | None]:
    concrete: list[str] = []
    constraints: list[str] = []
    for line in _lines(value):
        if _looks_like_human_action(line):
            concrete.append(line)
        else:
            constraints.append(line)
    return ("; ".join(concrete) if concrete else None, "\n".join(f"- {line}" for line in constraints) if constraints else None)


def _goal_text(title: str | None, goal: str | None = None) -> str:
    raw = str(goal or title or "this item")
    return _normalize_concern_text(raw) or "this item"


def _task_id_from_packet(packet: AutonomyPacket) -> str | None:
    for value in (packet.known_facts, packet.source_doc_list):
        match = re.search(r"task_id=([^\s,;]+)", str(value or ""))
        if match:
            return match.group(1)
    return None


def bucket_for_lane(lane: AutonomyLane | str, *, blocked: bool = False) -> str:
    lane_value = enum_value(lane)
    if lane_value == AutonomyLane.ASK_NICK.value:
        return "Needs Nick"
    if blocked or lane_value == AutonomyLane.BLOCKED.value:
        return "Blocked"
    if lane_value == AutonomyLane.APPROVAL_CARD.value:
        return "Ready to Review"
    return "Safe to Continue Autonomously"


def _risk_profile(text: str, lane: AutonomyLane | str, *, blocked: bool = False, failures: int = 0) -> tuple[str, str, str]:
    lane_value = enum_value(lane)
    sensitive = _contains_any_term(text, _SENSITIVE_RISK_TERMS)
    approval_required = _contains_any_term(text, _APPROVAL_RISK_TERMS)
    planning_only = _contains_any_term(text, _PLANNING_TERMS)
    local_scope = _contains_any_term(text, LOCAL_SCOPE_TERMS)
    affirmative_sensitive = _contains_any_unnegated_term(
        text,
        (
            "secret",
            "token",
            "credential",
            "password",
            "oauth",
            "api key",
            "private key",
            "client_secret",
            "customer",
            "staff",
            "payment",
            "money",
            "legal",
            "tax",
            "compliance",
            "payroll",
            "hr",
            "physical",
            "device",
            "rachio",
            "sprinkler",
            "home assistant",
        ),
    )
    affirmative_approval = _contains_any_unnegated_term(text, _APPROVAL_RISK_TERMS)
    mutation_or_live = _contains_any_term(
        text,
        (
            "mutate",
            "write",
            "change",
            "deploy",
            "restart",
            "reload",
            "migration",
            "production remediation",
            "send",
            "charge",
        ),
    )
    if local_scope and not blocked and failures < 2 and not affirmative_sensitive and not affirmative_approval:
        return ("moderate" if lane_value in {AutonomyLane.ASK_NICK.value, AutonomyLane.APPROVAL_CARD.value} else "low", "local_approval_gate", LOCAL_SCOPE_RISK_REASON)
    if (
        planning_only
        and not mutation_or_live
        and not blocked
        and failures < 2
        and lane_value not in {AutonomyLane.ASK_NICK.value, AutonomyLane.APPROVAL_CARD.value, AutonomyLane.BLOCKED.value}
    ):
        categories: list[str] = []
        if _contains_any_term(text, ("secret", "token", "credential", "password", "oauth", "api key", "private key", "client_secret")):
            categories.append("credential or OAuth handling")
        if _contains_term(text, "customer"):
            categories.append("customer data")
        if _contains_term(text, "staff"):
            categories.append("staff data")
        if _contains_any_term(text, ("payment", "money")):
            categories.append("payment data")
        if _contains_term(text, "payroll"):
            categories.append("payroll data")
        if _contains_term(text, "legal"):
            categories.append("legal data")
        if _contains_term(text, "tax"):
            categories.append("tax data")
        if _contains_term(text, "compliance"):
            categories.append("compliance data")
        if _contains_term(text, "hr"):
            categories.append("HR data")
        if _contains_any_term(text, ("physical", "device", "rachio", "sprinkler", "home assistant")):
            categories.append("physical-world device control")
        if _contains_term(text, "runtime"):
            categories.append("runtime work")
        if _contains_term(text, "config"):
            categories.append("config work")
        if _contains_term(text, "cron"):
            categories.append("cron work")
        if _contains_term(text, "mcp"):
            categories.append("MCP work")
        if _contains_term(text, "service restart"):
            categories.append("service restart work")
        category_text = f" for {', '.join(categories)}" if categories else ""
        return (
            "moderate" if sensitive or approval_required else "low",
            "read_only_review",
            f"Read-only planning, specification, local test, or review work{category_text} is limited because it does not request a live mutation.",
        )
    if sensitive:
        categories: list[str] = []
        if _contains_any_term(text, ("secret", "token", "credential", "password", "oauth", "api key", "private key", "client_secret")):
            categories.append("credential or OAuth material")
        if _contains_term(text, "customer"):
            categories.append("customer data")
        if _contains_term(text, "staff"):
            categories.append("staff data")
        if _contains_any_term(text, ("payment", "money")):
            categories.append("payment data")
        if _contains_term(text, "payroll"):
            categories.append("payroll data")
        if _contains_term(text, "legal"):
            categories.append("legal data")
        if _contains_term(text, "tax"):
            categories.append("tax data")
        if _contains_term(text, "compliance"):
            categories.append("compliance data")
        if _contains_term(text, "hr"):
            categories.append("HR data")
        if _contains_any_term(text, ("physical", "device", "rachio", "sprinkler", "home assistant")):
            categories.append("physical-world device control")
        category_text = ", ".join(categories) if categories else "sensitive material"
        category_text = category_text[:1].upper() + category_text[1:]
        return (
            "high",
            "nick_required",
            f"{category_text} requires Nick-visible handling before any live change.",
        )
    if approval_required:
        categories = []
        if _contains_term(text, "kvs"):
            categories.append("KVS")
        if _contains_any_term(text, ("pos", "lightspeed")):
            categories.append("POS")
        if _contains_any_term(text, ("production", "prod")):
            categories.append("production")
        if _contains_term(text, "runtime"):
            categories.append("runtime")
        if _contains_term(text, "config"):
            categories.append("config")
        if _contains_term(text, "cron"):
            categories.append("cron")
        if _contains_term(text, "mcp"):
            categories.append("MCP")
        if _contains_term(text, "service restart"):
            categories.append("service restart")
        if _contains_term(text, "database"):
            categories.append("database")
        if _contains_term(text, "migration"):
            categories.append("migration")
        category_text = ", ".join(categories) if categories else "live system"
        category_text = category_text[:1].upper() + category_text[1:]
        return (
            "approval-gated",
            "approval_required",
            f"{category_text} work needs approval before mutation.",
        )
    if blocked or lane_value == AutonomyLane.BLOCKED.value or failures >= 3:
        return ("high", "blocked", "A blocked or repeatedly failing item needs review before another retry.")
    if lane_value in {AutonomyLane.ASK_NICK.value, AutonomyLane.APPROVAL_CARD.value} or failures >= 2:
        return ("approval-gated", "approval_required", "Human review is required before Hermes changes plan or executes.")
    if planning_only or should_research_first(text):
        return ("moderate", "read_only_review", "Planning, research, or read-only review has limited direct blast radius.")
    return ("low", "read_only", "Local or read-only work with no sensitive mutation detected.")


def _priority_profile(text: str, *, bucket: str, lane: AutonomyLane | str, blocked: bool = False, failures: int = 0) -> tuple[str, str]:
    lane_value = enum_value(lane)
    credential_gate = _contains_any(
        text,
        (
            "missing credential",
            "missing api key",
            "provide credential",
            "provide api key",
            "credential blocker",
            "secret blocker",
            "oauth blocker",
        ),
    )
    explicit_approval_gate = _contains_any(
        text,
        (
            "approval required",
            "explicit approval",
            "approval gate",
            "human approval gate",
            "nick approval",
            "blocked approval gate",
        ),
    )
    if bucket == "Needs Nick" and (blocked or failures >= 2 or credential_gate or explicit_approval_gate):
        if credential_gate:
            reason = "Nick needs to provide, skip, or approve credential handling before this work can continue."
        elif blocked or failures >= 2:
            reason = "This blocked or repeatedly failing item needs Nick to choose unblock, defer, or retire before another retry."
        else:
            reason = "This approval gate needs Nick's decision before Hermes changes runtime, task, or implementation state."
        return ("P0 Nick blocker / missing credential / explicit approval needed", reason)
    planning_or_research = _contains_any(text, _PLANNING_TERMS) or should_research_first(text)
    if planning_or_research and not _contains_any(text, _SENSITIVE_RISK_TERMS):
        if _contains_any(text, ("mvp", "prototype", "mobile", "desktop", "webui", "ship")):
            return ("P3 app close-to-shipping / prototype review", "This is planning or review work for a prototype or near-shipping app surface.")
        return ("P2 Hermes reliability / autonomy unblocker", "This is research, planning, or read-only review that unblocks Hermes work without a live mutation.")
    if _contains_any(text, ("kvs", "security", "secret", "oauth", "credential", "revenue", "customer", "staff", "payment", "legal", "compliance")):
        return ("P1 KVS/security/revenue/compliance/customer-impact", "This touches KVS, security, revenue, compliance, or customer-impacting work.")
    if _contains_any(text, ("hermes", "autonomy", "gateway", "runtime", "command center", "reliability", "unblock", "blocked", "failure")):
        return ("P2 Hermes reliability / autonomy unblocker", "This affects Hermes reliability or unblocks autonomy work.")
    if _contains_any(text, ("mvp", "prototype", "review", "mobile", "desktop", "webui", "close-to-shipping", "ship")):
        return ("P3 app close-to-shipping / prototype review", "This is app or prototype work near review/shipping.")
    if _contains_any(text, ("cron", "hygiene", "watcher", "background", "digest", "weekly", "daily")):
        return ("P4 cron hygiene / background maintenance", "This is cron hygiene or background maintenance.")
    return ("P5 passive research / nice-to-have", "This is passive research or a nice-to-have cleanup.")


def _tier_rank(tier: str) -> int:
    return _TIER_RANK.get(str(tier or "P5")[:2], 5)


def _stable_fraction(value: str) -> float:
    digest = hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def _explicit_priority_value(source: dict[str, Any] | None) -> float:
    if not source:
        return 0.0
    for key in ("priority", "rank", "importance"):
        value = source.get(key)
        if value is None:
            continue
        if isinstance(value, (int, float)):
            return max(0.0, min(float(value), 10.0))
        text = str(value).casefold()
        if text in {"urgent", "critical", "high", "p0"}:
            return 5.0
        if text in {"medium", "normal", "p1"}:
            return 2.0
        if text in {"low", "p2", "p3"}:
            return 0.5
    return 0.0


def _freshness_value(source: dict[str, Any] | None) -> float:
    if not source:
        return 0.0
    value = source.get("created_at") or source.get("updated_at") or source.get("last_run_at")
    if isinstance(value, (int, float)):
        return min(max(float(value), 0.0), 4_000_000_000.0) / 4_000_000_000.0
    return 0.0


def _score_for_text(
    text: str,
    failures: int = 0,
    blocked: bool = False,
    *,
    nick_minutes: int = 3,
    identity: str = "",
    source: dict[str, Any] | None = None,
) -> tuple[int, int, int, int, float, float, int, float]:
    sensitive = _contains_any(text, _SENSITIVE_RISK_TERMS)
    high_impact = sensitive or _contains_any(text, _HIGH_IMPACT_TERMS)
    impact = 5 if sensitive else 4 if high_impact else 3
    urgency = 5 if sensitive or failures >= 3 else 4 if blocked or failures >= 2 else 3
    leverage = 5 if _contains_any(text, ("unblock", "kvs", "oauth", "credential", "gateway", "runtime", "kanban", "dispatch")) else 4 if "cron" in text else 3
    confidence = 4 if sensitive else 3
    effort_hours = 0.25 if failures or blocked or sensitive else 0.5
    risk_multiplier = 1.25 if sensitive else 1.5 if blocked or failures >= 2 else 1.1
    nick_dependency = 1 if sensitive or blocked else 2
    base = compute_roi_score(impact, urgency, leverage, confidence, effort_hours, risk_multiplier, nick_dependency)
    unblock_count = text.count("unblock") + text.count("blocked")
    project_importance = 2.0 if _contains_any(text, ("kvs", "customer", "revenue", "security", "oauth", "production")) else 1.0 if _contains_any(text, ("hermes", "autonomy", "runtime")) else 0.0
    nick_time_bonus = max(0.0, 15.0 - float(nick_minutes)) / 10.0
    deterministic_bonus = (
        _explicit_priority_value(source)
        + failures * 2.0
        + unblock_count * 1.5
        + project_importance
        + nick_time_bonus
        + _freshness_value(source)
        + _stable_fraction(identity or text)
    )
    roi = round(base + deterministic_bonus, 4)
    return impact, urgency, leverage, confidence, effort_hours, risk_multiplier, nick_dependency, roi


def _action_for_packet(packet: AutonomyPacket, *, bucket: str, risk_level: str, blocked: bool) -> tuple[str | None, str | None]:
    explicit, constraints = _split_decision_and_constraints(packet.nick_decision_needed)
    if explicit:
        return explicit, constraints
    packet_type = enum_value(packet.packet_type)
    goal = _goal_text(packet.title, packet.goal)
    text = _text(packet.title, packet.goal, packet.summary, packet.known_facts, packet.nick_decision_needed)
    if packet_type == PacketType.FAILURE_REFLECTION.value:
        if blocked:
            return f"Review the blocker and choose unblock, defer, or retire: {goal}", constraints
        return f"Approve the changed retry plan, request revisions, or defer: {goal}", constraints
    if bucket == "Needs Nick":
        if _contains_any(text, ("missing credential", "missing api key", "provide credential", "provide api key")):
            return f"Provide the missing API credential or confirm Hermes should skip: {goal}", constraints
        if risk_level in {"high", "approval-gated"}:
            return f"Approve isolated worktree continuation, request revisions, or defer: {goal}", constraints
        return f"Confirm this task is still wanted or defer it: {goal}", constraints
    if bucket == "Ready to Review":
        return f"Review the proposal and choose keep, revise, or defer: {goal}", constraints
    return None, constraints


def _finalize_item(
    item: NickInboxItem,
    *,
    text: str,
    failures: int = 0,
    blocked: bool = False,
    source: dict[str, Any] | None = None,
    identity: str | None = None,
) -> NickInboxItem:
    risk, gate, reason = _risk_profile(text, item.lane, blocked=blocked, failures=failures)
    if item.bucket == "Safe to Continue Autonomously" and risk in {"high", "approval-gated"}:
        item.bucket = "Ready to Review"
    if item.bucket == "Needs Nick" and (not _looks_like_human_action(item.nick_needs_to_do or "") or _is_bad_nick_action(item.nick_needs_to_do)):
        item.bucket = "Ready to Review"
    tier, priority_reason = _priority_profile(text, bucket=item.bucket, lane=item.lane, blocked=blocked, failures=failures)
    (
        item.impact,
        item.urgency,
        item.leverage,
        item.confidence,
        item.effort_hours,
        item.risk_multiplier,
        item.nick_dependency,
        item.roi_score,
    ) = _score_for_text(
        text,
        failures,
        blocked,
        nick_minutes=item.estimated_nick_minutes,
        identity=identity or item.linked_task_id or item.title,
        source=source,
    )
    item.risk_level = risk
    item.user_visible_risk = risk
    item.internal_safety_gate = gate
    item.risk_reason = reason
    item.priority_tier = tier
    item.priority_reason = priority_reason
    item.highest_roi_reason = _human_highest_roi_reason(item)
    item.concern_key = concern_key_for_item(item)
    return item


def item_from_packet(packet: AutonomyPacket) -> NickInboxItem:
    packet_type = enum_value(packet.packet_type)
    blocked = packet.status == "blocked" or enum_value(packet.lane) == AutonomyLane.BLOCKED.value
    text = _text(packet.title, packet.summary, packet.goal, packet.known_facts, packet.nick_decision_needed)
    failures = 3 if blocked else 2 if packet_type == PacketType.FAILURE_REFLECTION.value else 0
    risk, _, _ = _risk_profile(text, packet.lane, blocked=blocked, failures=failures)
    bucket = bucket_for_lane(packet.lane, blocked=blocked)
    if packet_type == PacketType.RESEARCH_FIRST.value:
        why = "This needs current sources before implementation or recommendation."
        suggested = "review research packet"
    elif packet_type == PacketType.DEEP_REASONING.value:
        why = "A rule-based escalation fired before Hermes continues through uncertainty or risk."
        suggested = "review reasoning packet"
    else:
        why = "Repeated similar failures must be reflected on before retrying."
        suggested = "approve changed plan" if not blocked else "choose retry plan, defer, or retire"
    nick_action, constraints = _action_for_packet(packet, bucket=bucket, risk_level=risk, blocked=blocked)
    estimated_minutes = _nick_minutes_for_text(text, bucket=bucket, action=nick_action) if not blocked else 5
    item = NickInboxItem(
        bucket=bucket,
        title=redact_text(packet.title) or packet.title,
        why_it_matters=why,
        hermes_already_did=redact_text(packet.summary),
        nick_needs_to_do=redact_text(nick_action),
        constraints=redact_text(constraints),
        safety_notes=redact_text(constraints),
        estimated_nick_minutes=estimated_minutes,
        risk_level=risk,
        suggested_action=suggested,
        lane=packet.lane,
        status="open",
        linked_packet_id=packet.id,
        linked_task_id=_task_id_from_packet(packet),
        linked_workspace_path=packet.workspace_path,
    )
    return _finalize_item(item, text=text, failures=failures, blocked=blocked, identity=item.linked_task_id or item.title)


def item_from_blocked_task(task: dict) -> NickInboxItem:
    failures = int(task.get("consecutive_failures") or 0)
    title = redact_text(task.get("title") or task.get("id") or "Blocked Kanban task") or "Blocked Kanban task"
    body = redact_text(task.get("last_failure_error") or task.get("result"))
    text = _text(title, body, task.get("body"), task.get("block_kind"))
    approvalish = any(term in text for term in ("approval", "nick")) or _contains_any(text, _SENSITIVE_RISK_TERMS) or _contains_any(text, _APPROVAL_RISK_TERMS)
    lane = AutonomyLane.ASK_NICK if approvalish else AutonomyLane.BLOCKED
    bucket = bucket_for_lane(lane, blocked=not approvalish)
    if failures >= 2:
        why = "This task has repeated failures and needs reflection or review before any retry."
        action = f"Approve the changed retry plan, request revisions, or retire: {title}"
        suggested = "approve changed plan before retry"
    else:
        why = "This task is blocked and should not silently retry."
        action = f"Choose unblock, defer, or retire: {title}" if approvalish else f"Review the blocker and choose retry plan, defer, or retire: {title}"
        suggested = "decide unblock, defer, or retire" if approvalish else "choose retry plan, defer, or retire"
    _, constraints = _split_decision_and_constraints(task.get("block_kind"))
    estimated_minutes = _nick_minutes_for_text(text, bucket=bucket, action=action)
    item = NickInboxItem(
        bucket=bucket,
        title=title,
        why_it_matters=why,
        hermes_already_did=body or redact_text(task.get("block_kind")) or "Blocked status was present in the read-only Kanban snapshot.",
        nick_needs_to_do=redact_text(action),
        constraints=redact_text(constraints),
        safety_notes=redact_text(constraints),
        estimated_nick_minutes=estimated_minutes,
        risk_level="high",
        suggested_action=suggested,
        lane=lane,
        linked_task_id=task.get("id"),
        linked_workspace_path=redact_text(task.get("workspace_path")),
    )
    finalized = _finalize_item(item, text=text, failures=failures, blocked=True, source=task, identity=str(task.get("id") or title))
    if approvalish:
        finalized.internal_safety_gate = "blocked_requires_nick"
    return finalized


def _job_instruction(job: JobHealth) -> tuple[str | None, str, str, str]:
    if job.hygiene_status == "paused":
        return (
            None,
            "record paused cron as optional cleanup",
            "Paused cron jobs may be intentional; no autonomous resume/retire action is assumed.",
            "Optional Cleanup",
        )
    if job.hygiene_status == "delivery_error" and config_delivery_reason(job.last_delivery_error):
        return (
            "Decide whether to restore the delivery platform, retarget this job, or retire it.",
            "draft cron hygiene proposal",
            "Delivery is misconfigured; Hermes can draft a proposal but must not mutate cron or platform config without approval.",
            "Ready to Review",
        )
    if job.hygiene_status == "delivery_error":
        return (
            "Review Hermes' cron hygiene proposal; approval is required before any cron mutation.",
            "draft cron hygiene proposal",
            "Delivery route is broken; Hermes can draft a proposal but must not mutate cron without approval.",
            "Ready to Review",
        )
    if job.hygiene_status == "last_run_failed" and job.failure_streak >= REPEATED_FAILURE_STREAK:
        return (
            "Decide whether to repair, pause, or retire this job; its recent runs all failed.",
            "review cron hygiene card",
            "Repeated cron failures; repair, pause, or retirement needs review before any cron mutation.",
            "Ready to Review",
        )
    if job.hygiene_status == "last_run_failed":
        return (
            "Review the last cron failure and choose keep paused, revise, or defer repair.",
            "review cron hygiene card",
            "Last cron run failed; repair needs review before any cron mutation.",
            "Ready to Review",
        )
    return (
        "Review cron hygiene status.",
        "review cron hygiene status",
        "Cron hygiene needs review before any change.",
        "Ready to Review",
    )


# Phrases the snapshot's acceptance checks reject anywhere in its output, on
# top of the top-card copy rules.  An error quoting one is left off the card.
_ACCEPTANCE_BANNED_PHRASES = ("raw status", "process text", "machine health detail", "/opt/data")


def _card_safe_error(error: str | None) -> str | None:
    if not error or _has_banned_top_card_copy(error):
        return None
    if _contains_any(error.casefold(), _ACCEPTANCE_BANNED_PHRASES):
        return None
    return error


def item_from_job_health(job: JobHealth) -> NickInboxItem | None:
    if job.hygiene_status == "healthy":
        return None
    text = _text(job.name, job.hygiene_status, job.sensitivity, job.notes, job.last_delivery_error)
    nick_action, suggested, safety_note, bucket = _job_instruction(job)
    lane = job.lane or AutonomyLane.APPROVAL_CARD
    if bucket != "Safe to Continue Autonomously" and enum_value(lane) == AutonomyLane.AUTO_CONTINUE.value:
        lane = AutonomyLane.APPROVAL_CARD if bucket == "Ready to Review" else AutonomyLane.AUTO_CONTINUE
    repeated = job.hygiene_status == "last_run_failed" and job.failure_streak >= REPEATED_FAILURE_STREAK
    delivery_reason = config_delivery_reason(job.last_delivery_error) if job.hygiene_status == "delivery_error" else None
    if repeated:
        why = f"This job failed its last {job.failure_streak} runs in a row, so it is not doing its work."
    elif delivery_reason:
        why = (
            f"Every run drops this job's output: {redact_text(delivery_reason)}. "
            "That lasts until the platform is set up again or the job gets a new target."
        )
    else:
        why = "Cron failures can create stale or noisy autonomy signals."
    item = NickInboxItem(
        bucket=bucket,
        title=redact_text(f"Cron hygiene: {job.name}") or "Cron hygiene",
        why_it_matters=why,
        hermes_already_did=redact_text(job.notes),
        nick_needs_to_do=redact_text(nick_action),
        estimated_nick_minutes=3 if bucket == "Optional Cleanup" else 8,
        risk_level="low",
        suggested_action=suggested,
        lane=lane,
        constraints="Approval required before cron mutation." if bucket == "Ready to Review" else None,
        safety_notes=safety_note,
        linked_task_id=f"cron:{job.job_id}",
    )
    # Rank by the scheduler's real consecutive-failure count, capped at 3 like
    # failure-reflection packets: a job that failed for months should rise
    # above one-off blips, not swamp every other card.  A misconfigured
    # delivery fails on every run, so it ranks like a repeated failure.
    if job.hygiene_status == "last_run_failed":
        failures = min(max(job.failure_streak, 1), REPEATED_FAILURE_STREAK)
    elif job.hygiene_status == "delivery_error":
        failures = REPEATED_FAILURE_STREAK if delivery_reason else 1
    else:
        failures = 0
    item = _finalize_item(
        item,
        text=text,
        failures=failures,
        blocked=False,
        source={"last_run_at": job.last_run_at},
        identity=f"cron:{job.job_id}:{job.name}",
    )
    # Quote the failure after scoring and clustering, so arbitrary error text
    # cannot move the card's rank or fold it into an unrelated concern.
    error = _card_safe_error(job.last_error) if job.hygiene_status == "last_run_failed" else None
    if error:
        item.why_it_matters = f"{item.why_it_matters} Last error: {error}"
    return item


# Job names listed on a combined delivery card before it says "and N more".
_DELIVERY_GROUP_NAME_LIMIT = 8


def _config_delivery_groups(jobs: Iterable[JobHealth]) -> dict[str, list[JobHealth]]:
    """Group jobs whose delivery fails for the same configuration reason.

    Only groups of two or more: one disabled platform behind several jobs is
    one decision for Nick, not one card per job.
    """
    groups: dict[str, list[JobHealth]] = {}
    for job in jobs:
        if job.hygiene_status != "delivery_error":
            continue
        reason = config_delivery_reason(job.last_delivery_error)
        if reason:
            groups.setdefault(reason, []).append(job)
    return {reason: members for reason, members in groups.items() if len(members) >= 2}


def item_from_config_delivery_group(reason: str, jobs: list[JobHealth]) -> NickInboxItem:
    members = sorted(jobs, key=lambda job: (job.name.casefold(), job.job_id))
    count = len(members)
    safe_reason = redact_text(reason) or "delivery is misconfigured"
    names = [redact_text(job.name) or job.job_id for job in members]
    listed = ", ".join(names[:_DELIVERY_GROUP_NAME_LIMIT])
    if count > _DELIVERY_GROUP_NAME_LIMIT:
        listed += f", and {count - _DELIVERY_GROUP_NAME_LIMIT} more"
    item = NickInboxItem(
        bucket="Ready to Review",
        title=f"Cron hygiene: {count} jobs cannot deliver their output ({safe_reason})",
        why_it_matters=(
            f"Every run of these {count} jobs drops its output: {safe_reason}. "
            "That lasts until the platform is set up again or the jobs get a new target."
        ),
        hermes_already_did=f"Found {count} enabled cron jobs whose delivery fails for the same configuration reason: {listed}.",
        nick_needs_to_do="Decide whether to restore the delivery platform, retarget these jobs, or retire them.",
        estimated_nick_minutes=10,
        risk_level="low",
        suggested_action="draft cron hygiene proposal",
        lane=AutonomyLane.APPROVAL_CARD,
        constraints="Approval required before cron mutation.",
        safety_notes="Delivery is misconfigured; Hermes can draft a proposal but must not mutate cron or platform config without approval.",
        linked_task_id=f"cron-delivery:{_slug(reason)[:60]}",
    )
    text = _text(*(job.name for job in members), *(job.sensitivity for job in members), "delivery_error", reason)
    latest_run = max(
        (job.last_run_at for job in members if isinstance(job.last_run_at, (int, float))),
        default=None,
    )
    return _finalize_item(
        item,
        text=text,
        failures=REPEATED_FAILURE_STREAK,
        blocked=False,
        source={"last_run_at": latest_run},
        identity=f"cron-delivery:{_slug(reason)}",
    )


def _identity(item: NickInboxItem) -> str:
    if not item.concern_key:
        item.concern_key = concern_key_for_item(item)
    if item.linked_task_id:
        return f"task:{item.linked_task_id}"
    if item.linked_packet_id is not None:
        return f"packet:{item.linked_packet_id}"
    return f"title:{_slug(_normalize_concern_text(item.title))}:{item.bucket}"


def _content_rank(item: NickInboxItem) -> int:
    title = item.title.casefold()
    if title.startswith(("blocked after repeated failures:", "reflection required:")):
        return 0
    elif item.suggested_action in {"decide unblock, defer, or retire", "approve changed plan before retry", "choose retry plan, defer, or retire"}:
        return 0
    elif title.startswith("research first:"):
        return 2
    elif title.startswith("deep reasoning:"):
        return 3
    else:
        return 1


def _sort_key(item: NickInboxItem) -> tuple[int, float, int, str]:
    return (_tier_rank(item.priority_tier), -item.roi_score, _BUCKET_PRECEDENCE.get(item.bucket, 99), item.title.casefold())


def _primary_key(item: NickInboxItem) -> tuple[int, int, int, float, str]:
    return (_BUCKET_PRECEDENCE.get(item.bucket, 99), _tier_rank(item.priority_tier), _content_rank(item), -item.roi_score, item.title.casefold())


def _dedupe_items(items: Iterable[NickInboxItem]) -> list[NickInboxItem]:
    primary: dict[str, NickInboxItem] = {}
    for item in items:
        key = _identity(item)
        existing = primary.get(key)
        if existing is None or _primary_key(item) < _primary_key(existing):
            primary[key] = item
    return sorted(primary.values(), key=_sort_key)


def build_inbox_items(*, blocked_tasks: Iterable[dict] = (), packets: Iterable[AutonomyPacket] = (), job_health: Iterable[JobHealth] = ()) -> list[NickInboxItem]:
    items: list[NickInboxItem] = []
    for task in blocked_tasks:
        items.append(item_from_blocked_task(task))
    for packet in packets:
        items.append(item_from_packet(packet))
    jobs = list(job_health)
    delivery_groups = _config_delivery_groups(jobs)
    grouped = {id(job) for members in delivery_groups.values() for job in members}
    for reason, members in delivery_groups.items():
        items.append(item_from_config_delivery_group(reason, members))
    for job in jobs:
        if id(job) in grouped:
            continue
        item = item_from_job_health(job)
        if item is not None:
            items.append(item)
    return _dedupe_items(items)


def _is_score_machinery_reason(value: object) -> bool:
    text = str(value or "").casefold()
    if not text:
        return True
    return _contains_any(
        text,
        (
            "score",
            "tie-break",
            "tie breaker",
            "stable id",
            "stable title",
            "roi",
            "priority tier",
            "selected by priority",
            "selected by algorithm",
            "algorithm",
            "machinery",
        ),
    )


def _copy_for_executive_view(item: NickInboxItem) -> NickInboxItem:
    copied = replace(item)
    copied.concern_key = copied.concern_key or concern_key_for_item(copied)
    if copied.bucket not in EXECUTIVE_BUCKET_CAPS:
        copied.bucket = "Ready to Review"
    if copied.bucket == "Needs Nick" and (
        not _looks_like_human_action(copied.nick_needs_to_do or "") or _is_bad_nick_action(copied.nick_needs_to_do)
    ):
        copied.bucket = "Ready to Review"
        copied.nick_needs_to_do = None
        copied.suggested_action = "review card and decide next step"
    if copied.bucket == "Safe to Continue Autonomously" and (
        _risk_label(copied) in {"high", "sensitive", "approval-gated", "approval_required"} or _is_high_stakes_item(copied)
    ):
        copied.bucket = "Ready to Review"
        copied.suggested_action = "review safety gate before continuation"
    if copied.suggested_action == "review blocker":
        copied.suggested_action = "choose retry plan, defer, or retire"
    for attr in ("hermes_already_did", "constraints", "safety_notes"):
        value = getattr(copied, attr)
        if value and "not recorded" in str(value).casefold():
            setattr(copied, attr, None)

    title_machine_signal = _has_raw_process_copy(copied.title)
    if title_machine_signal:
        copied.title = "Machine health signal needs review"
    elif _has_banned_top_card_copy(copied.title):
        copied.title = "Autonomy candidate needs review"

    if _has_banned_top_card_copy(copied.why_it_matters):
        copied.why_it_matters = _default_why_it_matters(copied)
    if _has_banned_top_card_copy(copied.hermes_already_did):
        copied.hermes_already_did = _default_already_did(copied, machine_signal=title_machine_signal or _has_raw_process_copy(copied.hermes_already_did))
    if _has_banned_top_card_copy(copied.suggested_action):
        copied.suggested_action = "review card and decide next step"
    if _has_banned_top_card_copy(copied.nick_needs_to_do):
        copied.nick_needs_to_do = None
    if _has_banned_top_card_copy(copied.risk_reason):
        copied.risk_reason = _default_risk_reason(copied)
    for attr in ("constraints", "safety_notes"):
        if _has_banned_top_card_copy(getattr(copied, attr)):
            setattr(copied, attr, None)
    if copied.bucket == "Needs Nick" and (
        not _looks_like_human_action(copied.nick_needs_to_do or "") or _is_bad_nick_action(copied.nick_needs_to_do)
    ):
        copied.bucket = "Ready to Review"
        copied.nick_needs_to_do = None
        copied.suggested_action = "review card and decide next step"
    if not copied.highest_roi_reason or _is_score_machinery_reason(copied.highest_roi_reason):
        copied.highest_roi_reason = _human_highest_roi_reason(copied)
    _suppress_unavailable_links(copied)
    return copied


def _appendix_label(item: NickInboxItem, reason: str) -> str:
    if reason == "same_concern":
        return f"Related subitems for {item.concern_key or concern_key_for_item(item)}"
    if item.bucket == "Needs Nick":
        if _is_p0(item):
            return "Additional P0 Nick-dependent items"
        return "Additional Nick-dependent items"
    return f"Additional {item.bucket} items"


def _group_appendix(entries: list[tuple[str, NickInboxItem]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[NickInboxItem]] = {}
    for label, item in entries:
        grouped.setdefault(label, []).append(item)
    return [
        {
            "label": label,
            "count": len(grouped[label]),
            "items": sorted(grouped[label], key=_sort_key),
        }
        for label in sorted(grouped)
    ]


def _json_item_with_link_metadata(item: NickInboxItem) -> dict[str, Any]:
    payload = to_jsonable(item)
    status = _combined_link_status(item.linked_workspace_path, item.linked_log_path)
    if status is not None:
        payload["link_status"] = status
    if status == "legacy_unavailable":
        payload["path_kind"] = "legacy_opt_data"
        for key in ("linked_workspace_path", "linked_log_path"):
            if str(payload.get(key) or "").startswith("/opt/data"):
                payload[key] = LEGACY_PATH_REDACTION
    return payload


def build_executive_inbox_views(items: Iterable[NickInboxItem], *, strict: bool = True) -> dict[str, Any]:
    """Build EXECUTIVE_VIEW, APPENDIX_VIEW, and RAW_SIGNAL_VIEW from inbox items."""

    raw_items = list(items)
    view_items = [_copy_for_executive_view(item) for item in raw_items]
    clusters: dict[str, list[NickInboxItem]] = {}
    for item in view_items:
        key = item.concern_key or concern_key_for_item(item)
        item.concern_key = key
        clusters.setdefault(key, []).append(item)

    primary_candidates: list[NickInboxItem] = []
    appendix_entries: list[tuple[str, NickInboxItem]] = []
    for key, group in clusters.items():
        ranked = sorted(group, key=_primary_key)
        primary = ranked[0]
        primary.concern_key = key
        primary_candidates.append(primary)
        for subitem in ranked[1:]:
            subitem.concern_key = key
            appendix_entries.append((_appendix_label(subitem, "same_concern"), subitem))

    visible: list[NickInboxItem] = []
    visible_bucket_counts = {bucket: 0 for bucket in EXECUTIVE_BUCKET_ORDER}
    visible_p0_count = 0
    for item in sorted(primary_candidates, key=_sort_key):
        bucket = item.bucket if item.bucket in EXECUTIVE_BUCKET_CAPS else "Ready to Review"
        if len(visible) >= EXECUTIVE_PRIMARY_CARD_LIMIT:
            appendix_entries.append((_appendix_label(item, "executive_cap"), item))
            continue
        if visible_bucket_counts[bucket] >= EXECUTIVE_BUCKET_CAPS[bucket]:
            appendix_entries.append((_appendix_label(item, "bucket_cap"), item))
            continue
        if _is_p0(item) and visible_p0_count >= VISIBLE_P0_LIMIT:
            appendix_entries.append((_appendix_label(item, "p0_cap"), item))
            continue
        item.bucket = bucket
        visible.append(item)
        visible_bucket_counts[bucket] += 1
        if _is_p0(item):
            visible_p0_count += 1

    highest = min(visible, key=_sort_key, default=None)
    if highest is not None:
        highest.highest_roi_reason = _human_highest_roi_reason(highest)

    buckets = {bucket: [] for bucket in EXECUTIVE_BUCKET_ORDER}
    for item in visible:
        buckets[item.bucket].append(item)
    for bucket in buckets:
        buckets[bucket] = sorted(buckets[bucket], key=_sort_key)

    source_bucket_counts = {bucket: 0 for bucket in EXECUTIVE_BUCKET_ORDER}
    for item in view_items:
        if item.bucket in source_bucket_counts:
            source_bucket_counts[item.bucket] += 1

    views = {
        "executive_view": {
            "highest_roi": highest,
            "primary_cards": visible,
            "buckets": buckets,
            "counts": {
                "source_by_bucket": source_bucket_counts,
                "visible_by_bucket": visible_bucket_counts,
                "appendix_count": len(appendix_entries),
                "visible_p0_count": visible_p0_count,
                "primary_card_count": len(visible),
            },
        },
        "appendix_view": {
            "groups": _group_appendix(appendix_entries),
        },
        "raw_signal_view": {
            "format": "json_only",
            "items": [_json_item_with_link_metadata(item) for item in raw_items],
        },
    }
    errors = validate_executive_inbox_contract(views)
    views["validation"] = {"ok": not errors, "errors": errors}
    if strict and errors:
        raise ValueError("Executive inbox contract failed: " + "; ".join(errors))
    return views


def serialize_executive_inbox_views(views: dict[str, Any]) -> dict[str, Any]:
    return to_jsonable(views)


def _as_item_list(value: object) -> list[NickInboxItem | dict[str, Any]]:
    if isinstance(value, list):
        return value
    return []


def _field(item: NickInboxItem | dict[str, Any], name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _item_text_for_validation(item: NickInboxItem | dict[str, Any]) -> str:
    return _text(
        _field(item, "title"),
        _field(item, "why_it_matters"),
        _field(item, "hermes_already_did"),
        _field(item, "nick_needs_to_do"),
        _field(item, "suggested_action"),
        _field(item, "risk_reason"),
        _field(item, "constraints"),
        _field(item, "safety_notes"),
    )


def _is_high_stakes_view_item(item: NickInboxItem | dict[str, Any]) -> bool:
    if isinstance(item, NickInboxItem):
        return _is_high_stakes_item(item)
    return _is_high_stakes_item(
        NickInboxItem(
            bucket=str(_field(item, "bucket", "")),
            title=str(_field(item, "title", "")),
            why_it_matters=str(_field(item, "why_it_matters", "")),
            suggested_action=str(_field(item, "suggested_action", "")),
            lane=str(_field(item, "lane", "")),
            hermes_already_did=_field(item, "hermes_already_did"),
            nick_needs_to_do=_field(item, "nick_needs_to_do"),
            constraints=_field(item, "constraints"),
            safety_notes=_field(item, "safety_notes"),
        )
    )


def validate_executive_inbox_contract(views: dict[str, Any]) -> list[str]:
    """Return contract violations for an Executive Inbox view bundle."""

    executive = views.get("executive_view", {}) if isinstance(views, dict) else {}
    primary_cards = _as_item_list(executive.get("primary_cards"))
    highest = executive.get("highest_roi")
    errors: list[str] = []

    if primary_cards and highest is None:
        errors.append("Highest ROI is missing while executive items exist")
    if not primary_cards and highest is not None:
        errors.append("Highest ROI is present without executive items")
    if highest is not None:
        highest_key = (_field(highest, "concern_key") or _field(highest, "linked_task_id") or _field(highest, "title"))
        visible_keys = {
            (_field(item, "concern_key") or _field(item, "linked_task_id") or _field(item, "title"))
            for item in primary_cards
        }
        if highest_key not in visible_keys:
            errors.append("Highest ROI is not selected from visible executive candidates")
        if _is_score_machinery_reason(_field(highest, "highest_roi_reason")):
            errors.append("Highest ROI reason is score or tie-breaker machinery")

    if len(primary_cards) > EXECUTIVE_PRIMARY_CARD_LIMIT:
        errors.append(f"Executive primary cards exceed {EXECUTIVE_PRIMARY_CARD_LIMIT}")

    bucket_counts: dict[str, int] = {}
    p0_count = 0
    concern_buckets: dict[str, str] = {}
    max_score = max((float(_field(item, "roi_score", 0.0) or 0.0) for item in primary_cards), default=None)
    max_score_reason_counts: dict[tuple[float, str], int] = {}
    for item in primary_cards:
        bucket = str(_field(item, "bucket", ""))
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        if str(_field(item, "priority_tier", "")).startswith("P0"):
            p0_count += 1
        concern_key = str(_field(item, "concern_key") or _field(item, "linked_task_id") or _slug(_strip_concern_prefixes(str(_field(item, "title", "")))))
        previous_bucket = concern_buckets.get(concern_key)
        if previous_bucket is not None:
            errors.append(f"Concern key {concern_key} appears more than once in executive view")
            if previous_bucket != bucket:
                errors.append(f"Concern key {concern_key} appears in multiple executive buckets")
        concern_buckets[concern_key] = bucket
        score = float(_field(item, "roi_score", 0.0) or 0.0)
        reason = str(_field(item, "highest_roi_reason") or _field(item, "priority_reason") or "")
        if max_score is not None and score == max_score:
            key = (score, reason)
            max_score_reason_counts[key] = max_score_reason_counts.get(key, 0) + 1

        top_copy = _item_text_for_validation(item)
        if _has_banned_top_card_copy(top_copy):
            errors.append("Executive top card contains banned raw or placeholder copy")
        if _combined_link_status(_field(item, "linked_workspace_path"), _field(item, "linked_log_path")) == "legacy_unavailable":
            errors.append("Executive card contains legacy or unavailable workspace/log link")
        nick_action = _field(item, "nick_needs_to_do")
        if bucket == "Needs Nick":
            if not _looks_like_human_action(str(nick_action or "")):
                errors.append("Needs Nick card lacks a concrete human action")
            if _is_bad_nick_action(nick_action):
                errors.append("Needs Nick action contains raw status or guardrail text")
        if bucket == "Blocked":
            action_text = str(nick_action or _field(item, "suggested_action") or "")
            if not action_text or _is_bad_nick_action(action_text) or action_text.casefold() in {"review", "review blocker"}:
                errors.append("Blocked card lacks exact decision or action needed")
            if not str(_field(item, "why_it_matters") or "").strip():
                errors.append("Blocked card lacks exact blocker context")
        risk_label = str(_field(item, "user_visible_risk") or _field(item, "risk_level") or "").casefold()
        if bucket == "Safe to Continue Autonomously" and (
            risk_label in {"high", "sensitive", "approval-gated", "approval_required"} or _is_high_stakes_view_item(item)
        ):
            errors.append("Safe to Continue contains approval-gated, sensitive, or high-risk work")
        if risk_label in {"medium", "moderate"}:
            high_stakes = _contains_any(
                top_copy.casefold(),
                ("kvs", "oauth", "secret", "production", "legal", "payment", "customer", "device"),
            )
            risk_reason = str(_field(item, "risk_reason") or "").casefold()
            if high_stakes and not _contains_any(risk_reason, EXPLICIT_MEDIUM_RISK_REASON_TERMS):
                errors.append("High-stakes item is medium/moderate without explicit low-blast-radius reason")

    for bucket, cap in EXECUTIVE_BUCKET_CAPS.items():
        if bucket_counts.get(bucket, 0) > cap:
            errors.append(f"{bucket} exceeds cap {cap}")
    if p0_count > VISIBLE_P0_LIMIT:
        errors.append(f"Visible P0 cards exceed {VISIBLE_P0_LIMIT}")
    if any(count >= 10 for count in max_score_reason_counts.values()):
        errors.append("Ten or more executive items share the identical max score and reason")
    return errors


def assert_executive_inbox_contract(views: dict[str, Any]) -> None:
    errors = validate_executive_inbox_contract(views)
    if errors:
        raise ValueError("Executive inbox contract failed: " + "; ".join(errors))


def highest_roi_item(items: Iterable[NickInboxItem]) -> NickInboxItem | None:
    item_list = list(items)
    return min(item_list, key=_sort_key, default=None)
