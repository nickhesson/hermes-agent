from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli.autonomy.inbox import (
    assert_executive_inbox_contract,
    build_executive_inbox_views,
    build_inbox_items,
    highest_roi_item,
    item_from_job_health,
    nick_time_estimate_label,
    validate_executive_inbox_contract,
)
from hermes_cli.autonomy.markdown import render_nick_inbox_markdown
from hermes_cli.autonomy.models import AutonomyLane, JobHealth, NickInboxItem
from hermes_cli.autonomy.packets import create_deep_reasoning_packet, create_research_first_packet


def test_build_inbox_items_from_blocked_task_packet_and_cron_health():
    blocked_task = {
        "id": "t_blocked",
        "title": "Fix stuck gateway handoff",
        "status": "blocked",
        "consecutive_failures": 2,
        "last_failure_error": "same error twice",
        "workspace_path": "/tmp/workspace",
    }
    packet = create_deep_reasoning_packet(
        "Fix stuck gateway handoff",
        known_facts=["same error twice"],
        selected_plan=["stop retrying", "inspect logs"],
        lane=AutonomyLane.APPROVAL_CARD,
    )
    job = JobHealth(
        job_id="job_1",
        name="daily delivery",
        enabled=True,
        last_delivery_error="platform unavailable",
        hygiene_status="delivery_error",
        lane=AutonomyLane.APPROVAL_CARD,
    )

    items = build_inbox_items(blocked_tasks=[blocked_task], packets=[packet], job_health=[job])

    assert {item.title for item in items} == {
        "Fix stuck gateway handoff",
        "Deep reasoning: Fix stuck gateway handoff",
        "Cron hygiene: daily delivery",
    }
    assert any(item.bucket == "Blocked" for item in items)
    assert highest_roi_item(items) is not None


def test_healthy_cron_job_does_not_create_inbox_item():
    job = JobHealth(job_id="job_healthy", name="healthy", enabled=True, hygiene_status="healthy")

    assert item_from_job_health(job) is None


def test_render_nick_inbox_markdown_contains_required_card_fields():
    packet = create_deep_reasoning_packet("Review risky task", lane=AutonomyLane.APPROVAL_CARD)
    items = build_inbox_items(packets=[packet])

    markdown = render_nick_inbox_markdown(items)

    assert "# Nick Inbox" in markdown
    assert "## EXECUTIVE_VIEW" in markdown
    assert "## Highest ROI Today" in markdown
    assert "## APPENDIX_VIEW" in markdown
    assert "## RAW_SIGNAL_VIEW" in markdown
    assert "- Why it matters:" in markdown
    assert "- Risk level:" in markdown


def test_guardrails_do_not_become_nick_actions():
    packet = create_deep_reasoning_packet(
        "Remediate OAuth production blocker",
        known_facts=["task_id=t_guardrail"],
        nick_decision_needed=["Do not mutate source-of-truth systems during research."],
        lane=AutonomyLane.ASK_NICK,
    )

    item = build_inbox_items(packets=[packet])[0]

    assert item.bucket == "Needs Nick"
    assert item.nick_needs_to_do is not None
    assert item.nick_needs_to_do.startswith("Approve isolated worktree continuation")
    assert "Do not mutate source-of-truth" not in item.nick_needs_to_do
    assert item.constraints and "Do not mutate source-of-truth" in item.constraints


def test_needs_nick_only_contains_concrete_human_actions():
    tasks = [
        {
            "id": "t_secret",
            "title": "Remediate OAuth production credential blocker",
            "status": "blocked",
            "block_kind": "Do not touch production",
            "consecutive_failures": 0,
        },
        {
            "id": "t_plan",
            "title": "Spec low-noise Telegram notification contract",
            "body": "planning only",
            "status": "ready",
            "consecutive_failures": 0,
            "source_conflict": True,
        },
    ]

    items = build_inbox_items(blocked_tasks=tasks[:1], packets=[
        create_deep_reasoning_packet(
            "Spec low-noise Telegram notification contract",
            known_facts=["task_id=t_plan"],
            nick_decision_needed=["Use read-only mode."],
            lane=AutonomyLane.APPROVAL_CARD,
        )
    ])

    for item in items:
        if item.bucket == "Needs Nick":
            assert item.nick_needs_to_do
            assert item.nick_needs_to_do.casefold().startswith(("approve", "provide", "choose", "review", "confirm", "decide"))
            assert "do not" not in item.nick_needs_to_do.casefold()
            assert "read-only" not in item.nick_needs_to_do.casefold()


def test_sensitive_cards_get_high_or_approval_visible_risk():
    items = build_inbox_items(blocked_tasks=[
        {
            "id": "t_oauth",
            "title": "Remediate KVS hardcoded Google OAuth credential material",
            "status": "blocked",
            "block_kind": "approval required",
            "consecutive_failures": 0,
        }
    ])

    assert items[0].risk_level in {"high", "approval-gated"}
    assert items[0].user_visible_risk == items[0].risk_level
    assert items[0].risk_level != "medium"
    assert "credential" in items[0].risk_reason.casefold()


def test_planning_spec_cards_are_not_inflated_to_high_risk():
    packet = create_deep_reasoning_packet(
        "Spec low-noise Telegram notification contract",
        known_facts=["task_id=t_spec"],
        assumptions=["planning/spec only; no runtime mutation"],
        lane=AutonomyLane.AUTO_CONTINUE,
    )

    item = build_inbox_items(packets=[packet])[0]

    assert item.risk_level in {"low", "moderate", "approval-gated"}
    assert item.risk_level != "high"


