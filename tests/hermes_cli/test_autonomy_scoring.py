from __future__ import annotations

import pytest

from hermes_cli.autonomy.models import ActionClass, AutonomyLane
from hermes_cli.autonomy.scoring import (
    classify_autonomy_lane,
    compute_roi_score,
    should_deep_reason,
    should_research_first,
)


def test_roi_scoring_is_deterministic():
    first = compute_roi_score(5, 4, 3, 2, 2, 1.5, 2)
    second = compute_roi_score(5, 4, 3, 2, 2, 1.5, 2)

    assert first == second == 20.0


@pytest.mark.parametrize(
    "action_class",
    [
        ActionClass.CONFIG_CHANGE,
        ActionClass.RUNTIME_CONFIG,
        ActionClass.CRON_CHANGE,
        ActionClass.MCP_RELOAD,
        ActionClass.SERVICE_RESTART,
        ActionClass.DATABASE_MIGRATION,
        ActionClass.PRODUCTION_WRITE,
        ActionClass.KVS_PRODUCTION,
        ActionClass.POS_OR_SOURCE_OF_TRUTH,
        ActionClass.PHYSICAL_WORLD,
    ],
)
def test_gated_action_classes_require_approval(action_class):
    assert (
        classify_autonomy_lane(
            action_class,
            risk=1,
            requires_secret=False,
            touches_runtime=False,
            touches_production=False,
            physical_world=False,
            failure_count=0,
        )
        == AutonomyLane.APPROVAL_CARD
    )


def test_secret_or_business_decision_asks_nick():
    assert (
        classify_autonomy_lane(
            ActionClass.SECRET_OR_AUTH,
            risk=1,
            requires_secret=True,
            touches_runtime=False,
            touches_production=False,
            physical_world=False,
            failure_count=0,
        )
        == AutonomyLane.ASK_NICK
    )


def test_three_failures_blocks_lane():
    assert (
        classify_autonomy_lane(
            ActionClass.READ_ONLY,
            risk=1,
            requires_secret=False,
            touches_runtime=False,
            touches_production=False,
            physical_world=False,
            failure_count=3,
        )
        == AutonomyLane.BLOCKED
    )


def test_deep_reasoning_triggers_on_two_failures():
    assert should_deep_reason(
        confidence=0.95,
        failure_count=2,
        source_conflict=False,
        touches_sensitive=False,
        patch_file_count=1,
        tests_failed=False,
        user_requested=False,
    )


def test_external_api_keywords_trigger_research_first():
    assert should_research_first("Build an OAuth sync for the OpenAI API", "Hermes", [])
    assert should_research_first("Check Shopify-like ecommerce behavior", None, ["Ecwid"])


def test_known_external_services_do_not_trigger_without_text_match():
    assert not should_research_first("Write local markdown notes", "Hermes", ["Ecwid"])
