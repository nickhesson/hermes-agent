from __future__ import annotations

from hermes_cli.autonomy.cron_health import job_health_from_record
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
