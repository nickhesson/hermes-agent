"""Data models for the Autonomy Control Plane sidecar."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ActionClass(str, Enum):
    READ_ONLY = "read_only"
    LOCAL_DRAFT = "local_draft"
    LOCAL_CODE_PATCH = "local_code_patch"
    CONFIG_CHANGE = "config_change"
    RUNTIME_CONFIG = "runtime_config"
    CRON_CHANGE = "cron_change"
    MCP_RELOAD = "mcp_reload"
    SERVICE_RESTART = "service_restart"
    DATABASE_MIGRATION = "database_migration"
    EXTERNAL_API_WRITE = "external_api_write"
    PRODUCTION_WRITE = "production_write"
    KVS_PRODUCTION = "kvs_production"
    CUSTOMER_OR_STAFF_DATA = "customer_or_staff_data"
    POS_OR_SOURCE_OF_TRUTH = "pos_or_source_of_truth"
    PHYSICAL_WORLD = "physical_world"
    SECRET_OR_AUTH = "secret_or_auth"
    BUSINESS_DECISION = "business_decision"
    MONEY_LEGAL_HR = "money_legal_hr"


class AutonomyLane(str, Enum):
    AUTO_CONTINUE = "AUTO_CONTINUE"
    APPROVAL_CARD = "APPROVAL_CARD"
    ASK_NICK = "ASK_NICK"
    BLOCKED = "BLOCKED"


class PacketType(str, Enum):
    RESEARCH_FIRST = "research_first"
    DEEP_REASONING = "deep_reasoning"
    FAILURE_REFLECTION = "failure_reflection"
    APPROVAL_CARD = "approval_card"


class InboxStatus(str, Enum):
    OPEN = "open"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"
    ARCHIVED = "archived"


@dataclass
class AutonomySignal:
    source_kind: str
    signal_type: str
    title: str
    source_id: str | None = None
    source_path: str | None = None
    body: str | None = None
    severity: str = "info"
    # 0.0-1.0 model/rule confidence for the signal itself.
    confidence: float = 0.5
    content_hash: str | None = None
    raw_json: dict[str, Any] | list[Any] | str | None = None
    id: int | None = None
    created_at: str | None = None


@dataclass
class AutonomyPacket:
    packet_type: PacketType | str
    title: str
    lane: AutonomyLane | str
    status: str = "open"
    summary: str | None = None
    goal: str | None = None
    known_facts: str | None = None
    unknowns: str | None = None
    assumptions: str | None = None
    source_doc_list: str | None = None
    failure_history: str | None = None
    candidate_approaches: str | None = None
    selected_plan: str | None = None
    rejected_approaches: str | None = None
    implementation_steps: str | None = None
    test_plan: str | None = None
    rollback_plan: str | None = None
    nick_decision_needed: str | None = None
    workspace_path: str | None = None
    receipt_id: int | None = None
    id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class NickInboxItem:
    """Nick-facing triage card.

    Scoring fields use 1-5 integer Likert values. ``confidence`` is therefore
    intentionally a card-ranking confidence, not the 0.0-1.0 AutonomySignal
    confidence. ``nick_dependency`` is an ROI-denominator factor: lower values
    mean "needs Nick's attention sooner" for visibility, not permission for
    Hermes to execute autonomously.
    """

    bucket: str
    title: str
    why_it_matters: str
    suggested_action: str
    lane: AutonomyLane | str
    hermes_already_did: str | None = None
    nick_needs_to_do: str | None = None
    estimated_nick_minutes: int = 0
    risk_level: str = "low"
    # ``risk_level`` remains the compatibility field used by the sidecar
    # schema. The explicit fields below separate Nick-facing risk from
    # internal execution gates for JSON/rendered reports.
    internal_safety_gate: str = "read_only"
    user_visible_risk: str = "low"
    risk_reason: str = "Low-risk local or read-only work."
    constraints: str | None = None
    safety_notes: str | None = None
    priority_tier: str = "P5"
    priority_reason: str = "Passive research or nice-to-have."
    highest_roi_reason: str | None = None
    roi_score: float = 0.0
    impact: int = 1
    urgency: int = 1
    leverage: int = 1
    confidence: int = 1
    effort_hours: float = 1.0
    risk_multiplier: float = 1.0
    nick_dependency: int = 1
    status: InboxStatus | str = InboxStatus.OPEN
    # Reserved for post-v1 decision/receipt workflows; v1 inbox cards do not
    # claim direct receipt linkage.
    linked_receipt_id: int | None = None
    linked_packet_id: int | None = None
    linked_task_id: str | None = None
    linked_workspace_path: str | None = None
    linked_log_path: str | None = None
    link_status: str | None = None
    # Runtime/view key used to cluster semantically identical concerns without
    # changing the v1 sidecar DB schema.
    concern_key: str | None = None
    freshness_at: str = field(default_factory=utcnow_iso)
    id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class JobHealth:
    job_id: str
    name: str
    enabled: bool
    state: str | None = None
    schedule: str | None = None
    deliver: str | None = None
    last_run_at: str | None = None
    last_status: str | None = None
    last_delivery_error: str | None = None
    lane: AutonomyLane | str | None = None
    sensitivity: str | None = None
    hygiene_status: str = "unknown"
    notes: str | None = None
    # Consecutive failed runs, as the scheduler records it in jobs.json.
    failure_streak: int = 0
    # Why the last run failed: one redacted, bounded line, or None.
    last_error: str | None = None
    observed_at: str = field(default_factory=utcnow_iso)
    id: int | None = None


def enum_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    return value


def to_jsonable(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        value = asdict(value)
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [to_jsonable(item) for item in value]
    return enum_value(value)
