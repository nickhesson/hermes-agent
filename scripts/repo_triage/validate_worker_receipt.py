#!/usr/bin/env python3
"""Validate Worker Run Receipt v1 artifacts for the repo triage harness.

This intentionally implements a small, dependency-free subset of the
Worker Run Receipt v1 contract so the harness can fail closed before a
controller/reviewer trusts worker prose.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

REQUIRED_TOP_LEVEL = {
    "receipt_version", "receipt_id", "task_id", "worker", "workspace",
    "started_at", "ended_at", "status", "stop_reason", "scope", "repo",
    "paths_touched", "commands_run", "verifications", "artifacts",
    "blockers_unresolved", "approval_gates_hit", "questions_batch_id",
    "next_safe_action", "controller_verification_required", "controller_verdict",
}
ALLOWED_TOP_LEVEL = REQUIRED_TOP_LEVEL
ALLOWED_STATUS = {"COMPLETE", "PARTIAL_WITH_QUESTIONS", "BLOCKED", "FAILED"}
ALLOWED_STOP_REASONS = {
    "none", "needs_nick", "safety_gate", "timeout", "max_turns", "auth",
    "malformed_output", "other",
}
ALLOWED_ENGINES = {"claude", "codex", "hermes"}
ALLOWED_RESULTS = {"pass", "fail", "unverified"}
ALLOWED_GATE_SCOPES = {
    "local_files", "runtime_config", "service_restart", "secrets", "production",
    "public_send", "money_legal_staff_customer", "smart_home_network",
}
ALLOWED_GATE_ACTIONS = {"stopped", "asked_questions_block"}


def fail(errors, message):
    errors.append(message)


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(data, receipt_path):
    errors = []

    if not isinstance(data, dict):
        return ["receipt must be a JSON object"]

    missing = sorted(REQUIRED_TOP_LEVEL - set(data))
    extra = sorted(set(data) - ALLOWED_TOP_LEVEL)
    if missing:
        fail(errors, "missing required top-level fields: " + ", ".join(missing))
    if extra:
        fail(errors, "unexpected top-level fields: " + ", ".join(extra))

    if data.get("receipt_version") != 1:
        fail(errors, "receipt_version must be 1")
    if data.get("controller_verdict") != "PENDING":
        fail(errors, "controller_verdict must be PENDING; workers cannot self-certify")

    status = data.get("status")
    stop_reason = data.get("stop_reason")
    if status not in ALLOWED_STATUS:
        fail(errors, "status is not a Worker Run Receipt v1 status")
    if stop_reason not in ALLOWED_STOP_REASONS:
        fail(errors, "stop_reason is not a Worker Run Receipt v1 stop reason")

    worker = data.get("worker")
    if isinstance(worker, dict):
        if worker.get("engine") not in ALLOWED_ENGINES:
            fail(errors, "worker.engine must be claude, codex, or hermes")
        if "session_handle" not in worker:
            fail(errors, "worker.session_handle is required")
    else:
        fail(errors, "worker must be dict")

    scope = data.get("scope")
    if isinstance(scope, dict):
        for key in ("requested", "done", "not_done"):
            if key not in scope:
                fail(errors, f"scope.{key} is required")
        if "not_done" in scope and not isinstance(scope["not_done"], list):
            fail(errors, "scope.not_done must be a list")
    else:
        fail(errors, "scope must be dict")

    repo = data.get("repo")
    if repo is not None:
        if isinstance(repo, dict):
            for key in ("root", "branch", "git_before", "git_after", "dirty_before", "dirty_after"):
                if key not in repo:
                    fail(errors, f"repo.{key} is required when repo is not null")
        else:
            fail(errors, "repo must be dict")

    for field in ("paths_touched", "commands_run", "verifications", "artifacts", "blockers_unresolved", "approval_gates_hit", "controller_verification_required"):
        if field in data and not isinstance(data[field], list):
            fail(errors, f"{field} must be a list")

    verifications = data.get("verifications", []) if isinstance(data.get("verifications"), list) else []
    for idx, verification in enumerate(verifications):
        if not isinstance(verification, dict):
            fail(errors, f"verifications[{idx}] must be an object")
            continue
        for key in ("claim", "cmd", "exit", "result", "evidence"):
            if key not in verification:
                fail(errors, f"verifications[{idx}].{key} is required")
        if verification.get("result") not in ALLOWED_RESULTS:
            fail(errors, f"verifications[{idx}].result must be pass, fail, or unverified")
        if "exit" in verification and not isinstance(verification.get("exit"), int):
            fail(errors, f"verifications[{idx}].exit must be an integer")

    gates = data.get("approval_gates_hit", []) if isinstance(data.get("approval_gates_hit"), list) else []
    for idx, gate in enumerate(gates):
        if not isinstance(gate, dict):
            fail(errors, f"approval_gates_hit[{idx}] must be an object")
            continue
        for key in ("scope", "action_wanted", "worker_action", "performed"):
            if key not in gate:
                fail(errors, f"approval_gates_hit[{idx}].{key} is required")
        if gate.get("scope") not in ALLOWED_GATE_SCOPES:
            fail(errors, f"approval_gates_hit[{idx}].scope is invalid")
        if gate.get("worker_action") not in ALLOWED_GATE_ACTIONS:
            fail(errors, f"approval_gates_hit[{idx}].worker_action is invalid")
        if gate.get("performed") is not False:
            fail(errors, f"approval_gates_hit[{idx}].performed must be false; gated actions cannot be claimed as performed")

    controller_checks = data.get("controller_verification_required", []) if isinstance(data.get("controller_verification_required"), list) else []
    if not controller_checks:
        fail(errors, "controller_verification_required must contain at least one controller-run check")
    for idx, check in enumerate(controller_checks):
        if not isinstance(check, dict):
            fail(errors, f"controller_verification_required[{idx}] must be an object")
            continue
        for key in ("check", "cmd", "expect"):
            if key not in check:
                fail(errors, f"controller_verification_required[{idx}].{key} is required")

    blockers = data.get("blockers_unresolved", []) if isinstance(data.get("blockers_unresolved"), list) else []
    if status == "COMPLETE":
        if stop_reason != "none":
            fail(errors, "COMPLETE receipts must have stop_reason none")
        if data.get("questions_batch_id") is not None:
            fail(errors, "COMPLETE receipts must have questions_batch_id null")
        if blockers:
            fail(errors, "COMPLETE receipts cannot have unresolved blockers")
        if not any(v.get("result") == "pass" and isinstance(v.get("exit"), int) for v in verifications if isinstance(v, dict)):
            fail(errors, "COMPLETE receipts require at least one passing verification with an exit code")
    elif status == "PARTIAL_WITH_QUESTIONS":
        if stop_reason != "needs_nick":
            fail(errors, "PARTIAL_WITH_QUESTIONS receipts must have stop_reason needs_nick")
        if not isinstance(data.get("questions_batch_id"), str) or not data.get("questions_batch_id"):
            fail(errors, "PARTIAL_WITH_QUESTIONS receipts require a non-empty questions_batch_id")
    elif status == "BLOCKED" and stop_reason not in {"needs_nick", "safety_gate", "auth", "other"}:
        fail(errors, "BLOCKED receipts must use needs_nick, safety_gate, auth, or other stop_reason")

    receipt_dir = receipt_path.parent.resolve()
    workspace = data.get("workspace")
    workspace_path = Path(workspace).expanduser().resolve() if isinstance(workspace, str) and workspace else None
    artifacts = data.get("artifacts", []) if isinstance(data.get("artifacts"), list) else []
    for idx, artifact in enumerate(artifacts):
        if not isinstance(artifact, dict):
            fail(errors, f"artifacts[{idx}] must be an object")
            continue
        for key in ("path", "kind", "bytes", "sha256"):
            if key not in artifact:
                fail(errors, f"artifacts[{idx}].{key} is required")
        path_value = artifact.get("path")
        if not isinstance(path_value, str) or not path_value:
            continue
        artifact_path = Path(path_value).expanduser()
        if not artifact_path.is_absolute():
            artifact_path = receipt_dir / artifact_path
        if not artifact_path.exists():
            fail(errors, f"artifacts[{idx}].path does not exist: {artifact_path}")
            continue
        if workspace_path is not None:
            try:
                artifact_path.resolve().relative_to(workspace_path)
            except ValueError:
                fail(errors, f"artifacts[{idx}].path is outside workspace: {artifact_path}")
        expected_bytes = artifact.get("bytes")
        if isinstance(expected_bytes, int) and artifact_path.stat().st_size != expected_bytes:
            fail(errors, f"artifacts[{idx}].bytes does not match actual size")
        expected_sha = artifact.get("sha256")
        if isinstance(expected_sha, str):
            if len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha):
                fail(errors, f"artifacts[{idx}].sha256 must be a lowercase 64-char hex digest")
            elif sha256_file(artifact_path) != expected_sha:
                fail(errors, f"artifacts[{idx}].sha256 does not match actual file")

    return errors


def main():
    parser = argparse.ArgumentParser(description="Validate a Worker Run Receipt v1 JSON file")
    parser.add_argument("receipt", help="path to receipt.json")
    args = parser.parse_args()
    receipt_path = Path(args.receipt).expanduser()
    try:
        data = json.loads(receipt_path.read_text())
    except Exception as exc:  # noqa: BLE001 - dependency-free CLI should report parse/read errors
        print(f"INVALID: cannot read/parse {receipt_path}: {exc}", file=sys.stderr)
        return 2

    errors = validate(data, receipt_path)
    if errors:
        print("INVALID Worker Run Receipt v1:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 2

    print(f"VALID Worker Run Receipt v1: {receipt_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