def test_roi_scores_do_not_saturate_with_identical_max_scores():
    tasks = [
            {
                "id": f"t_oauth_{idx}",
                "title": f"Resolve missing API credential blocker for local integration {idx}",
                "status": "blocked",
                "block_kind": "approval required",
                "consecutive_failures": 0,
        }
        for idx in range(25)
    ]

    items = build_inbox_items(blocked_tasks=tasks)
    scores = [item.roi_score for item in items]
    max_score = max(scores)

    assert len(set(scores)) > 20
    assert scores.count(max_score) == 1
    assert all(item.priority_tier.startswith("P0") for item in items)


def test_p0_priority_reasons_are_specific_to_the_gate_type():
    items = build_inbox_items(blocked_tasks=[
        {
            "id": "t_missing_api_key",
            "title": "Resolve missing API credential blocker for local integration",
            "status": "blocked",
            "block_kind": "missing API key",
            "consecutive_failures": 0,
        },
        {
            "id": "t_repeated_approval",
            "title": "Repair local dispatch task after repeated approval-gated failure",
            "status": "blocked",
            "block_kind": "approval required",
            "consecutive_failures": 2,
        },
    ])

    p0_reasons = {item.priority_reason for item in items if item.priority_tier.startswith("P0")}

    assert len(p0_reasons) == 2
    assert any("credential" in reason.casefold() for reason in p0_reasons)
    assert any("blocked or repeatedly failing" in reason.casefold() for reason in p0_reasons)
    assert "Nick is the blocker or an explicit approval is required." not in p0_reasons


def test_highest_roi_markdown_has_plain_english_reason_it_won():
    items = build_inbox_items(blocked_tasks=[
        {
            "id": "t_oauth_reason",
            "title": "Remediate KVS OAuth production credential blocker",
            "status": "blocked",
            "block_kind": "approval required",
            "consecutive_failures": 0,
        }
    ])

    markdown = render_nick_inbox_markdown(items)

    assert "## Highest ROI Today" in markdown
    assert "- Why this won:" in markdown
    assert "next concrete approval or decision" in markdown
    assert "unblock Remediate KVS OAuth production credential blocker" in markdown
    assert "10-20 minutes from Nick" in markdown
    assert "next testable step" in markdown
    assert "tie-break" not in markdown.casefold()
    assert "score after" not in markdown.casefold()
    assert "selected by algorithm" not in markdown.casefold()
    assert "priority tier" not in markdown.casefold()


def test_cross_bucket_dedupe_prefers_primary_task_card_by_task_id():
    blocked_task = {
        "id": "t_dup",
        "title": "KVS OAuth production blocker",
        "status": "blocked",
        "block_kind": "approval required",
        "consecutive_failures": 0,
    }
    packet = create_research_first_packet(
        "KVS OAuth production blocker",
        "read-only research before implementation",
        hard_gates=["Review research packet and choose keep, revise, or defer."],
        lane=AutonomyLane.APPROVAL_CARD,
    )
    packet.known_facts = f"{packet.known_facts}\n- task_id=t_dup"

    items = build_inbox_items(blocked_tasks=[blocked_task], packets=[packet])

    assert [item.linked_task_id for item in items].count("t_dup") == 1
    assert items[0].bucket == "Needs Nick"

    rendered = render_nick_inbox_markdown([
        NickInboxItem(
            bucket="Ready to Review",
            title="Ready duplicate",
            why_it_matters="duplicate",
            suggested_action="review",
            nick_needs_to_do="Review this card and choose keep, revise, or defer.",
            lane=AutonomyLane.APPROVAL_CARD,
            linked_task_id="t_dup_render",
            roi_score=999,
            priority_tier="P0 Nick blocker / missing credential / explicit approval needed",
        ),
        NickInboxItem(
            bucket="Needs Nick",
            title="Needs Nick primary",
            why_it_matters="primary",
            suggested_action="review",
            nick_needs_to_do="Choose unblock, defer, or retire: Needs Nick primary",
            lane=AutonomyLane.ASK_NICK,
            linked_task_id="t_dup_render",
            roi_score=10,
            priority_tier="P0 Nick blocker / missing credential / explicit approval needed",
        ),
    ])
    assert "Needs Nick primary" in rendered
    assert "Ready duplicate" in rendered
    assert "Related subitems for t-dup-render" in rendered
    assert rendered.count("task=t_dup_render") == 1


def test_top_cards_do_not_render_not_recorded():
    items = build_inbox_items(blocked_tasks=[
        {
            "id": "t_missing_context",
            "title": "Remediate OAuth production credential blocker",
            "status": "blocked",
            "block_kind": "approval required",
            "consecutive_failures": 0,
        }
    ])

    markdown = render_nick_inbox_markdown(items)

    assert "Not recorded" not in markdown
    assert "approval required" in markdown


def test_blocked_empty_wording_distinguishes_rebucketed_blockers_from_none():
    rebucketed = build_inbox_items(blocked_tasks=[
        {
            "id": "t_rebucketed",
            "title": "OAuth production credential blocker",
            "status": "blocked",
            "block_kind": "approval required",
            "consecutive_failures": 0,
        }
    ])
    none_blocked = build_inbox_items(packets=[
        create_deep_reasoning_packet("Local planning note", known_facts=["task_id=t_note"], lane=AutonomyLane.AUTO_CONTINUE)
    ])

    assert "Blocked items requiring Nick are shown above under Needs Nick." in render_nick_inbox_markdown(rebucketed)
    assert "No blocked items detected." in render_nick_inbox_markdown(none_blocked)


