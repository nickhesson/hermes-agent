"""Read-only cron inventory normalization for autonomy reports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hermes_cli.autonomy.models import AutonomyLane, JobHealth
from hermes_cli.autonomy.sanitizer import redact_text


_SENSITIVE_WORDS = {
    "kvs": "business",
    "lightspeed": "business",
    "ecwid": "business",
    "pos": "business",
    "customer": "business",
    "staff": "business",
    "rachio": "physical",
    "sprinkler": "physical",
    "home assistant": "physical",
    "restart": "runtime",
    "mcp": "runtime",
    "gateway": "runtime",
    "deploy": "production",
    "production": "production",
}
_SUCCESS_STATUSES = {"ok", "success", "succeeded", "pass", "passed", "complete", "completed"}
_IN_PROGRESS_STATUSES = {"pending", "queued", "scheduled", "running", "started", "in_progress", "in-progress"}
_FAILURE_STATUSES = {"fail", "failed", "failure", "error", "errored", "timeout", "timed_out", "cancelled", "canceled"}
# A job that failed this many runs in a row is broken, not flaky.  Matches the
# kanban signal threshold (3 consecutive failures -> error severity).
REPEATED_FAILURE_STREAK = 3
# Delivery errors caused by configuration, not by a passing outage.  The
# scheduler raises these on every run until the job's delivery target or the
# platform's config changes, so the job's output is dropped every time even
# though its own runs succeed.
_CONFIG_DELIVERY_ERROR_MARKERS = (
    "not configured/enabled",
    "has no gateway credentials configured",
    "no delivery target resolved",
    "[blocked_config]",
)
_DELIVERY_REASON_MAX_CHARS = 160
_ERROR_SUMMARY_MAX_CHARS = 200
# Lines in a failed script's output that say nothing about the failure:
# stream labels, and the heavy-job queue's admission chatter.
_ERROR_LABEL_LINES = {"stdout:", "stderr:"}
_ERROR_NOISE_PREFIXES = ("resource-run:",)


def jobs_file_for_profile(profile_path: str | Path) -> Path:
    return Path(profile_path).expanduser() / "cron" / "jobs.json"


def _load_jobs_json(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        jobs = data.get("jobs", [])
    elif isinstance(data, list):
        jobs = data
    else:
        return []
    return [job for job in jobs if isinstance(job, dict)]


def _schedule(job: dict[str, Any]) -> str | None:
    schedule = job.get("schedule")
    if isinstance(schedule, dict):
        return job.get("schedule_display") or schedule.get("value") or schedule.get("type")
    return job.get("schedule_display") or (str(schedule) if schedule else None)


def _deliver(job: dict[str, Any]) -> str | None:
    deliver = job.get("deliver")
    if isinstance(deliver, list):
        return ", ".join(str(item) for item in deliver)
    if deliver is None:
        return None
    return str(deliver)


def _sensitivity(job: dict[str, Any]) -> str:
    text = " ".join(
        str(job.get(key) or "")
        for key in ("name", "prompt", "script", "workdir", "last_error", "last_delivery_error")
    ).casefold()
    for word, sensitivity in _SENSITIVE_WORDS.items():
        if word in text:
            return sensitivity
    return "local"


def _hygiene_status(job: dict[str, Any]) -> str:
    if not job.get("enabled", True):
        return "paused"
    if job.get("last_delivery_error"):
        return "delivery_error"
    last_status = str(job.get("last_status") or "").lower()
    if last_status in _FAILURE_STATUSES:
        return "last_run_failed"
    if last_status in _SUCCESS_STATUSES or last_status in _IN_PROGRESS_STATUSES:
        return "healthy"
    # Unknown scheduler states should not create failure cards unless they are
    # explicitly known failure words. The raw status remains on JobHealth.
    return "healthy"


def _failure_streak(job: dict[str, Any]) -> int:
    """Consecutive failed runs from the scheduler's ``failure_streak`` field.

    Older schedulers do not write it; anything missing or malformed is 0.
    """
    value = job.get("failure_streak")
    if isinstance(value, bool):
        return 0
    try:
        streak = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, streak)


def config_delivery_reason(error: object) -> str | None:
    """Return a configuration-caused delivery error as one short line, else None.

    Transient delivery failures (timeouts, rate limits) return None: they may
    clear on the next run.
    """
    if not isinstance(error, str):
        return None
    line = " ".join(error.split())
    folded = line.casefold()
    if not any(marker in folded for marker in _CONFIG_DELIVERY_ERROR_MARKERS):
        return None
    if len(line) > _DELIVERY_REASON_MAX_CHARS:
        line = line[: _DELIVERY_REASON_MAX_CHARS - 3].rstrip() + "..."
    return line


def error_summary(error: object) -> str | None:
    """Return why the last run failed as one short, redacted line, else None."""
    if not isinstance(error, str):
        return None
    parts: list[str] = []
    for raw in (redact_text(error) or "").splitlines():
        line = " ".join(raw.replace("**", "").split()).rstrip(";").strip()
        folded = line.casefold()
        if not line or folded in _ERROR_LABEL_LINES or folded.startswith(_ERROR_NOISE_PREFIXES):
            continue
        parts.append(line)
    if not parts:
        return None
    summary = "; ".join(parts)
    if len(summary) > _ERROR_SUMMARY_MAX_CHARS:
        summary = summary[: _ERROR_SUMMARY_MAX_CHARS - 3].rstrip() + "..."
    return summary


def _display_name(job: dict[str, Any], job_id: str) -> str:
    raw = str(job.get("name") or job.get("prompt") or job_id).strip() or job_id
    return f"{raw[:77]}..." if len(raw) > 80 else raw


def job_health_from_record(job: dict[str, Any]) -> JobHealth:
    job_id = str(job.get("id") or job.get("job_id") or "unknown")
    name = _display_name(job, job_id)
    sensitivity = _sensitivity(job)
    hygiene = _hygiene_status(job)
    lane = AutonomyLane.APPROVAL_CARD if sensitivity in {"business", "physical", "runtime", "production"} else AutonomyLane.AUTO_CONTINUE
    if hygiene in {"delivery_error", "last_run_failed"}:
        lane = AutonomyLane.APPROVAL_CARD
    streak = _failure_streak(job) if hygiene == "last_run_failed" else 0
    notes = None
    if hygiene != "healthy":
        notes = f"Cron hygiene status: {hygiene}"
        if streak >= REPEATED_FAILURE_STREAK:
            notes += f"; repeated failure: the last {streak} runs failed"
        elif streak >= 2:
            notes += f"; the last {streak} runs failed"
        elif hygiene == "delivery_error" and config_delivery_reason(job.get("last_delivery_error")):
            notes += "; delivery is misconfigured, so every run's output is dropped"
    return JobHealth(
        job_id=job_id,
        name=name,
        enabled=bool(job.get("enabled", True)),
        state=job.get("state"),
        schedule=_schedule(job),
        deliver=_deliver(job),
        last_run_at=job.get("last_run_at"),
        last_status=job.get("last_status"),
        last_delivery_error=job.get("last_delivery_error"),
        lane=lane,
        sensitivity=sensitivity,
        hygiene_status=hygiene,
        notes=notes,
        failure_streak=streak,
        last_error=error_summary(job.get("last_error")) if hygiene == "last_run_failed" else None,
    )


def read_cron_job_health(
    *,
    profile_path: str | Path | None = None,
    jobs_file: str | Path | None = None,
) -> list[JobHealth]:
    path = Path(jobs_file).expanduser() if jobs_file else None
    if path is None:
        if profile_path is None:
            try:
                from hermes_constants import get_hermes_home

                path = get_hermes_home() / "cron" / "jobs.json"
            except Exception:
                return []
        else:
            path = jobs_file_for_profile(profile_path)
    return [job_health_from_record(job) for job in _load_jobs_json(path)]
