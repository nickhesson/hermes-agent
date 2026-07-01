"""Markdown renderers for Nick Inbox and autonomy packets."""

from __future__ import annotations

from collections.abc import Iterable

from hermes_cli.autonomy.inbox import EXECUTIVE_BUCKET_ORDER, build_executive_inbox_views, nick_time_estimate_label
from hermes_cli.autonomy.models import AutonomyPacket, JobHealth, NickInboxItem, PacketType, enum_value
from hermes_cli.autonomy.sanitizer import redact_text


BUCKET_ORDER = EXECUTIVE_BUCKET_ORDER
BUCKET_PRECEDENCE = {bucket: index for index, bucket in enumerate(BUCKET_ORDER)}


def _value(value: object) -> str:
    if value is None:
        return ""
    return redact_text(value) or ""


DEFAULT_INBOX_CARD_LIMIT = 10


def _tier_rank(item: NickInboxItem) -> int:
    rank = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4, "P5": 5}
    return rank.get(str(item.priority_tier or "P5")[:2], 5)


def _sort_key(item: NickInboxItem) -> tuple[int, float, int, str]:
    return (_tier_rank(item), -item.roi_score, BUCKET_PRECEDENCE.get(item.bucket, 99), _value(item.title).casefold())


def _one_line(value: object) -> str:
    return " ".join(_value(value).split())


def _already_did_copy(item: NickInboxItem) -> str:
    existing = _value(item.hermes_already_did)
    if existing:
        return existing
    if item.bucket == "Needs Nick":
        return "Hermes found a Nick-dependent task that needs approval or a decision before work can continue."
    if item.bucket == "Blocked":
        return "The last run did not complete cleanly; Hermes can inspect logs, but needs approval before changing runtime/task state."
    return "Hermes prepared this item from read-only autonomy signals for review."


def _card(item: NickInboxItem, *, highest: bool = False) -> str:
    lines = [
        f"### {_value(item.title)}",
        f"- Why it matters: {_value(item.why_it_matters)}",
        f"- What Hermes already did: {_already_did_copy(item)}",
    ]
    nick_action = _value(item.nick_needs_to_do)
    if nick_action:
        lines.append(f"- What Nick needs to do: {nick_action}")
        lines.append(f"- Estimated Nick time: {nick_time_estimate_label(item)}")
    else:
        lines.append(f"- Suggested next step: {_value(item.suggested_action)}")
    lines.extend([
        f"- Risk level: {_value(item.user_visible_risk or item.risk_level)}",
        f"- Risk reason: {_value(item.risk_reason)}",
    ])
    if item.constraints:
        lines.append(f"- Constraints: {_one_line(item.constraints)}")
    if item.safety_notes and _one_line(item.safety_notes) != _one_line(item.constraints):
        lines.append(f"- Safety notes: {_one_line(item.safety_notes)}")
    if highest:
        lines.append(f"- Why this won: {_value(item.highest_roi_reason) or 'Nick has the clearest near-term unblock on this item.'}")
    links = []
    if item.linked_task_id:
        links.append(f"task={_value(item.linked_task_id)}")
    if item.linked_packet_id:
        links.append(f"packet={_value(item.linked_packet_id)}")
    if item.linked_workspace_path:
        links.append(f"workspace={_value(item.linked_workspace_path)}")
    if item.linked_log_path:
        links.append(f"log={_value(item.linked_log_path)}")
    if links:
        lines.append(f"- Linked receipt/workspace/task/log: {', '.join(links)}")
    return "\n".join(lines)


def render_nick_inbox_markdown(items: Iterable[NickInboxItem], *, max_cards: int = DEFAULT_INBOX_CARD_LIMIT) -> str:
    # ``max_cards`` is retained for API compatibility; the executive view now
    # uses fixed per-bucket caps so a single noisy bucket cannot consume it.
    _ = max_cards
    views = build_executive_inbox_views(items)
    executive = views["executive_view"]
    buckets: dict[str, list[NickInboxItem]] = executive["buckets"]
    counts = executive["counts"]
    best = executive["highest_roi"]
    source_counts: dict[str, int] = counts["source_by_bucket"]
    lines = ["# Nick Inbox", "", "## EXECUTIVE_VIEW", ""]
    lines.extend(["## Highest ROI Today", ""])
    if best is None:
        lines.extend(["No open inbox candidates.", ""])
    else:
        lines.extend([_card(best, highest=True), ""])
    for bucket in BUCKET_ORDER:
        bucket_items = sorted(buckets.get(bucket, []), key=_sort_key)
        total = source_counts.get(bucket, len(bucket_items))
        best_in_bucket = best is not None and best in bucket_items
        shown = [item for item in bucket_items if item is not best]
        appendix_count = max(0, total - len(bucket_items))
        lines.extend([f"## {bucket}", ""])
        if not bucket_items:
            if bucket == "Blocked" and any(
                item.bucket == "Needs Nick" and "blocked" in _value(item.internal_safety_gate).casefold()
                for item in executive["primary_cards"]
            ):
                lines.extend(["Blocked items requiring Nick are shown above under Needs Nick.", ""])
            elif bucket == "Blocked":
                lines.extend(["No blocked items detected.", ""])
            else:
                lines.extend(["No open items in top-card view.", ""])
            continue
        count_line = f"Showing {len(bucket_items)} of {total}; {appendix_count} in appendix."
        if best_in_bucket:
            count_line += " 1 shown above as Highest ROI."
        if bucket == "Needs Nick" and total > len(bucket_items):
            lines.extend(["Hermes found many Nick-dependent candidates; showing the top 5 by unblock value and urgency.", ""])
        lines.extend([count_line, ""])
        for item in shown:
            lines.extend([_card(item), ""])
    groups = views["appendix_view"]["groups"]
    lines.extend(["## APPENDIX_VIEW", ""])
    if groups:
        total_appendix = sum(group["count"] for group in groups)
        lines.extend([f"+{total_appendix} more grouped details are available below; full raw detail is in JSON.", ""])
        for group in groups:
            if group["label"] == "Additional P0 Nick-dependent items":
                lines.extend([f"### Additional P0 Nick-dependent items: {group['count']}", ""])
                continue
            lines.extend([f"### {group['label']} ({group['count']})", ""])
            for item in group["items"]:
                concern = f" — concern={_value(item.concern_key)}" if item.concern_key else ""
                lines.append(f"- {_value(item.title)} — {_value(item.bucket)}{concern}")
            lines.append("")
    else:
        lines.extend(["No appendix overflow.", ""])
    lines.extend(["## RAW_SIGNAL_VIEW", "", "Full raw signal detail is retained in the JSON output only.", ""])
    return "\n".join(lines).rstrip() + "\n"


