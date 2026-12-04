from __future__ import annotations

from hermes_cli.autonomy.cron_health import config_delivery_reason, error_summary, job_health_from_record
from hermes_cli.autonomy.models import AutonomyLane


def test_cron_health_treats_in_progress_statuses_as_healthy():
    for status in ("pending", "queued", "running", "in_progress"):
        health = job_health_from_record(
            {
                "id": f"job_{status}",
                "name": "Routine local watcher",
                "enabled": True,
                "last_status": status,
            }
        )

        assert health.hygiene_status == "healthy"
        assert health.lane == AutonomyLane.AUTO_CONTINUE


def test_cron_health_explicit_failure_statuses_create_review_cards():
    health = job_health_from_record(
        {
            "id": "job_failed",
            "name": "Routine local watcher",
            "enabled": True,
            "last_status": "failed",
        }
    )

    assert health.hygiene_status == "last_run_failed"
    assert health.lane == AutonomyLane.APPROVAL_CARD


def test_cron_health_uses_bounded_prompt_fallback_name():
    prompt = "Summarize a very long local feed. " * 10

    health = job_health_from_record({"id": "job_prompt_only", "prompt": prompt, "enabled": True})

    assert health.name.endswith("...")
    assert len(health.name) == 80


def test_cron_health_keeps_sensitive_jobs_approval_gated_even_when_healthy():
    health = job_health_from_record(
        {
            "id": "job_kvs",
            "name": "KVS daily briefing watcher",
            "enabled": True,
            "last_status": "success",
        }
    )

    assert health.hygiene_status == "healthy"
    assert health.sensitivity == "business"
    assert health.lane == AutonomyLane.APPROVAL_CARD


# ── failure_streak: consecutive failed runs recorded by the scheduler ──────

import pytest

from hermes_cli.autonomy.cron_health import REPEATED_FAILURE_STREAK
from hermes_cli.autonomy.signals import signal_from_job_health


def _failed_job(**extra):
    record = {"id": "job_x", "name": "Routine local watcher", "enabled": True, "last_status": "error"}
    record.update(extra)
    return record


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 0), (0, 0), (1, 1), (8, 8), ("12", 12), (-4, 0), ("n/a", 0), (True, 0), ([3], 0)],
)
def test_cron_health_reads_failure_streak_defensively(raw, expected):
    record = _failed_job() if raw is None else _failed_job(failure_streak=raw)

    assert job_health_from_record(record).failure_streak == expected


def test_cron_health_notes_say_how_many_runs_failed():
    one = job_health_from_record(_failed_job(failure_streak=1))
    two = job_health_from_record(_failed_job(failure_streak=2))
    many = job_health_from_record(_failed_job(failure_streak=1559))

    assert one.notes == "Cron hygiene status: last_run_failed"
    assert two.notes == "Cron hygiene status: last_run_failed; the last 2 runs failed"
    assert many.notes == (
        "Cron hygiene status: last_run_failed; repeated failure: the last 1559 runs failed"
    )


def test_cron_health_ignores_streak_on_paused_and_healthy_jobs():
    paused = job_health_from_record(_failed_job(enabled=False, failure_streak=40))
    healthy = job_health_from_record(_failed_job(last_status="ok", failure_streak=40))

    assert paused.hygiene_status == "paused"
    assert paused.failure_streak == 0
    assert healthy.hygiene_status == "healthy"
    assert healthy.failure_streak == 0


def test_cron_signal_escalates_repeated_failures_like_kanban_tasks():
    flaky = signal_from_job_health(job_health_from_record(_failed_job(failure_streak=REPEATED_FAILURE_STREAK - 1)))
    broken = signal_from_job_health(job_health_from_record(_failed_job(failure_streak=REPEATED_FAILURE_STREAK)))

    assert flaky.severity == "warning"
    assert broken.severity == "error"
    assert broken.raw_json["failure_streak"] == REPEATED_FAILURE_STREAK


# ── delivery errors caused by configuration ──────────────────────────────────

