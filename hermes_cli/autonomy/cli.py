"""CLI wiring for the Autonomy Control Plane snapshot command."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

COMMAND_CENTER_ROOT = Path("/Users/hermes/HermesCommandCenter")
DEFAULT_PROFILE_ROOT = COMMAND_CENTER_ROOT / "profiles"
LIVE_SIDECAR_REL = Path("autonomy/autonomy_control.db")
OLD_LIVE_ARTIFACT_REL = Path(
    "mission-control/receipts/autonomy-control-plane/20260629-implementation-run"
)

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"-----BEGIN [A-Z0-9 _-]*PRIVATE KEY-----.*?-----END [A-Z0-9 _-]*PRIVATE KEY-----",
        re.I | re.S,
    ),
    re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|AIza[0-9A-Za-z_-]{12,}|ya29\.[0-9A-Za-z_-]+|xox[baprs]-[0-9A-Za-z-]{12,})\b"
    ),
    re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(
        r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)\s*[:=]\s*[^\s,;]+"
    ),
)
HIGH_STAKES_TERMS = {
    "kvs",
    "pos",
    "lightspeed",
    "customer",
    "staff",
    "secret",
    "token",
    "credential",
    "oauth",
    "production",
    "prod",
    "payment",
    "legal",
    "tax",
    "compliance",
    "runtime",
    "service restart",
    "deploy",
    "database",
    "migration",
}
BANNED_TEXT = (
    "/opt/data",
    "raw status",
    "process text",
    "Machine health detail",
    "review blocker",
    "Not recorded",
)


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _chmod_private(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _write_private(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if isinstance(content, bytes) else "w"
    kwargs = {} if isinstance(content, bytes) else {"encoding": "utf-8"}
    with path.open(mode, **kwargs) as handle:
        handle.write(content)
    _chmod_private(path)


def _copy_private(source: Path, target: Path) -> None:
    _write_private(target, source.read_bytes())


def _resolve_path(value: str | os.PathLike[str]) -> Path:
    return Path(value).expanduser().resolve()


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve_profile_path(profile_name: str) -> Path:
    if profile_name == "default":
        try:
            from hermes_constants import get_default_hermes_root

            return get_default_hermes_root().resolve()
        except Exception:
            return Path.home().joinpath(".hermes").resolve()

    candidate = (DEFAULT_PROFILE_ROOT / profile_name).resolve()
    if candidate.exists():
        return candidate

    try:
        from hermes_cli.profiles import resolve_profile_env

        return Path(resolve_profile_env(profile_name)).expanduser().resolve()
    except Exception:
        raise FileNotFoundError(f"profile '{profile_name}' was not found") from None


def _kanban_root_for_profile(profile_path: Path) -> Path:
    """Return the shared kanban root for a profile path.

    Mirrors ``hermes_constants.get_default_hermes_root()``: when the profile
    lives at ``<root>/profiles/<name>`` the kanban store is anchored at
    ``<root>`` (the board is shared across profiles by design). Otherwise the
    profile path itself is the root.
    """
    if profile_path.parent.name == "profiles":
        return profile_path.parent.parent
    return profile_path


def _resolve_kanban_db_path(profile_path: Path) -> tuple[Path, str | None, str]:
    """Resolve the kanban DB exactly like the live dispatcher does.

    Reuses :mod:`hermes_cli.kanban_db` (``get_current_board`` +
    ``kanban_db_path``) anchored to the profile's shared root via the
    documented ``HERMES_KANBAN_HOME`` override, honouring the same env
    overrides (``HERMES_KANBAN_DB``, ``HERMES_KANBAN_BOARD``) and the
    ``<root>/kanban/current`` active-board file.

    Falls back to the legacy per-profile ``<profile>/kanban.db`` ONLY when
    the boards-store resolution yields a DB that does not exist on disk
    (i.e. no boards store). Multi-board aggregation is future work; scope is
    the single active board.

    Returns ``(db_path, board_slug_or_None, source)`` where source is one of
    ``"boards-store"`` or ``"legacy-profile"``.
    """
    legacy = (profile_path / "kanban.db").resolve()
    try:
        from hermes_cli import kanban_db
    except Exception:
        return legacy, None, "legacy-profile"

    root = _kanban_root_for_profile(profile_path)
    prior = os.environ.get("HERMES_KANBAN_HOME")
    if not (prior or "").strip():
        os.environ["HERMES_KANBAN_HOME"] = str(root)
    try:
        board = kanban_db.get_current_board()
        board_db = Path(kanban_db.kanban_db_path(board)).expanduser().resolve()
    except Exception:
        return legacy, None, "legacy-profile"
    finally:
        if not (prior or "").strip():
            if prior is None:
                os.environ.pop("HERMES_KANBAN_HOME", None)
            else:
                os.environ["HERMES_KANBAN_HOME"] = prior

    if board_db.exists():
        return board_db, board, "boards-store"
    if legacy.exists():
        return legacy, None, "legacy-profile"
    return board_db, board, "boards-store"


def _default_output_dir(profile_name: str) -> Path:
    return (
        Path.cwd()
        / "planning"
        / "autonomy-control-plane"
        / profile_name
        / _utc_stamp()
        / "out"
    ).resolve()


def _default_sidecar_db(profile_name: str) -> Path:
    root = Path(tempfile.gettempdir()) / "hermes-autonomy-control-plane" / profile_name / _utc_stamp()
    return (root / "autonomy_control_candidate.db").resolve()


def _live_sidecar_path(profile_path: Path) -> Path:
    return (profile_path / LIVE_SIDECAR_REL).resolve()


def _old_live_artifact_dir(profile_path: Path) -> Path:
    return (profile_path / OLD_LIVE_ARTIFACT_REL).resolve()


def _protect_targets(
    *,
    profile_path: Path,
    sidecar_db_path: Path,
    output_dir: Path,
    read_only_kanban: bool,
    no_live_sidecar: bool,
    no_dashboard: bool,
) -> None:
    if not read_only_kanban:
        raise ValueError("--read-only-kanban=false is not supported")
    if not no_live_sidecar:
        raise ValueError("live sidecar writes are not approved")
    if not no_dashboard:
        raise ValueError("dashboard exposure is not approved")

    live_sidecar = _live_sidecar_path(profile_path)
    if sidecar_db_path == live_sidecar:
        raise ValueError(f"refusing to write live sidecar DB: {live_sidecar}")

    old_artifact_dir = _old_live_artifact_dir(profile_path)
    if output_dir == old_artifact_dir or _is_relative_to(output_dir, old_artifact_dir):
        raise ValueError(f"refusing to write old live artifact directory: {old_artifact_dir}")


def _read_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _artifact_files(output_dir: Path, sidecar_db_path: Path) -> list[Path]:
    files = [path for path in output_dir.rglob("*") if path.is_file()]
    for candidate in (
        sidecar_db_path,
        Path(str(sidecar_db_path) + "-wal"),
        Path(str(sidecar_db_path) + "-shm"),
    ):
        if candidate.exists():
            files.append(candidate)
    return sorted(set(files))


def _chmod_sidecar_family(sidecar_db_path: Path) -> None:
    for candidate in (
        sidecar_db_path,
        Path(str(sidecar_db_path) + "-wal"),
        Path(str(sidecar_db_path) + "-shm"),
    ):
        if candidate.exists():
            _chmod_private(candidate)


def _scan_text_files(paths: list[Path]) -> dict[str, Any]:
    findings: list[dict[str, str]] = []
    scanned = 0
    for path in paths:
        if path.suffix.lower() not in {".json", ".md", ".txt"}:
            continue
        scanned += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append({"path": str(path), "pattern": pattern.pattern[:80]})
    return {"ok": not findings, "files_scanned": scanned, "findings": findings}


def _permissions_report(paths: list[Path]) -> dict[str, Any]:
    entries = []
    ok = True
    for path in paths:
        mode = stat.S_IMODE(path.stat().st_mode)
        entry = {"path": str(path), "mode": oct(mode)}
        if mode != 0o600:
            entry["error"] = "expected 0o600"
            ok = False
        entries.append(entry)
    return {"ok": ok, "files": entries}


def _all_generated_text(output_dir: Path) -> str:
    chunks: list[str] = []
    for path in sorted(output_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in {".json", ".md", ".txt"}:
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def _acceptance_report(payload: dict[str, Any], *, output_dir: Path, permission_ok: bool) -> dict[str, Any]:
    views = payload.get("inbox_views", {})
    executive = views.get("executive_view", {}) if isinstance(views, dict) else {}
    primary_cards = executive.get("primary_cards") or []
    highest = executive.get("highest_roi")
    needs_nick = [item for item in primary_cards if item.get("bucket") == "Needs Nick"]
    safe_items = [
        item for item in primary_cards if item.get("bucket") == "Safe to Continue Autonomously"
    ]
    concern_keys = [
        item.get("concern_key") or item.get("linked_task_id") or item.get("title")
        for item in primary_cards
    ]
    text = _all_generated_text(output_dir)
    text_lower = text.casefold()

    checks = {
        "executive_cards_lte_12": len(primary_cards) <= 12,
        "needs_nick_lte_5": len(needs_nick) <= 5,
        "highest_roi_exactly_1": highest is not None,
        "no_opt_data": "/opt/data" not in text,
        "no_raw_status_or_process_text": not any(
            phrase.casefold() in text_lower
            for phrase in ("raw status", "process text", "Machine health detail")
        ),
        # Placeholder-action gate. Do not use a bare \b before "review" — hyphenated
        # compounds like "code-review blocker" and "premium-preview blocker" are
        # legitimate packet copy. Require a non-word/non-hyphen boundary so only
        # standalone "review blocker" placeholders fail acceptance.
        "no_review_blocker": re.search(r"(?<![\w-])review blocker\b", text_lower) is None,
        "no_not_recorded": re.search(r"\bnot recorded\b", text_lower) is None,
        "no_high_stakes_in_safe_to_continue": not any(
            (str(item.get("risk_level") or item.get("user_visible_risk") or "").casefold() in {"high", "approval-gated", "sensitive"})
            or any(term in json.dumps(item, sort_keys=True).casefold() for term in HIGH_STAKES_TERMS)
            for item in safe_items
        ),
        "no_duplicate_semantic_concerns": len(concern_keys) == len(set(concern_keys)),
        "artifacts_0600": permission_ok,
        "executive_contract_ok": bool(views.get("validation", {}).get("ok")) if isinstance(views, dict) else False,
    }
    return {"ok": all(checks.values()), "checks": checks}


def _build_summary(
    *,
    profile_name: str,
    profile_path: Path,
    kanban_db_path: Path,
    kanban_board: str | None,
    kanban_source: str,
    output_dir: Path,
    sidecar_db_path: Path,
    result: dict[str, Any],
    acceptance: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ok": bool(acceptance.get("ok")),
        "profile": profile_name,
        "profile_path": str(profile_path),
        "kanban_db_path": str(kanban_db_path),
        "kanban_board": kanban_board,
        "kanban_source": kanban_source,
        "output_dir": str(output_dir),
        "sidecar_db_path": str(sidecar_db_path),
        "snapshot": result,
        "acceptance_ok": bool(acceptance.get("ok")),
        "safety": {
            "read_only_kanban": True,
            "no_live_sidecar": True,
            "no_dashboard": True,
        },
    }


def add_parser(subparsers: argparse._SubParsersAction, *, cmd_autonomy: Callable[[argparse.Namespace], int]) -> None:
    def _dispatch(args: argparse.Namespace) -> None:
        raise SystemExit(cmd_autonomy(args))

    parser = subparsers.add_parser(
        "autonomy",
        help="Generate local autonomy control-plane artifacts",
        description="Generate a read-only autonomy snapshot into scratch/workspace artifacts.",
    )
    autonomy_sub = parser.add_subparsers(dest="autonomy_command")
    snapshot = autonomy_sub.add_parser(
        "snapshot",
        help="Generate a read-only Nick inbox autonomy snapshot",
        description=(
            "Read the selected profile's kanban.db in SQLite read-only mode and "
            "write redacted, private snapshot artifacts to a scratch output dir."
        ),
    )
    snapshot.add_argument("--profile", required=True, help="Profile name, e.g. nick-core-native")
    snapshot.add_argument("--output-dir", help="Scratch/workspace output directory")
    snapshot.add_argument("--sidecar-db", help="Scratch sidecar DB path")
    snapshot.add_argument("--json", dest="json_path", help="Optional extra JSON report path")
    snapshot.add_argument("--markdown", dest="markdown_path", help="Optional extra Markdown report path")
    snapshot.add_argument(
        "--read-only-kanban",
        type=_read_bool,
        default=True,
        metavar="true|false",
        help="Require read-only kanban access (default: true; false is refused)",
    )
    snapshot.add_argument(
        "--no-live-sidecar",
        action="store_true",
        default=True,
        help="Refuse live sidecar writes (default and only supported behavior)",
    )
    snapshot.add_argument(
        "--no-dashboard",
        action="store_true",
        default=True,
        help="Do not expose dashboard routes (default and only supported behavior)",
    )
    snapshot.add_argument("--limit", type=int, default=250, help="Maximum kanban tasks to read")

    runner = autonomy_sub.add_parser(
        "runner",
        help="Read-only autonomy runner (candidate listing and dry-run selection)",
        description=(
            "Plan the next autonomy step from the latest accepted snapshot. "
            "Read-only: no Kanban, sidecar, cron, runtime, or model-call side effects."
        ),
    )
    runner_sub = runner.add_subparsers(dest="runner_command")
    candidates = runner_sub.add_parser(
        "candidates",
        help="List eligible candidates from the latest snapshot",
    )
    candidates.add_argument("--profile", required=True, help="Profile name, e.g. nick-core-native")
    candidates.add_argument("--output-dir", help="Optional directory for private JSON/Markdown copies")
    candidates.add_argument("--source", default="latest-snapshot", choices=["latest-snapshot"])
    candidates.add_argument("--limit", type=int, default=10, help="Maximum candidate summaries")

    dry_run = runner_sub.add_parser(
        "dry-run",
        help="Select exactly one candidate and write a dry-run receipt",
    )
    dry_run.add_argument("--profile", required=True, help="Profile name, e.g. nick-core-native")
    dry_run.add_argument("--output-dir", help="Receipt output directory")
    dry_run.add_argument("--card-id", help="Select this task only if it is currently eligible")
    dry_run.add_argument("--source", default="latest-snapshot", choices=["latest-snapshot"])
    dry_run.add_argument(
        "--no-model-calls",
        action="store_true",
        default=True,
        help="Perform no model calls (default and only supported behavior)",
    )
    dry_run.add_argument(
        "--max-candidates",
        type=int,
        default=1,
        choices=[1],
        help="Selected candidate count (1 is the only supported value)",
    )

    triage = autonomy_sub.add_parser(
        "cron-triage",
        help="Group failing cron jobs by shared cause (read-only)",
        description=(
            "Read the profile's cron/jobs.json and config.yaml, group the enabled "
            "jobs that are failing or cannot deliver by the cause they share, and "
            "list platforms the config turns off that enabled jobs still depend on. "
            "Writes nothing."
        ),
    )
    triage.add_argument("--profile", required=True, help="Profile name, e.g. nick-core-native")
    triage.add_argument("--json", dest="as_json", action="store_true", help="Print JSON instead of text")
    parser.set_defaults(func=_dispatch)


def _cmd_cron_triage(args: argparse.Namespace) -> int:
    from hermes_cli.autonomy.cron_triage import render_triage_text, triage_profile

    profile_name = str(args.profile)
    report = triage_profile(_resolve_profile_path(profile_name))
    if args.as_json:
        print(json.dumps({"profile": profile_name, **report}, indent=2, sort_keys=True))
    else:
        print(render_triage_text(report, profile_name=profile_name), end="")
    return 0


def _cmd_runner(args: argparse.Namespace) -> int:
    from hermes_cli.autonomy.runner import list_candidates, run_dry_run

    command = getattr(args, "runner_command", None)
    profile_name = str(args.profile) if getattr(args, "profile", None) else ""
    if command not in {"candidates", "dry-run"} or not profile_name:
        raise SystemExit(
            "usage: hermes autonomy runner {candidates,dry-run} --profile <profile-name>"
        )
    profile_path = _resolve_profile_path(profile_name)

    if command == "candidates":
        payload = list_candidates(
            profile_name=profile_name,
            profile_path=profile_path,
            source=args.source,
            limit=args.limit,
        )
        if args.output_dir:
            from hermes_cli.autonomy.runner_receipts import write_candidate_list

            write_candidate_list(payload, _resolve_path(args.output_dir))
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0 if payload.get("ok") else 1

    receipt = run_dry_run(
        profile_name=profile_name,
        profile_path=profile_path,
        output_dir=_resolve_path(args.output_dir) if args.output_dir else None,
        card_id=args.card_id,
        source=args.source,
        no_model_calls=bool(args.no_model_calls),
        max_candidates=args.max_candidates,
    )
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 1 if receipt.get("receipt_type") == "BLOCKED" else 0


def cmd_autonomy(args: argparse.Namespace) -> int:
    command = getattr(args, "autonomy_command", None)
    if command == "runner":
        return _cmd_runner(args)
    if command == "cron-triage":
        return _cmd_cron_triage(args)
    if command != "snapshot":
        raise SystemExit("usage: hermes autonomy {snapshot,runner,cron-triage} --profile <profile-name>")

    from hermes_cli.autonomy.snapshot import run_snapshot

    profile_name = str(args.profile)
    profile_path = _resolve_profile_path(profile_name)
    kanban_db_path, kanban_board, kanban_source = _resolve_kanban_db_path(profile_path)
    output_dir = _resolve_path(args.output_dir) if args.output_dir else _default_output_dir(profile_name)
    sidecar_db_path = (
        _resolve_path(args.sidecar_db) if args.sidecar_db else _default_sidecar_db(profile_name)
    )

    _protect_targets(
        profile_path=profile_path,
        sidecar_db_path=sidecar_db_path,
        output_dir=output_dir,
        read_only_kanban=bool(args.read_only_kanban),
        no_live_sidecar=bool(args.no_live_sidecar),
        no_dashboard=bool(args.no_dashboard),
    )

    result = run_snapshot(
        profile_path=profile_path,
        kanban_db_path=kanban_db_path,
        sidecar_db_path=sidecar_db_path,
        output_dir=output_dir,
        limit=args.limit,
    )
    _chmod_sidecar_family(sidecar_db_path)

    json_report_path = Path(result["json_path"])
    markdown_report_path = Path(result["report_path"])
    if args.json_path:
        _copy_private(json_report_path, _resolve_path(args.json_path))
    if args.markdown_path:
        _copy_private(markdown_report_path, _resolve_path(args.markdown_path))

    artifact_paths = _artifact_files(output_dir, sidecar_db_path)
    permissions = _permissions_report(artifact_paths)
    secret_scan = _scan_text_files(artifact_paths)
    payload = json.loads(json_report_path.read_text(encoding="utf-8"))
    acceptance = _acceptance_report(
        payload,
        output_dir=output_dir,
        permission_ok=bool(permissions["ok"]),
    )
    summary = _build_summary(
        profile_name=profile_name,
        profile_path=profile_path,
        kanban_db_path=kanban_db_path,
        kanban_board=kanban_board,
        kanban_source=kanban_source,
        output_dir=output_dir,
        sidecar_db_path=sidecar_db_path,
        result=result,
        acceptance=acceptance,
    )

    acceptance_path = output_dir / "acceptance_checks.json"
    permissions_path = output_dir / "permissions_report.json"
    secret_scan_path = output_dir / "secret_scan_report.json"
    summary_path = output_dir / "summary.json"
    _write_private(acceptance_path, json.dumps(acceptance, indent=2, sort_keys=True) + "\n")
    _write_private(permissions_path, json.dumps(permissions, indent=2, sort_keys=True) + "\n")
    _write_private(secret_scan_path, json.dumps(secret_scan, indent=2, sort_keys=True) + "\n")
    _write_private(summary_path, json.dumps(summary, indent=2, sort_keys=True) + "\n")

    print(json.dumps({**result, "summary_path": str(summary_path)}, indent=2, sort_keys=True))
    return 0 if acceptance["ok"] and permissions["ok"] and secret_scan["ok"] else 1