def render_packet_markdown(packet: AutonomyPacket) -> str:
    fields = [
        ("Goal", packet.goal),
        ("Known Facts", packet.known_facts),
        ("Unknowns", packet.unknowns),
        ("Assumptions", packet.assumptions),
        ("Source/Doc List", packet.source_doc_list),
        ("Failure History", packet.failure_history),
        ("Candidate Approaches", packet.candidate_approaches),
        ("Selected Plan", packet.selected_plan),
        ("Rejected Approaches", packet.rejected_approaches),
        ("Implementation Steps", packet.implementation_steps),
        ("Test Plan", packet.test_plan),
        ("Rollback Plan", packet.rollback_plan),
        ("Nick Decision Needed", packet.nick_decision_needed),
    ]
    lines = [
        f"# {_value(packet.title)}",
        "",
        f"- Packet type: {enum_value(packet.packet_type)}",
        f"- Status: {_value(packet.status)}",
        f"- Lane: {enum_value(packet.lane)}",
    ]
    summary = _value(packet.summary)
    if summary:
        lines.append(f"- Summary: {summary}")
    workspace_path = _value(packet.workspace_path)
    if workspace_path:
        lines.append(f"- Workspace: {workspace_path}")
    lines.append("")
    for heading, value in fields:
        rendered = _value(value)
        if rendered:
            lines.extend([f"## {heading}", "", rendered, ""])
    return "\n".join(lines).rstrip() + "\n"


def render_report_markdown(
    *,
    blocked_tasks: Iterable[dict],
    inbox_items: Iterable[NickInboxItem],
    packets: Iterable[AutonomyPacket],
    job_health: Iterable[JobHealth],
) -> str:
    items = list(inbox_items)
    packet_list = list(packets)
    jobs = list(job_health)
    blocked = list(blocked_tasks)
    best = build_executive_inbox_views(items)["executive_view"]["highest_roi"]
    deep = [packet for packet in packet_list if enum_value(packet.packet_type) == PacketType.DEEP_REASONING.value]
    research = [packet for packet in packet_list if enum_value(packet.packet_type) == PacketType.RESEARCH_FIRST.value]
    cron_hygiene = [job for job in jobs if job.hygiene_status != "healthy"]
    lines = ["# Hermes Autonomy Control Plane v1 Report", ""]
    lines.extend(["## Open Blocked Tasks", ""])
    if blocked:
        for task in blocked:
            lines.append(f"- {_value(task.get('id') or '?')}: {_value(task.get('title') or '(untitled)')}")
    else:
        lines.append("No blocked Kanban tasks found in the read-only snapshot.")
    lines.extend(["", "## Likely Nick Inbox Cards", "", render_nick_inbox_markdown(items).strip(), ""])
    lines.extend(["## Recommended Highest ROI Item", ""])
    if best:
        lines.append(f"{_value(best.title)} — {_value(best.highest_roi_reason) or 'Nick has the clearest near-term unblock on this item.'}")
    else:
        lines.append("No open inbox candidates.")
    lines.extend(["", "## Deep Reasoning Candidates", ""])
    lines.extend([f"- {_value(packet.title)}" for packet in deep] or ["No deep reasoning candidates."])
    lines.extend(["", "## Research-First Candidates", ""])
    lines.extend([f"- {_value(packet.title)}" for packet in research] or ["No research-first candidates."])
    lines.extend(["", "## Cron Hygiene Candidates", ""])
    if cron_hygiene:
        for job in cron_hygiene:
            lines.append(f"- {_value(job.job_id)}: {_value(job.name)} ({_value(job.hygiene_status)})")
    else:
        lines.append("No cron hygiene candidates found, or cron inventory was unavailable.")
    return "\n".join(lines).rstrip() + "\n"
