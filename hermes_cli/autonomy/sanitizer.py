"""Secret-safe text and payload redaction for autonomy artifacts."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

_REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 _-]*PRIVATE KEY-----.*?-----END [A-Z0-9 _-]*PRIVATE KEY-----", re.I | re.S),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|AIza[0-9A-Za-z_-]{12,}|ya29\.[0-9A-Za-z_-]+|xox[baprs]-[0-9A-Za-z-]{12,})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)\s*[:=]\s*[^\s,;]+"),
)
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(password|passwd|pwd|secret|credential|token|api[_-]?key|private[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|authorization|bearer)"
)
LEGACY_PATH_REDACTION = "[LEGACY_PATH_REDACTED]"
_LEGACY_OPT_DATA_PATH_RE = re.compile(r"(?<![A-Za-z0-9_./-])/opt/data(?:/[^\s,;\])}\"']*)?")

SAFE_TASK_KEYS = {
    "id", "title", "status", "priority", "assignee", "created_at", "started_at",
    "completed_at", "finished_at", "workspace_kind", "workspace_path", "branch_name",
    "project_id", "tenant", "created_by", "consecutive_failures", "spawn_failures",
    "block_kind", "block_recurrences",
}
SAFE_JOB_KEYS = {
    "job_id", "name", "enabled", "state", "schedule", "deliver", "last_run_at",
    "last_status", "lane", "sensitivity", "hygiene_status", "failure_streak", "observed_at",
}

def redact_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    text = _LEGACY_OPT_DATA_PATH_RE.sub(LEGACY_PATH_REDACTION, text)
    for pattern in _REDACTION_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text

def redact_payload(value: Any, *, allowed_keys: set[str] | None = None) -> Any:
    if value is None:
        return None
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for key, item in value.items():
            key_s = str(key)
            if allowed_keys is not None and key_s not in allowed_keys:
                continue
            output[key_s] = "[REDACTED]" if _SENSITIVE_KEY_RE.search(key_s) else redact_payload(item)
        return output
    if isinstance(value, tuple):
        return [redact_payload(item) for item in value]
    if isinstance(value, list):
        return [redact_payload(item) for item in value]
    if isinstance(value, (str, bytes)):
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        return redact_text(value)
    return value