def test_no_approval_gated_or_sensitive_card_appears_in_safe_to_continue():
    jobs = [
        JobHealth(
            job_id="paused_local",
            name="Routine local watcher",
            enabled=False,
            hygiene_status="paused",
            lane=AutonomyLane.AUTO_CONTINUE,
        ),
        JobHealth(
            job_id="delivery_error",
            name="KVS daily delivery",
            enabled=True,
            hygiene_status="delivery_error",
            lane=AutonomyLane.APPROVAL_CARD,
            last_delivery_error="delivery failed",
        ),
    ]

    items = build_inbox_items(job_health=jobs)

    assert all(
        not (item.bucket == "Safe to Continue Autonomously" and item.risk_level in {"high", "approval-gated"})
        for item in items
    )
    assert all(item.bucket != "Safe to Continue Autonomously" for item in items)


def test_paused_cron_jobs_route_to_optional_cleanup_without_fake_nick_action():
    item = item_from_job_health(JobHealth(
        job_id="paused_cron",
        name="Routine paused watcher",
        enabled=False,
        hygiene_status="paused",
        lane=AutonomyLane.AUTO_CONTINUE,
    ))

    assert item is not None
    assert item.bucket == "Optional Cleanup"
    assert item.nick_needs_to_do is None
    assert item.safety_notes == "Paused cron jobs may be intentional; no autonomous resume/retire action is assumed."


def _contract_card(
    bucket: str,
    idx: int,
    *,
    lane: AutonomyLane = AutonomyLane.APPROVAL_CARD,
    tier: str = "P2 Hermes reliability / autonomy unblocker",
    risk: str = "low",
    title: str | None = None,
    nick_action: str | None = "Review this card and choose keep, revise, or defer.",
    linked_task_id: str | None = None,
) -> NickInboxItem:
    return NickInboxItem(
        bucket=bucket,
        title=title or f"{bucket} card {idx}",
        why_it_matters="Concrete reason for Nick-facing triage.",
        suggested_action="review card and decide next step",
        nick_needs_to_do=nick_action,
        lane=lane,
        roi_score=100 - idx,
        priority_tier=tier,
        priority_reason="test priority",
        risk_level=risk,
        user_visible_risk=risk,
        risk_reason="Local read-only test fixture.",
        internal_safety_gate="read_only",
        linked_task_id=linked_task_id or f"{bucket}:{idx}",
    )


def test_44_needs_nick_inputs_render_max_5_in_executive_and_overflow_to_appendix():
    items = [
        _contract_card(
            "Needs Nick",
            idx,
            lane=AutonomyLane.ASK_NICK,
            tier="P0 Nick blocker / missing credential / explicit approval needed",
            nick_action=f"Approve item {idx}, request revisions, or defer.",
        )
        for idx in range(44)
    ]

    views = build_executive_inbox_views(items)
    markdown = render_nick_inbox_markdown(items)
    appendix_groups = views["appendix_view"]["groups"]

    assert len(views["executive_view"]["buckets"]["Needs Nick"]) == 5
    assert "Showing 5 of 44; 39 in appendix. 1 shown above as Highest ROI." in markdown
    assert "Hermes found many Nick-dependent candidates; showing the top 5 by unblock value and urgency." in markdown
    assert any(group["label"] == "Additional P0 Nick-dependent items" and group["count"] == 39 for group in appendix_groups)
    assert "Additional P0 Nick-dependent items: 39" in markdown


def test_executive_view_max_12_primary_cards_and_bucket_caps():
    buckets = [
        ("Needs Nick", AutonomyLane.ASK_NICK),
        ("Ready to Review", AutonomyLane.APPROVAL_CARD),
        ("Blocked", AutonomyLane.BLOCKED),
        ("Optional Cleanup", AutonomyLane.AUTO_CONTINUE),
        ("Safe to Continue Autonomously", AutonomyLane.AUTO_CONTINUE),
        ("Finished While Away", AutonomyLane.AUTO_CONTINUE),
        ("Hermes Running Now", AutonomyLane.AUTO_CONTINUE),
    ]
    items = [
        _contract_card(bucket, idx, lane=lane, tier="P1 KVS/security/revenue/compliance/customer-impact")
        for bucket, lane in buckets
        for idx in range(4)
    ]

    views = build_executive_inbox_views(items)
    primary = views["executive_view"]["primary_cards"]
    counts = views["executive_view"]["counts"]["visible_by_bucket"]

    assert len(primary) == 12
    assert counts["Needs Nick"] <= 5
    assert counts["Ready to Review"] <= 3
    assert counts["Blocked"] <= 3
    assert counts["Optional Cleanup"] <= 3
    assert counts["Safe to Continue Autonomously"] <= 3


def test_visible_p0_cards_cap_at_5_without_hiding_lower_tiers():
    p0_items = [
        _contract_card(
            "Needs Nick" if idx < 3 else "Ready to Review",
            idx,
            lane=AutonomyLane.ASK_NICK if idx < 3 else AutonomyLane.APPROVAL_CARD,
            tier="P0 Nick blocker / missing credential / explicit approval needed",
            nick_action=f"Approve P0 item {idx}, request revisions, or defer.",
        )
        for idx in range(8)
    ]
    p1_items = [
        _contract_card("Blocked", idx, lane=AutonomyLane.BLOCKED, tier="P1 KVS/security/revenue/compliance/customer-impact")
        for idx in range(3)
    ]

    views = build_executive_inbox_views([*p0_items, *p1_items])
    primary = views["executive_view"]["primary_cards"]

    assert sum(item.priority_tier.startswith("P0") for item in primary) == 5
    assert any(item.priority_tier.startswith("P1") for item in primary)


