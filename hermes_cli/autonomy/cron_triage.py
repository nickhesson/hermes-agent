"""Read-only cron triage: failing jobs grouped by the cause they share.

Triage by hand means reading ``cron/jobs.json`` job by job.  When one
platform goes away, a dozen jobs fail in a dozen different wordings, and
the shared cause is easy to miss.  This module groups the enabled jobs that
need attention by cause, and lists every platform the profile's config turns
off together with the enabled jobs that still deliver to it or name it in
their errors.

It reads the profile's ``cron/jobs.json`` and ``config.yaml`` and writes
nothing.  Output text is redacted; config values other than a platform's
``enabled`` flag are never read into the result.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hermes_cli.autonomy.cron_health import (
    _load_jobs_json,
    config_delivery_reason,
    error_summary,
    job_health_from_record,
    jobs_file_for_profile,
)
from hermes_cli.autonomy.models import JobHealth
from hermes_cli.autonomy.sanitizer import redact_text

# Messaging platforms a cron job can deliver to.
PLATFORMS = (
    "bluebubbles",
    "discord",
    "email",
    "imessage",
    "matrix",
    "mattermost",
    "photon",
    "signal",
    "slack",
    "sms",
    "telegram",
    "whatsapp",
)
# Volatile parts of an error that differ run to run but not cause to cause.
_VOLATILE_PATTERNS = (
    (re.compile(r"\b\d{8}T\d{6}(?:-[0-9a-f]+)?\b"), "<run>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ][0-9:.+-]+\b"), "<time>"),
    (re.compile(r"(?<![\w/])/[^\s;,'\"]+"), "<path>"),
    (re.compile(r"\b[0-9a-f]{8,}\b"), "<id>"),
    (re.compile(r"\b\d+\b"), "<n>"),
)


def platform_states(config: Any) -> dict[str, bool]:
    """Return each platform's explicit ``enabled`` flag from a profile config.

    ``platforms.<name>.enabled`` wins over a top-level ``<name>.enabled``.
    Platforms without an explicit boolean are left out.
    """
    if not isinstance(config, dict):
        return {}
    nested = config.get("platforms") if isinstance(config.get("platforms"), dict) else {}
    states: dict[str, bool] = {}
    for name in PLATFORMS:
        for block in (config.get(name), nested.get(name)):
            if isinstance(block, dict) and isinstance(block.get("enabled"), bool):
                states[name] = block["enabled"]
    return states


def delivery_platforms(deliver: object) -> set[str]:
    """Platforms named by a job's ``deliver`` value, e.g. ``telegram:123,local``."""
    if isinstance(deliver, (list, tuple)):
        parts = [str(item) for item in deliver]
    elif deliver:
        parts = str(deliver).split(",")
    else:
        parts = []
    names = {part.strip().split(":", 1)[0].casefold() for part in parts}
    return {name for name in names if name in PLATFORMS}


def _mentions(text: str, platform: str) -> bool:
    # Letters-only boundaries: "lucy_telegram_not_connected" names telegram.
    return re.search(rf"(?<![a-z]){platform}(?![a-z])", text) is not None


def normalize_cause(text: str) -> str:
    """Strip run ids, timestamps, paths and numbers so one cause groups once."""
    normalized = text
    for pattern, replacement in _VOLATILE_PATTERNS:
        normalized = pattern.sub(replacement, normalized)
    return " ".join(normalized.split())


def _job_entry(job: JobHealth) -> dict[str, Any]:
    return {
        "id": job.job_id,
        "name": redact_text(job.name) or job.job_id,
        "failure_streak": job.failure_streak,
        "deliver": redact_text(job.deliver),
        "last_run_at": job.last_run_at,
    }


def _cause(job: JobHealth, record: dict[str, Any]) -> tuple[str, str, str]:
    """Return (kind, grouping key, example text) for a job that needs attention."""
    if job.hygiene_status == "delivery_error":
        reason = config_delivery_reason(record.get("last_delivery_error"))
        if reason:
            text = redact_text(reason) or reason
            return "delivery_misconfigured", normalize_cause(text), text
        text = error_summary(record.get("last_delivery_error")) or "delivery failed"
        return "delivery_failed", normalize_cause(text), text
    text = job.last_error or "no error recorded"
    return "run_failed", normalize_cause(text), text


