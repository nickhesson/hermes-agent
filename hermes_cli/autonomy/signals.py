"""Normalize autonomy-relevant source observations into signals."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass

from hermes_cli.autonomy.models import AutonomySignal, JobHealth
from hermes_cli.autonomy.cron_health import REPEATED_FAILURE_STREAK, config_delivery_reason
from hermes_cli.autonomy.sanitizer import SAFE_JOB_KEYS, SAFE_TASK_KEYS, redact_payload, redact_text

def _safe_job_payload(job: JobHealth) -> dict:
    payload = asdict(job) if is_dataclass(job) else dict(job)
    return redact_payload(payload, allowed_keys=SAFE_JOB_KEYS)

def signal_from_task(task: dict) -> AutonomySignal | None:
    status = str(task.get("status") or "").lower()
    failures = int(task.get("consecutive_failures") or 0)
    if status != "blocked" and failures < 2:
        return None
    signal_type = "repeated_failure" if failures >= 2 else "blocked_task"
    severity = "warning" if failures < 3 else "error"
    return AutonomySignal(
        source_kind="kanban",
        source_id=task.get("id"),
        source_path=redact_text(task.get("workspace_path")),
        signal_type=signal_type,
        title=redact_text(task.get("title") or task.get("id") or "Kanban task") or "Kanban task",
        body=redact_text(task.get("last_failure_error") or task.get("result") or task.get("body")),
        severity=severity,
        confidence=0.8,
        raw_json=redact_payload(task, allowed_keys=SAFE_TASK_KEYS),
    )

def _persistently_broken(job: JobHealth) -> bool:
    if job.failure_streak >= REPEATED_FAILURE_STREAK:
        return True
    return job.hygiene_status == "delivery_error" and config_delivery_reason(job.last_delivery_error) is not None

def signal_from_job_health(job: JobHealth) -> AutonomySignal | None:
    if job.hygiene_status == "healthy":
        return None
    return AutonomySignal(
        source_kind="cron",
        source_id=job.job_id,
        signal_type="cron_hygiene",
        title=redact_text(f"Cron hygiene: {job.name}") or "Cron hygiene",
        body=redact_text(job.notes or job.last_delivery_error or job.last_status),
        severity="error" if _persistently_broken(job) else "warning",
        confidence=0.75,
        raw_json=_safe_job_payload(job),
    )

def signals_from_tasks(tasks: list[dict]) -> list[AutonomySignal]:
    return [signal for task in tasks if (signal := signal_from_task(task)) is not None]

def signals_from_job_health(jobs: list[JobHealth]) -> list[AutonomySignal]:
    return [signal for job in jobs if (signal := signal_from_job_health(job)) is not None]