def test_pid_process_text_is_not_primary_top_card_copy():
    item = _contract_card(
        "Blocked",
        1,
        lane=AutonomyLane.BLOCKED,
        title="desktop gateway watchdog pid 24471 not alive",
        nick_action="Review the machine-health blocker and choose retry, defer, or retire.",
    )
    item.hermes_already_did = "pid 24471 not alive"

    markdown = render_nick_inbox_markdown([item])
    executive_copy = markdown.split("## APPENDIX_VIEW", 1)[0]

    assert "pid 24471 not alive" not in executive_copy
    assert "Machine health detail retained" not in executive_copy
    assert "Machine health signal needs review" in executive_copy
    assert "The last run did not complete cleanly" in executive_copy


def test_top_cards_do_not_render_placeholder_copy_or_raw_roi_score():
    item = _contract_card(
        "Needs Nick",
        1,
        lane=AutonomyLane.ASK_NICK,
        title="Approval-gated: Phase A MVP Kanban dispatch preview",
        nick_action="Approve the Phase A dispatch preview gate, request revisions, or defer.",
    )
    item.hermes_already_did = "Machine health detail retained in appendix/raw JSON."
    item.highest_roi_reason = "Selected by priority tier P0, tie breaker, score 500."
    item.roi_score = 516.6952

    markdown = render_nick_inbox_markdown([item])
    executive_copy = markdown.split("## APPENDIX_VIEW", 1)[0]
    errors = validate_executive_inbox_contract({
        "executive_view": {
            "highest_roi": item,
            "primary_cards": [item],
            "buckets": {"Needs Nick": [item]},
        }
    })

    assert "Machine health detail retained" not in executive_copy
    assert "ROI 516" not in executive_copy
    assert "score 500" not in executive_copy
    assert "Selected by priority tier" not in executive_copy
    assert any("Highest ROI reason" in error for error in errors)
    assert any("placeholder" in error for error in errors)


def test_placeholder_roi_and_process_copy_are_scrubbed_from_all_top_card_fields():
    item = _contract_card(
        "Ready to Review",
        1,
        title="process 24471",
        nick_action=None,
    )
    item.why_it_matters = "ROI 516.6952 selected by algorithm."
    item.hermes_already_did = "Machine health detail retained in appendix/raw JSON."
    item.suggested_action = "review blocker"
    item.risk_reason = "score 500 tie breaker."

    markdown = render_nick_inbox_markdown([item])
    executive_copy = markdown.split("## APPENDIX_VIEW", 1)[0]

    assert "process 24471" not in executive_copy
    assert "ROI 516" not in executive_copy
    assert "selected by algorithm" not in executive_copy
    assert "Machine health detail retained" not in executive_copy
    assert "review blocker" not in executive_copy
    assert "score 500" not in executive_copy
    assert "Machine health signal needs review" in executive_copy
    assert "Hermes has a concrete proposal ready for review before work continues." in executive_copy


def test_review_blocker_and_raw_status_tokens_are_banned_from_nick_actions():
    bad_review = _contract_card("Needs Nick", 1, lane=AutonomyLane.ASK_NICK, nick_action="review blocker")
    bad_status = _contract_card("Needs Nick", 2, lane=AutonomyLane.ASK_NICK, nick_action="last_run_failed")

    views = build_executive_inbox_views([bad_review, bad_status])
    executive_needs_nick = views["executive_view"]["buckets"]["Needs Nick"]
    markdown = render_nick_inbox_markdown([bad_review, bad_status])

    assert executive_needs_nick == []
    assert "What Nick needs to do: review blocker" not in markdown
    assert "What Nick needs to do: last_run_failed" not in markdown


def test_semantic_near_duplicates_cluster_by_concern_key_not_task_id():
    first = _contract_card(
        "Needs Nick",
        1,
        lane=AutonomyLane.ASK_NICK,
        title="Research first: KVS Commerce Brain OAuth blocker",
        linked_task_id="t_oauth_a",
        nick_action="Approve the OAuth research direction, request revisions, or defer.",
    )
    second = _contract_card(
        "Ready to Review",
        2,
        title="Deep reasoning: KVS commerce-brain Google OAuth credential",
        linked_task_id="t_oauth_b",
    )

    views = build_executive_inbox_views([first, second])
    primary_keys = [item.concern_key for item in views["executive_view"]["primary_cards"]]
    appendix_items = [item for group in views["appendix_view"]["groups"] for item in group["items"]]

    assert primary_keys.count("kvs_commerce_oauth") == 1
    assert len(appendix_items) == 1
    assert appendix_items[0].concern_key == "kvs_commerce_oauth"