TELEGRAM_OFF = "platform 'telegram' not configured/enabled"


def _undeliverable_job(error, **extra):
    record = {
        "id": "job_d",
        "name": "Routine local watcher",
        "enabled": True,
        "last_status": "ok",
        "last_delivery_error": error,
    }
    record.update(extra)
    return record


@pytest.mark.parametrize(
    "error",
    [
        TELEGRAM_OFF,
        "platform 'signal' not configured/enabled (moved to the signal plugin)",
        "delivery platform 'discord' has no gateway credentials configured (not connected)",
        "no delivery target resolved for deliver=origin",
        "[blocked_config] deliver target missing",
    ],
)
def test_config_delivery_reason_recognizes_scheduler_config_errors(error):
    assert config_delivery_reason(error) == error


@pytest.mark.parametrize(
    "error",
    [None, "", 42, "telegram send timed out after 30s", "HTTP 429 Too Many Requests", "connection reset by peer"],
)
def test_config_delivery_reason_ignores_transient_or_missing_errors(error):
    assert config_delivery_reason(error) is None


def test_config_delivery_reason_is_one_bounded_line():
    reason = config_delivery_reason("no delivery target resolved\nfor deliver=" + "x" * 400)

    assert "\n" not in reason
    assert len(reason) == 160
    assert reason.startswith("no delivery target resolved for deliver=")
    assert reason.endswith("...")


def test_cron_health_notes_say_misconfigured_delivery_drops_every_run():
    misconfigured = job_health_from_record(_undeliverable_job(TELEGRAM_OFF))
    transient = job_health_from_record(_undeliverable_job("telegram send timed out after 30s"))

    assert misconfigured.hygiene_status == "delivery_error"
    assert misconfigured.notes == (
        "Cron hygiene status: delivery_error; delivery is misconfigured, so every run's output is dropped"
    )
    assert transient.notes == "Cron hygiene status: delivery_error"


def test_cron_signal_escalates_misconfigured_delivery():
    misconfigured = signal_from_job_health(job_health_from_record(_undeliverable_job(TELEGRAM_OFF)))
    transient = signal_from_job_health(job_health_from_record(_undeliverable_job("telegram send timed out")))

    assert misconfigured.severity == "error"
    assert transient.severity == "warning"


# ── last_error: why the last run failed ──────────────────────────────────────


def test_error_summary_drops_stream_labels_and_queue_chatter():
    raw = (
        "Script exited with code 1\n"
        "stdout:\n"
        "resource-run: waiting: normal memory/load (settling)\n"
        "resource-run: admitted python3\n"
        "Hermes security coverage: findings; registry pairs checked: 221\n"
        "Report: /tmp/security-scan/latest.md\n"
    )

    assert error_summary(raw) == (
        "Script exited with code 1; Hermes security coverage: findings; registry pairs checked: 221; "
        "Report: /tmp/security-scan/latest.md"
    )


def test_error_summary_redacts_secrets_and_markdown():
    summary = error_summary("**Pull failed.** upstream said api_key=abc123SECRETvalue456 was rejected")

    assert summary == "Pull failed. upstream said [REDACTED] was rejected"


def test_error_summary_is_bounded():
    summary = error_summary("x" * 500)

    assert len(summary) == 200
    assert summary.endswith("...")


@pytest.mark.parametrize("raw", [None, "", 7, "stdout:\nresource-run: admitted python3\n"])
def test_error_summary_returns_none_without_a_reason(raw):
    assert error_summary(raw) is None


def test_cron_health_keeps_last_error_only_for_failed_runs():
    failed = job_health_from_record(_failed_job(last_error="Script exited with code 2\nstderr:\nroute not ready"))
    paused = job_health_from_record(_failed_job(enabled=False, last_error="route not ready"))
    healthy = job_health_from_record(_failed_job(last_status="ok", last_error="route not ready"))

    assert failed.last_error == "Script exited with code 2; route not ready"
    assert paused.last_error is None
    assert healthy.last_error is None
