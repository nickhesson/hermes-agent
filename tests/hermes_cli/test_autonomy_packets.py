from __future__ import annotations

from hermes_cli.autonomy.inbox import item_from_packet
from hermes_cli.autonomy.markdown import render_packet_markdown
from hermes_cli.autonomy.models import AutonomyLane, PacketType
from hermes_cli.autonomy.packets import (
    create_deep_reasoning_packet,
    create_failure_reflection_packet,
    create_research_first_packet,
)


def test_repeated_failure_threshold_two_triggers_reflection_packet():
    packet = create_failure_reflection_packet(
        "Ship sidecar snapshot",
        "tests",
        2,
        commands_run=["scripts/run_tests.sh tests/hermes_cli/test_autonomy_packets.py"],
        error_excerpts=["same assertion failed twice"],
        new_plan=["change strategy before retry"],
    )

    assert packet.packet_type == PacketType.FAILURE_REFLECTION
    assert packet.lane == AutonomyLane.APPROVAL_CARD
    assert packet.status == "open"
    assert "2 similar failure" in packet.summary
    assert packet.failure_history is not None
    assert "Commands already run" in packet.failure_history
    assert "scripts/run_tests.sh" in packet.failure_history
    assert "Error excerpts" in packet.failure_history
    assert packet.implementation_steps == "Retry only after the selected plan materially differs from the failed path."
    assert packet.test_plan == "Verify the changed plan with targeted tests before another retry."


def test_three_failures_becomes_blocked_needs_review_card():
    packet = create_failure_reflection_packet(
        "Ship sidecar snapshot",
        "tests",
        3,
        error_excerpts=["same assertion failed three times"],
    )

    item = item_from_packet(packet)

    assert packet.lane == AutonomyLane.BLOCKED
    assert packet.status == "blocked"
    assert item.bucket == "Blocked"
    assert item.suggested_action == "choose retry plan, defer, or retire"


def test_deep_reasoning_packet_renders_required_sections():
    packet = create_deep_reasoning_packet(
        "Decide safe implementation",
        known_facts=["repo dirty"],
        unknowns=["dashboard route approval"],
        assumptions=["source-only is safe"],
        source_doc_list=["03-AUTONOMY-CONTROL-PLANE-SPEC.md"],
        failure_history=["none"],
        candidate_approaches=["module-only", "dashboard route"],
        selected_plan=["module-only"],
        rejected_approaches=["dashboard route"],
        implementation_steps=["add sidecar modules"],
        test_plan=["run targeted tests"],
        rollback_plan=["remove new files"],
        nick_decision_needed=["runtime integration requires later approval"],
        trigger_reasons=["low confidence", "blocked approval gate"],
        inspect_next=["logs", "rollback constraints"],
    )

    markdown = render_packet_markdown(packet)

    assert packet.summary == "Deep reasoning triggered by low confidence, blocked approval gate. Inspect next: logs, rollback constraints."
    for heading in [
        "## Goal",
        "## Known Facts",
        "## Unknowns",
        "## Assumptions",
        "## Source/Doc List",
        "## Failure History",
        "## Candidate Approaches",
        "## Selected Plan",
        "## Rejected Approaches",
        "## Implementation Steps",
        "## Test Plan",
        "## Rollback Plan",
        "## Nick Decision Needed",
    ]:
        assert heading in markdown


def test_packet_markdown_omits_empty_sections_without_raw_placeholders():
    packet = create_deep_reasoning_packet(
        "Render sparse packet",
        known_facts=["task_id=t_sparse"],
    )

    markdown = render_packet_markdown(packet)

    assert "Not recorded" not in markdown
    assert "## Known Facts" in markdown
    assert "task_id=t_sparse" in markdown
    assert "## Unknowns" not in markdown
    assert "## Failure History" not in markdown


def test_create_research_first_packet_records_source_requirements():
    packet = create_research_first_packet(
        "OpenAI API update",
        "Check current OpenAI API behavior before coding.",
        project="Hermes",
        domain_tags=["OpenAI", "external API"],
        required_source_types=["official docs", "changelog"],
    )

    assert packet.packet_type == PacketType.RESEARCH_FIRST
    assert packet.lane == AutonomyLane.AUTO_CONTINUE
    assert "official docs" in packet.source_doc_list