def test_semantic_duplicate_clustering_uses_known_phrase_mappings_and_precedence():
    needs = _contract_card(
        "Needs Nick",
        1,
        lane=AutonomyLane.ASK_NICK,
        title="Human approval gate: Phase A MVP Kanban dispatch preview",
        linked_task_id="t_dispatch_needs",
        nick_action="Approve the Phase A dispatch preview gate, request revisions, or defer.",
    )
    blocked = _contract_card(
        "Blocked",
        2,
        lane=AutonomyLane.BLOCKED,
        title="Spec dispatch preview, receipt, and explicit run flow last_run_failed",
        linked_task_id="t_dispatch_blocked",
        nick_action="Review the blocker and choose retry plan, defer, or retire.",
    )
    ready = _contract_card(
        "Ready to Review",
        3,
        title="Research lane evidence_verify: Spec: Kanban dispatch preview, receipt, and explicit run UX (paused)",
        linked_task_id="t_dispatch_ready",
    )
    tls = _contract_card(
        "Ready to Review",
        4,
        title="Google Workspace trust-store TLS ECDSA certificate check",
        linked_task_id="t_tls",
    )
    finance = _contract_card(
        "Optional Cleanup",
        5,
        title="Finance manager daily weekly monthly quarterly cron hygiene",
        linked_task_id="t_finance",
        nick_action=None,
    )

    views = build_executive_inbox_views([ready, blocked, needs, tls, finance])
    primary = views["executive_view"]["primary_cards"]
    keys = [item.concern_key for item in primary]
    dispatch_primary = next(item for item in primary if item.concern_key == "kanban_dispatch_preview")
    appendix_items = [item for group in views["appendix_view"]["groups"] for item in group["items"]]

    assert keys.count("kanban_dispatch_preview") == 1
    assert dispatch_primary.bucket == "Needs Nick"
    assert {item.concern_key for item in appendix_items} >= {"kanban_dispatch_preview"}
    assert "google_workspace_tls_trust" in keys
    assert "finance_manager_cron" in keys


def test_build_inbox_items_preserves_related_concerns_for_executive_appendix():
    first = create_research_first_packet(
        "Phase A MVP: Implement Kanban dispatch preview, receipt, and explicit run gate",
        "kanban dispatch preview receipt run gate",
        hard_gates=["Review the research packet and choose keep, revise, or defer."],
        lane=AutonomyLane.APPROVAL_CARD,
    )
    first.known_facts = f"{first.known_facts}\n- task_id=t_dispatch_a"
    second = create_deep_reasoning_packet(
        "Spec: Kanban dispatch preview, receipt, and explicit run UX",
        known_facts=["task_id=t_dispatch_b"],
        lane=AutonomyLane.APPROVAL_CARD,
    )

    items = build_inbox_items(packets=[first, second])
    views = build_executive_inbox_views(items)
    primary_keys = [item.concern_key for item in views["executive_view"]["primary_cards"]]
    appendix_items = [item for group in views["appendix_view"]["groups"] for item in group["items"]]

    assert len(items) == 2
    assert primary_keys.count("kanban_dispatch_preview") == 1
    assert [item.concern_key for item in appendix_items].count("kanban_dispatch_preview") == 1


def test_legacy_opt_data_links_are_redacted_from_markdown_and_json():
    item = _contract_card(
        "Needs Nick",
        1,
        lane=AutonomyLane.ASK_NICK,
        title="Human approval gate: KVS commerce brain OAuth",
        linked_task_id="t_legacy_link",
        nick_action="Approve the OAuth research direction, request revisions, or defer.",
    )
    item.linked_workspace_path = "/opt/data/kanban/workspaces/t_legacy_link"
    item.linked_log_path = "/opt/data/logs/t_legacy_link.log"

    markdown = render_nick_inbox_markdown([item])
    views = build_executive_inbox_views([item])
    executive_copy = markdown.split("## APPENDIX_VIEW", 1)[0]
    raw_item = views["raw_signal_view"]["items"][0]

    assert "/opt/data" not in executive_copy
    assert "workspace=/opt/data" not in markdown
    assert "/opt/data" not in markdown
    assert raw_item["linked_workspace_path"] == "[LEGACY_PATH_REDACTED]"
    assert raw_item["link_status"] == "legacy_unavailable"
    assert raw_item["path_kind"] == "legacy_opt_data"


def test_existing_allowed_links_render_in_executive_markdown():
    workspace = Path.cwd()
    item = _contract_card(
        "Ready to Review",
        1,
        title="Local review with valid workspace",
        linked_task_id="t_valid_link",
    )
    item.linked_workspace_path = str(workspace)

    markdown = render_nick_inbox_markdown([item])

    assert f"workspace={workspace}" in markdown


def test_same_concern_key_cannot_appear_in_two_executive_buckets():
    needs = _contract_card("Needs Nick", 1, lane=AutonomyLane.ASK_NICK, linked_task_id="shared")
    ready = _contract_card("Ready to Review", 2, linked_task_id="shared")
    needs.concern_key = ready.concern_key = "same-concern"
    bad_views = {
        "executive_view": {
            "highest_roi": needs,
            "primary_cards": [needs, ready],
            "buckets": {"Needs Nick": [needs], "Ready to Review": [ready]},
        }
    }

    errors = validate_executive_inbox_contract(bad_views)

    assert any("multiple executive buckets" in error for error in errors)


def test_high_stakes_cards_cannot_appear_safe_to_continue():
    item = _contract_card(
        "Safe to Continue Autonomously",
        1,
        lane=AutonomyLane.AUTO_CONTINUE,
        title="KVS production OAuth credential follow-up",
        tier="P1 KVS/security/revenue/compliance/customer-impact",
        risk="high",
        nick_action=None,
    )

    views = build_executive_inbox_views([item])

    assert views["executive_view"]["buckets"]["Safe to Continue Autonomously"] == []
    assert views["executive_view"]["buckets"]["Ready to Review"]


