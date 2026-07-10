"""Packet builders for autonomy escalations and research intake."""

from __future__ import annotations

from collections.abc import Iterable

from hermes_cli.autonomy.models import AutonomyLane, AutonomyPacket, PacketType
from hermes_cli.autonomy.sanitizer import redact_text


def _lines(value: str | Iterable[str] | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return "\n".join(f"- {item}" for item in value)


def _items(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        values = [value]
    else:
        values = [str(item) for item in value]
    return [redacted for item in values if (redacted := redact_text(item))]


def _deep_summary(trigger_reasons: str | Iterable[str] | None, inspect_next: str | Iterable[str] | None) -> str:
    triggers = _items(trigger_reasons)[:4]
    inspections = _items(inspect_next)[:4]
    if triggers and inspections:
        return f"Deep reasoning triggered by {', '.join(triggers)}. Inspect next: {', '.join(inspections)}."
    if triggers:
        return f"Deep reasoning triggered by {', '.join(triggers)}."
    if inspections:
        return f"Deep reasoning requested. Inspect next: {', '.join(inspections)}."
    return "Deep reasoning requested. Inspect current task state before continuing."


def create_research_first_packet(
    task_title: str,
    task_text: str,
    *,
    project: str | None = None,
    domain_tags: Iterable[str] | None = None,
    changed_recently_risk: bool = True,
    high_stakes_flags: Iterable[str] | None = None,
    confidence_estimate: float = 0.5,
    required_source_types: Iterable[str] | None = None,
    hard_gates: Iterable[str] | None = None,
    lane: AutonomyLane | str = AutonomyLane.AUTO_CONTINUE,
    workspace_path: str | None = None,
) -> AutonomyPacket:
    tags = list(domain_tags or [])
    high_stakes = list(high_stakes_flags or [])
    source_types = list(required_source_types or ["official docs", "current changelog"])
    gates = list(hard_gates or [])
    return AutonomyPacket(
        packet_type=PacketType.RESEARCH_FIRST,
        title=f"Research first: {task_title}",
        lane=lane,
        summary="Research is required before implementation because this task touches a changed, external, or high-stakes domain.",
        goal=task_title,
        known_facts=_lines(
            [
                f"Project: {project or 'unknown'}",
                f"Confidence estimate: {confidence_estimate:.2f}",
                f"Changed-recently risk: {'yes' if changed_recently_risk else 'no'}",
                f"Domain tags: {', '.join(tags) if tags else 'none supplied'}",
                f"High-stakes flags: {', '.join(high_stakes) if high_stakes else 'none supplied'}",
            ]
        ),
        unknowns="Current docs, changelogs, implementation examples, and conflicts need review.",
        assumptions=task_text,
        source_doc_list=_lines(source_types),
        selected_plan="Gather official/current sources first, then choose the lowest-risk implementation lane.",
        implementation_steps=_lines(
            [
                "Collect official docs and changelogs.",
                "Record conflicts or ambiguous behavior.",
                "Recommend implementation lane and escalation decision.",
            ]
        ),
        rollback_plan="No live changes are made during research intake.",
        nick_decision_needed=_lines(gates) if gates else None,
        workspace_path=workspace_path,
    )


def create_deep_reasoning_packet(
    goal: str,
    *,
    known_facts: str | Iterable[str] | None = None,
    unknowns: str | Iterable[str] | None = None,
    assumptions: str | Iterable[str] | None = None,
    source_doc_list: str | Iterable[str] | None = None,
    failure_history: str | Iterable[str] | None = None,
    candidate_approaches: str | Iterable[str] | None = None,
    selected_plan: str | Iterable[str] | None = None,
    rejected_approaches: str | Iterable[str] | None = None,
    implementation_steps: str | Iterable[str] | None = None,
    test_plan: str | Iterable[str] | None = None,
    rollback_plan: str | Iterable[str] | None = None,
    nick_decision_needed: str | Iterable[str] | None = None,
    trigger_reasons: str | Iterable[str] | None = None,
    inspect_next: str | Iterable[str] | None = None,
    lane: AutonomyLane | str = AutonomyLane.AUTO_CONTINUE,
    workspace_path: str | None = None,
) -> AutonomyPacket:
    return AutonomyPacket(
        packet_type=PacketType.DEEP_REASONING,
        title=f"Deep reasoning: {goal}",
        lane=lane,
        summary=_deep_summary(trigger_reasons, inspect_next),
        goal=goal,
        known_facts=_lines(known_facts),
        unknowns=_lines(unknowns),
        assumptions=_lines(assumptions),
        source_doc_list=_lines(source_doc_list),
        failure_history=_lines(failure_history),
        candidate_approaches=_lines(candidate_approaches),
        selected_plan=_lines(selected_plan),
        rejected_approaches=_lines(rejected_approaches),
        implementation_steps=_lines(implementation_steps),
        test_plan=_lines(test_plan),
        rollback_plan=_lines(rollback_plan),
        nick_decision_needed=_lines(nick_decision_needed),
        workspace_path=workspace_path,
    )


def _failure_history(
    *,
    commands_run: str | Iterable[str] | None,
    error_excerpts: str | Iterable[str] | None,
) -> str | None:
    sections: list[str] = []
    if commands := _lines(commands_run):
        sections.append(f"Commands already run:\n{commands}")
    if errors := _lines(error_excerpts):
        sections.append(f"Error excerpts:\n{errors}")
    return "\n\n".join(sections) if sections else None


def create_failure_reflection_packet(
    task: str,
    stage: str,
    failure_count: int,
    *,
    commands_run: str | Iterable[str] | None = None,
    error_excerpts: str | Iterable[str] | None = None,
    environment_snapshot: str | Iterable[str] | None = None,
    current_diff_stat: str | Iterable[str] | None = None,
    hypotheses: str | Iterable[str] | None = None,
    new_plan: str | Iterable[str] | None = None,
    rejected_retry_paths: str | Iterable[str] | None = None,
    escalation_target: str | None = None,
    approval_needs: str | Iterable[str] | None = None,
    workspace_path: str | None = None,
) -> AutonomyPacket:
    count = int(failure_count)
    lane = AutonomyLane.BLOCKED if count >= 3 else AutonomyLane.APPROVAL_CARD
    status = "blocked" if count >= 3 else "open"
    title_prefix = "Blocked after repeated failures" if count >= 3 else "Reflection required"
    return AutonomyPacket(
        packet_type=PacketType.FAILURE_REFLECTION,
        title=f"{title_prefix}: {task}",
        status=status,
        lane=lane,
        summary=f"{count} similar failure(s) in stage '{stage}'. Retry must stop until the plan changes materially.",
        goal=task,
        known_facts=_lines(
            [
                f"Stage: {stage}",
                f"Failure count: {count}",
                f"Escalation target: {escalation_target or 'none supplied'}",
            ]
        ),
        failure_history=_failure_history(commands_run=commands_run, error_excerpts=error_excerpts),
        source_doc_list=_lines(environment_snapshot),
        candidate_approaches=_lines(hypotheses),
        selected_plan=_lines(new_plan),
        rejected_approaches=_lines(rejected_retry_paths),
        implementation_steps="Retry only after the selected plan materially differs from the failed path.",
        test_plan="Verify the changed plan with targeted tests before another retry.",
        rollback_plan=_lines(current_diff_stat) or "Preserve current diff; do not apply further changes until reviewed.",
        nick_decision_needed=_lines(approval_needs),
        workspace_path=workspace_path,
    )
