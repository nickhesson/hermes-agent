"""Deterministic scoring and lane classification rules."""

from __future__ import annotations

import re

from hermes_cli.autonomy.models import ActionClass, AutonomyLane


_APPROVAL_ACTIONS = {
    ActionClass.CONFIG_CHANGE,
    ActionClass.RUNTIME_CONFIG,
    ActionClass.CRON_CHANGE,
    ActionClass.MCP_RELOAD,
    ActionClass.SERVICE_RESTART,
    ActionClass.DATABASE_MIGRATION,
    ActionClass.EXTERNAL_API_WRITE,
    ActionClass.PRODUCTION_WRITE,
    ActionClass.KVS_PRODUCTION,
    ActionClass.POS_OR_SOURCE_OF_TRUTH,
    ActionClass.PHYSICAL_WORLD,
}

_ASK_NICK_ACTIONS = {
    ActionClass.SECRET_OR_AUTH,
    ActionClass.BUSINESS_DECISION,
    ActionClass.MONEY_LEGAL_HR,
    ActionClass.CUSTOMER_OR_STAFF_DATA,
}

_RESEARCH_KEYWORDS = {
    "external api",
    "developer platform",
    "oauth",
    "auth",
    "twitch",
    "reddit",
    "google",
    "apple",
    "cloudkit",
    "openai",
    "anthropic",
    "reolink",
    "obs",
    "mediamtx",
    "home assistant",
    "lightspeed",
    "ecwid",
    "shopify",
    "seo",
    "competitor",
    "app store",
    "app-store",
    "product strategy",
    "hardware",
    "nvr",
    "camera",
    "streaming",
    "law",
    "legal",
    "compliance",
    "regulated retail",
    "business",
    "finance",
    "money",
    "payment",
    "bank",
    "tax",
}


def compute_roi_score(
    impact: float,
    urgency: float,
    leverage: float,
    confidence: float,
    effort_hours: float,
    risk_multiplier: float,
    nick_dependency: float,
) -> float:
    denominator = max(1.0, float(effort_hours) * float(risk_multiplier) * float(nick_dependency))
    score = (
        float(impact)
        * float(urgency)
        * float(leverage)
        * float(confidence)
    ) / denominator
    return round(score, 4)


def _action_class(value: ActionClass | str) -> ActionClass | str:
    if isinstance(value, ActionClass):
        return value
    try:
        return ActionClass(str(value))
    except ValueError:
        return str(value)


def _risk_value(risk: float | int | str) -> float:
    if isinstance(risk, str):
        return {
            "low": 1.0,
            "medium": 2.0,
            "med": 2.0,
            "high": 3.0,
            "critical": 4.0,
        }.get(risk.strip().lower(), 1.0)
    return float(risk)


def classify_autonomy_lane(
    action_class: ActionClass | str,
    risk: float | int | str,
    requires_secret: bool,
    touches_runtime: bool,
    touches_production: bool,
    physical_world: bool,
    failure_count: int,
) -> AutonomyLane:
    action = _action_class(action_class)
    if int(failure_count) >= 3:
        return AutonomyLane.BLOCKED
    if requires_secret or action in _ASK_NICK_ACTIONS:
        return AutonomyLane.ASK_NICK
    if (
        touches_runtime
        or touches_production
        or physical_world
        or action in _APPROVAL_ACTIONS
        or _risk_value(risk) >= 3.0
    ):
        return AutonomyLane.APPROVAL_CARD
    return AutonomyLane.AUTO_CONTINUE


def should_deep_reason(
    confidence: float,
    failure_count: int,
    source_conflict: bool,
    touches_sensitive: bool,
    patch_file_count: int,
    tests_failed: bool,
    user_requested: bool,
) -> bool:
    return (
        float(confidence) < 0.8
        or int(failure_count) >= 2
        or bool(source_conflict)
        or bool(touches_sensitive)
        or int(patch_file_count) > 5
        or bool(tests_failed)
        or bool(user_requested)
    )


def should_research_first(
    task_text: str,
    project: str | None = None,
    known_external_services: list[str] | tuple[str, ...] | None = None,
) -> bool:
    haystack = " ".join(
        part
        for part in [task_text or "", project or ""]
        if part
    ).casefold()
    def contains_term(term: str) -> bool:
        escaped = re.escape(term.casefold())
        if "\\ " in escaped or "-" in term:
            return term.casefold() in haystack
        return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None

    if any(contains_term(keyword) for keyword in _RESEARCH_KEYWORDS):
        return True
    return any(contains_term(str(service)) for service in known_external_services or [])