def test_risk_labels_are_calibrated_without_false_payment_or_physical_boilerplate():
    packet = create_deep_reasoning_packet(
        "Spec KVS OAuth local test plan",
        known_facts=["task_id=t_risk_calibration"],
        assumptions=["read-only planning local worktree only"],
        lane=AutonomyLane.AUTO_CONTINUE,
    )

    item = build_inbox_items(packets=[packet])[0]

    assert item.risk_level in {"low", "moderate"}
    assert "payment" not in item.risk_reason.casefold()
    assert "physical-world" not in item.risk_reason.casefold()
    assert "credential or oauth handling" in item.risk_reason.casefold()
    assert "read-only planning" in item.risk_reason.casefold()


def test_kanban_dispatch_risk_reason_does_not_invent_money_legal_or_device_categories():
    packet = create_research_first_packet(
        "Phase A MVP: Implement Kanban dispatch preview, receipt, and explicit run gate",
        "kanban dispatch preview receipt run gate",
        hard_gates=["Review the research packet and choose keep, revise, or defer."],
        lane=AutonomyLane.APPROVAL_CARD,
    )
    packet.known_facts = f"{packet.known_facts}\n- task_id=t_dispatch_reason"

    item = build_inbox_items(packets=[packet])[0]
    reason = item.risk_reason.casefold()

    assert item.risk_level in {"low", "moderate", "approval-gated"}
    assert "payment data" not in reason
    assert "payroll" not in reason
    assert "legal" not in reason
    assert "tax" not in reason
    assert "compliance" not in reason
    assert "hr data" not in reason
    assert "customer data" not in reason
    assert "staff data" not in reason
    assert "physical-world device control" not in reason


def test_kanban_dispatch_card_uses_specific_local_approval_gate_risk_reason():
    packet = create_research_first_packet(
        "Phase A MVP: Implement Kanban dispatch preview, receipt, and explicit run gate",
        (
            "Local worktree-scoped preview/report task. No production, payment, customer, "
            "physical-world, runtime, cron, MCP, or service mutation is approved."
        ),
        hard_gates=["Approve local worktree continuation, request revisions, or defer."],
        lane=AutonomyLane.APPROVAL_CARD,
    )
    packet.known_facts = f"{packet.known_facts}\n- task_id=t_dispatch_reason"

    item = build_inbox_items(packets=[packet])[0]
    reason = item.risk_reason.casefold()

    assert item.risk_level == "moderate"
    assert "local/worktree-scoped implementation or approval-gate work" in reason
    assert "no production, payment, customer, physical-world, runtime, cron, mcp, or service mutation is approved" in reason
    assert "requires nick-visible handling before any live change" not in reason
    assert "physical-world device control" not in reason


def test_production_payment_physical_boilerplate_only_appears_with_domain_evidence():
    local_packet = create_deep_reasoning_packet(
        "Local Kanban dispatch preview",
        known_facts=[
            "task_id=t_local_dispatch",
            "Local worktree preview only; no production, payment, or physical-world mutation is approved.",
        ],
        lane=AutonomyLane.APPROVAL_CARD,
    )
    payment_packet = create_deep_reasoning_packet(
        "Resolve payment device approval gate",
        known_facts=["task_id=t_payment_device", "payment terminal physical device control approval required"],
        lane=AutonomyLane.APPROVAL_CARD,
    )

    by_task = {item.linked_task_id: item for item in build_inbox_items(packets=[local_packet, payment_packet])}
    local_item = by_task["t_local_dispatch"]
    payment_item = by_task["t_payment_device"]

    assert "payment data" not in local_item.risk_reason.casefold()
    assert "physical-world device control" not in local_item.risk_reason.casefold()
    assert "payment data" in payment_item.risk_reason.casefold()
    assert "physical-world device control" in payment_item.risk_reason.casefold()
    assert payment_item.risk_level == "high"


def test_nick_time_estimates_vary_by_action_type():
    credential = _contract_card(
        "Needs Nick",
        1,
        lane=AutonomyLane.ASK_NICK,
        title="Provide missing API key for OAuth login",
        nick_action="Provide the missing API credential or confirm Hermes should skip.",
    )
    prototype = _contract_card(
        "Ready to Review",
        2,
        title="Review prototype static report",
        nick_action="Review the prototype report and choose keep, revise, or defer.",
    )
    production = _contract_card(
        "Needs Nick",
        3,
        lane=AutonomyLane.ASK_NICK,
        title="Resolve KVS production customer payment issue",
        nick_action="Choose production remediation, defer, or retire.",
    )
    cleanup = _contract_card(
        "Optional Cleanup",
        4,
        lane=AutonomyLane.AUTO_CONTINUE,
        title="Paused cron cleanup decision",
        nick_action=None,
    )

    estimates = {
        nick_time_estimate_label(credential),
        nick_time_estimate_label(prototype),
        nick_time_estimate_label(production),
        nick_time_estimate_label(cleanup),
    }

    assert estimates == {"10-20 minutes", "5-10 minutes", "15-30 minutes", "2-5 minutes"}


def test_google_workspace_tls_runtime_reason_does_not_invent_legal_or_hr_categories():
    packet = create_deep_reasoning_packet(
        "Google Workspace venv trust-store hygiene for TLS ECDSA transition",
        known_facts=["task_id=t_tls_reason", "runtime trust-store hygiene only"],
        lane=AutonomyLane.APPROVAL_CARD,
    )

    item = build_inbox_items(packets=[packet])[0]
    reason = item.risk_reason.casefold()

    assert item.risk_level in {"moderate", "approval-gated"}
    assert "runtime work" in reason
    assert "legal" not in reason
    assert "tax" not in reason
    assert "compliance" not in reason
    assert "hr data" not in reason
    assert "payment" not in reason
    assert "payroll" not in reason
    assert "physical-world" not in reason
    assert "device" not in reason