def triage_records(records: list[dict[str, Any]], config: Any = None) -> dict[str, Any]:
    """Group enabled jobs that need attention by cause; flag disabled platforms."""
    enabled = [record for record in records if record.get("enabled", True)]
    healths = [(job_health_from_record(record), record) for record in enabled]
    attention = [(job, record) for job, record in healths if job.hygiene_status in {"delivery_error", "last_run_failed"}]

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for job, record in attention:
        kind, key, example = _cause(job, record)
        group = groups.setdefault((kind, key), {"kind": kind, "cause": example, "jobs": []})
        group["jobs"].append(_job_entry(job))
    causes = sorted(
        groups.values(),
        key=lambda group: (
            -len(group["jobs"]),
            -max(job["failure_streak"] for job in group["jobs"]),
            group["cause"].casefold(),
        ),
    )
    for group in causes:
        group["jobs"].sort(key=lambda job: (-job["failure_streak"], job["name"].casefold()))

    states = platform_states(config)
    platforms_off: list[dict[str, Any]] = []
    for name in sorted(platform for platform, on in states.items() if not on):
        delivering, naming = [], []
        for job, record in healths:
            if name in delivery_platforms(record.get("deliver")):
                delivering.append(_job_entry(job))
                continue
            errors = " ".join(
                str(record.get(key) or "") for key in ("last_error", "last_delivery_error")
            ).casefold()
            if _mentions(errors, name):
                naming.append(_job_entry(job))
        if delivering or naming:
            # Counted from the delivery errors themselves: a job can reach the
            # platform through a target like `origin` that does not name it.
            undeliverable = sum(
                1
                for job, record in healths
                if job.hygiene_status == "delivery_error"
                and (
                    name in delivery_platforms(record.get("deliver"))
                    or _mentions(str(record.get("last_delivery_error") or "").casefold(), name)
                )
            )
            platforms_off.append(
                {
                    "platform": name,
                    "jobs_delivering_to_it": sorted(delivering, key=lambda job: job["name"].casefold()),
                    "already_undeliverable": undeliverable,
                    "failing_jobs_naming_it": sorted(naming, key=lambda job: job["name"].casefold()),
                }
            )

    return {
        "jobs_total": len(records),
        "jobs_enabled": len(enabled),
        "jobs_needing_attention": len(attention),
        "platforms_off": platforms_off,
        "causes": causes,
    }


def triage_profile(profile_path: str | Path) -> dict[str, Any]:
    profile = Path(profile_path).expanduser()
    records = _load_jobs_json(jobs_file_for_profile(profile))
    config: Any = None
    config_path = profile / "config.yaml"
    if config_path.exists():
        try:
            import yaml

            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except Exception:
            config = None
    return triage_records(records, config)


_KIND_LABELS = {
    "delivery_misconfigured": "cannot deliver",
    "delivery_failed": "delivery failed",
    "run_failed": "failing",
}


def _names(jobs: list[dict[str, Any]], limit: int = 6) -> str:
    shown = [f"{job['name']} ({job['id']})" for job in jobs[:limit]]
    if len(jobs) > limit:
        shown.append(f"and {len(jobs) - limit} more")
    return ", ".join(shown)


def render_triage_text(report: dict[str, Any], *, profile_name: str) -> str:
    lines = [
        f"Cron triage for {profile_name}: {report['jobs_enabled']} enabled jobs, "
        f"{report['jobs_needing_attention']} need attention.",
    ]
    if report["platforms_off"]:
        lines += ["", "Platforms turned off in config that enabled jobs still depend on:"]
        for entry in report["platforms_off"]:
            delivering = entry["jobs_delivering_to_it"]
            naming = entry["failing_jobs_naming_it"]
            lines.append(
                f"  {entry['platform']}: {len(delivering)} jobs deliver to it "
                f"({entry['already_undeliverable']} already failed delivery); "
                f"{len(naming)} other jobs name it in their errors."
            )
            if delivering:
                lines.append(f"    deliver to it: {_names(delivering)}")
            if naming:
                lines.append(f"    name it: {_names(naming)}")
    if report["causes"]:
        lines += ["", "Causes, most jobs first:"]
        for group in report["causes"]:
            count = len(group["jobs"])
            longest = max(job["failure_streak"] for job in group["jobs"])
            streak = f", up to {longest} runs in a row" if longest >= 2 else ""
            label = _KIND_LABELS.get(group["kind"], group["kind"])
            lines.append(f"  {count} {'job' if count == 1 else 'jobs'} {label}{streak}: {group['cause']}")
            lines.append(f"    {_names(group['jobs'])}")
    else:
        lines += ["", "No enabled job is failing or undeliverable."]
    return "\n".join(lines) + "\n"