def test_acceptance_validator_fails_previous_bad_pattern_and_passes_corrected_pattern():
    bad_items = [
        _contract_card(
            "Needs Nick",
            idx,
            lane=AutonomyLane.ASK_NICK,
            tier="P0 Nick blocker / missing credential / explicit approval needed",
            nick_action="paused",
        )
        for idx in range(10)
    ]
    for item in bad_items:
        item.roi_score = 999
        item.highest_roi_reason = "Max score tie-breaker selected this item."
    bad_items[0].title = "KVS production OAuth credential"
    bad_items[0].hermes_already_did = "Machine health detail retained in appendix/raw JSON."
    bad_items[0].linked_workspace_path = "/opt/data/kanban/workspaces/t_bad"
    bad_items[1].concern_key = bad_items[0].concern_key = "kvs_commerce_oauth"
    bad_items[0].user_visible_risk = "medium"
    bad_items[0].risk_level = "medium"
    bad_items[0].risk_reason = "medium risk"
    bad_views = {
        "executive_view": {
            "highest_roi": bad_items[0],
            "primary_cards": bad_items,
            "buckets": {"Needs Nick": bad_items},
        }
    }

    errors = validate_executive_inbox_contract(bad_views)
    good_item = _contract_card(
        "Needs Nick",
        1,
        lane=AutonomyLane.ASK_NICK,
        tier="P0 Nick blocker / missing credential / explicit approval needed",
        nick_action="Approve the isolated worktree plan, request revisions, or defer.",
    )
    good_views = build_executive_inbox_views([good_item])

    assert errors
    assert any("Highest ROI reason" in error for error in errors)
    assert any("Visible P0" in error for error in errors)
    assert any("Needs Nick action" in error for error in errors)
    assert any("medium/moderate" in error for error in errors)
    assert any("placeholder" in error for error in errors)
    assert any("legacy" in error for error in errors)
    assert any("Concern key" in error for error in errors)
    assert validate_executive_inbox_contract(good_views) == []
    assert_executive_inbox_contract(good_views)
    with pytest.raises(ValueError):
        assert_executive_inbox_contract(bad_views)


def test_links_under_symlinked_allowed_root_render_as_available(tmp_path, monkeypatch):
    from hermes_cli.autonomy import inbox as inbox_module

    real_root = tmp_path / "volume" / "HermesProjects"
    workspace = real_root / "repos" / "demo"
    workspace.mkdir(parents=True)
    link_root = tmp_path / "home" / "HermesProjects"
    link_root.parent.mkdir(parents=True)
    link_root.symlink_to(real_root)
    monkeypatch.setattr(inbox_module, "ALLOWED_EXECUTIVE_LINK_ROOTS", (link_root,))

    item = _contract_card(
        "Ready to Review",
        1,
        title="Local review under symlinked root",
        linked_task_id="t_symlink_link",
    )
    item.linked_workspace_path = str(link_root / "repos" / "demo")

    markdown = render_nick_inbox_markdown([item])

    assert f"workspace={item.linked_workspace_path}" in markdown


def _failing_cron(streak: int) -> JobHealth:
    from hermes_cli.autonomy.cron_health import job_health_from_record

    return job_health_from_record(
        {
            "id": f"job_streak_{streak}",
            "name": "Nightly catalog refresh",
            "enabled": True,
            "last_status": "error",
            "failure_streak": streak,
        }
    )


def test_repeatedly_failing_cron_job_outranks_a_one_off_failure():
    one_off = item_from_job_health(_failing_cron(1))
    broken = item_from_job_health(_failing_cron(8))

    assert broken.roi_score > one_off.roi_score
    assert broken.why_it_matters == "This job failed its last 8 runs in a row, so it is not doing its work."
    assert broken.nick_needs_to_do.startswith("Decide whether to repair, pause, or retire this job")
    assert one_off.why_it_matters == "Cron failures can create stale or noisy autonomy signals."
    # Still a review card: deciding is Nick's, mutating cron needs approval.
    assert broken.bucket == "Ready to Review"
    assert broken.constraints == "Approval required before cron mutation."


def test_cron_failure_streak_weight_is_capped():
    """A job that failed for months must not swamp every other card."""
    three = item_from_job_health(_failing_cron(3))
    thousands = item_from_job_health(_failing_cron(4102))

    assert thousands.roi_score == pytest.approx(three.roi_score, abs=1.0)
    assert thousands.why_it_matters == "This job failed its last 4102 runs in a row, so it is not doing its work."


# ── delivery errors caused by configuration ──────────────────────────────────

TELEGRAM_OFF = "platform 'telegram' not configured/enabled"


def _undeliverable_cron(job_id: str, name: str, error: str) -> JobHealth:
    from hermes_cli.autonomy.cron_health import job_health_from_record

    return job_health_from_record(
        {
            "id": job_id,
            "name": name,
            "enabled": True,
            "last_status": "ok",
            "last_delivery_error": error,
        }
    )


def test_misconfigured_delivery_ranks_like_a_repeated_failure_and_says_why():
    misconfigured = item_from_job_health(_undeliverable_cron("job_a", "Nightly catalog refresh", TELEGRAM_OFF))
    transient = item_from_job_health(
        _undeliverable_cron("job_a", "Nightly catalog refresh", "telegram send timed out after 30s")
    )
    broken = item_from_job_health(_failing_cron(8))

    assert misconfigured.roi_score > transient.roi_score
    assert misconfigured.roi_score == pytest.approx(broken.roi_score, abs=1.0)
    assert misconfigured.why_it_matters == (
        "Every run drops this job's output: platform 'telegram' not configured/enabled. "
        "That lasts until the platform is set up again or the job gets a new target."
    )
    assert misconfigured.nick_needs_to_do == (
        "Decide whether to restore the delivery platform, retarget this job, or retire it."
    )
    assert transient.why_it_matters == "Cron failures can create stale or noisy autonomy signals."
    assert transient.nick_needs_to_do.startswith("Review Hermes' cron hygiene proposal")
    for item in (misconfigured, transient):
        assert item.bucket == "Ready to Review"
        assert item.constraints == "Approval required before cron mutation."


def test_jobs_sharing_a_delivery_misconfiguration_become_one_card():
    jobs = [
        _undeliverable_cron("job_c", "KVS missing cash-close watchdog", TELEGRAM_OFF),
        _undeliverable_cron("job_a", "GST readiness watch", TELEGRAM_OFF),
        _undeliverable_cron("job_b", "Spam and phishing watch", TELEGRAM_OFF),
        _undeliverable_cron("job_d", "Weekly digest", "no delivery target resolved for deliver=origin"),
        _undeliverable_cron("job_e", "Price watch", "telegram send timed out after 30s"),
    ]

    items = build_inbox_items(job_health=jobs)
    by_task = {item.linked_task_id: item for item in items}

    group = by_task["cron-delivery:platform-telegram-not-configured-enabled"]
    assert group.title == (
        "Cron hygiene: 3 jobs cannot deliver their output (platform 'telegram' not configured/enabled)"
    )
    assert group.hermes_already_did == (
        "Found 3 enabled cron jobs whose delivery fails for the same configuration reason: "
        "GST readiness watch, KVS missing cash-close watchdog, Spam and phishing watch."
    )
    assert group.nick_needs_to_do == (
        "Decide whether to restore the delivery platform, retarget these jobs, or retire them."
    )
    assert group.bucket == "Ready to Review"
    assert group.constraints == "Approval required before cron mutation."
    # The grouped jobs get no card of their own; a lone misconfiguration and a
    # transient error keep theirs.
    assert sorted(by_task) == ["cron-delivery:platform-telegram-not-configured-enabled", "cron:job_d", "cron:job_e"]
    assert by_task["cron:job_d"].roi_score > by_task["cron:job_e"].roi_score


def test_delivery_group_card_caps_the_job_list():
    jobs = [_undeliverable_cron(f"job_{n:02d}", f"Watcher {n:02d}", TELEGRAM_OFF) for n in range(10)]

    (group,) = build_inbox_items(job_health=jobs)

    assert group.title.startswith("Cron hygiene: 10 jobs cannot deliver their output")
    assert group.hermes_already_did.endswith("Watcher 06, Watcher 07, and 2 more.")
    assert "Watcher 08" not in group.hermes_already_did


def test_delivery_group_card_passes_the_executive_contract():
    jobs = [_undeliverable_cron(f"job_{n}", f"Watcher {n}", TELEGRAM_OFF) for n in range(3)]

    views = build_executive_inbox_views(build_inbox_items(job_health=jobs))

    assert validate_executive_inbox_contract(views) == []
    (card,) = views["executive_view"]["primary_cards"]
    assert card.title.startswith("Cron hygiene: 3 jobs cannot deliver their output")


# ── last_error on failed cron cards ──────────────────────────────────────────


def _failing_cron_with_error(error: str | None, streak: int = 8) -> JobHealth:
    from hermes_cli.autonomy.cron_health import job_health_from_record

    return job_health_from_record(
        {
            "id": "job_err",
            "name": "Nightly catalog refresh",
            "enabled": True,
            "last_status": "error",
            "failure_streak": streak,
            "last_error": error,
        }
    )


def test_failed_cron_card_quotes_the_last_error():
    item = item_from_job_health(_failing_cron_with_error("Script exited with code 1\nstdout:\nhost tracklist pull failed"))

    assert item.why_it_matters == (
        "This job failed its last 8 runs in a row, so it is not doing its work. "
        "Last error: Script exited with code 1; host tracklist pull failed"
    )


def test_last_error_does_not_move_rank_or_concern():
    # Words that would match the hermes-runtime concern heuristic and the
    # high-impact scoring terms if they were scored.
    noisy = item_from_job_health(_failing_cron_with_error("hermes runtime python source repair failed for kvs payment"))
    plain = item_from_job_health(_failing_cron_with_error(None))

    assert "Last error: hermes runtime" in noisy.why_it_matters
    assert plain.why_it_matters == "This job failed its last 8 runs in a row, so it is not doing its work."
    assert noisy.roi_score == plain.roi_score
    assert noisy.priority_tier == plain.priority_tier
    assert noisy.concern_key == plain.concern_key == "cron-job-err"


@pytest.mark.parametrize(
    "error",
    ["worker pid 4242 exited", "result was not recorded", "see raw status dump", "process text truncated"],
)
def test_last_error_with_banned_copy_is_left_off_the_card(error):
    item = item_from_job_health(_failing_cron_with_error(error))

    assert item.why_it_matters == "This job failed its last 8 runs in a row, so it is not doing its work."
