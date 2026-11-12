from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
from pathlib import Path

from hermes_cli.autonomy import cli as autonomy_cli
from hermes_cli.autonomy.runner import list_candidates, run_dry_run


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes")
    subparsers = parser.add_subparsers(dest="command")
    autonomy_cli.add_parser(subparsers, cmd_autonomy=autonomy_cli.cmd_autonomy)
    return parser


def _make_board_db(path: Path, tasks: list[dict[str, object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE tasks ("
        "id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, priority INTEGER, "
        "consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT, "
        "last_failure_error TEXT, result TEXT, block_kind TEXT, project_id TEXT)"
    )
    for index, task in enumerate(tasks, start=1):
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task.get("id", f"t_{index}"),
                task.get("title", f"Task {index}"),
                task.get("body", ""),
                task.get("status", "todo"),
                task.get("priority", 0),
                task.get("consecutive_failures", 0),
                task.get("created_at", index),
                task.get("workspace_path", ""),
                task.get("last_failure_error", ""),
                task.get("result", ""),
                task.get("block_kind", ""),
                task.get("project_id", "Hermes"),
            ),
        )
    conn.commit()
    conn.close()
    return path


def _make_profile_with_snapshot(
    tmp_path: Path,
    tasks: list[dict[str, object]],
    *,
    profile_name: str = "nick-core-native",
    snapshot_name: str = "20260706-070001-cli-snapshot",
    stale_snapshot: bool = False,
) -> tuple[Path, Path, Path, Path]:
    root = tmp_path / "command-center"
    profile = root / "profiles" / profile_name
    board_db = _make_board_db(root / "kanban" / "boards" / "jax-noah-studio" / "kanban.db", tasks)
    (root / "kanban" / "current").parent.mkdir(parents=True, exist_ok=True)
    (root / "kanban" / "current").write_text("jax-noah-studio\n", encoding="utf-8")
    sidecar = profile / "autonomy" / "autonomy_control.db"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_bytes(b"fixture sidecar must not change")
    snapshot_dir = (
        profile
        / "mission-control"
        / "receipts"
        / "autonomy-control-plane"
        / snapshot_name
    )
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    snapshot_json = snapshot_dir / "nick_inbox_autonomy_control_plane.json"
    snapshot_json.write_text(
        json.dumps({"v1_scope": {"fixture": True}, "inbox_items": []}, indent=2),
        encoding="utf-8",
    )
    summary = {
        "ok": True,
        "acceptance_ok": True,
        "profile": profile_name,
        "profile_path": str(profile),
        "kanban_source": "boards-store",
        "kanban_board": "jax-noah-studio",
        "kanban_db_path": str(board_db),
        "output_dir": str(snapshot_dir),
        "snapshot": {"json_path": str(snapshot_json)},
    }
    (snapshot_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if stale_snapshot:
        old = 1_700_000_000
        os.utime(snapshot_dir / "summary.json", (old, old))
        os.utime(snapshot_json, (old, old))
    return profile, board_db, sidecar, snapshot_dir


def _read_receipt(output_dir: Path) -> dict[str, object]:
    return json.loads((output_dir / "autonomy-runner-dry-run.json").read_text(encoding="utf-8"))


def test_runner_dry_run_selects_exactly_one_candidate_from_latest_snapshot(tmp_path):
    profile, _board_db, _sidecar, snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_low", "title": "Read local notes", "priority": 1, "created_at": 1},
            {"id": "t_high", "title": "Review local markdown report", "priority": 5, "created_at": 2},
        ],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["source_snapshot"]["path"] == str(snapshot_dir)
    assert receipt["selection"]["selected_count"] == 1
    assert receipt["selected_task"]["id"] == "t_high"
    assert receipt["mutations_performed"] == []


def test_runner_uses_latest_valid_snapshot_artifact(tmp_path):
    profile, _board_db, _sidecar, old_snapshot = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_latest", "title": "Review latest snapshot choice", "priority": 1}],
        snapshot_name="20260706-060001-cli-snapshot",
    )
    newer_snapshot = profile / "mission-control" / "receipts" / "autonomy-control-plane" / "20260706-070001-cli-snapshot"
    newer_snapshot.mkdir(parents=True, exist_ok=True)
    old_summary = json.loads((old_snapshot / "summary.json").read_text(encoding="utf-8"))
    old_summary["output_dir"] = str(newer_snapshot)
    (newer_snapshot / "summary.json").write_text(json.dumps(old_summary, indent=2), encoding="utf-8")

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["source_snapshot"]["path"] == str(newer_snapshot)


def test_runner_action_classification_for_local_worktree_safe_task(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_patch", "title": "Patch local tests in Hermes worktree", "body": "Edit repo files and run pytest", "priority": 3}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "LOCAL_WORKTREE_SAFE"
    assert "Codex implementation lane" in receipt["model_route"]


def test_runner_high_stakes_task_never_auto_continues(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_kvs", "title": "Run KVS production price sync", "body": "Update POS customer-facing prices", "priority": 9}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] in {"ASK_NICK", "APPROVAL_CARD", "FORBIDDEN_WITHOUT_SCOPE"}
    assert "Codex implementation lane" not in receipt["model_route"]
    assert receipt["exact_nick_decision_needed"]


def test_runner_research_first_trigger(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_oauth", "title": "Research Google OAuth for OpenAI API handoff", "priority": 4}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["research_first_required"] is True
    assert receipt["research_plan"]


def test_runner_fable_escalation_trigger_for_repeated_failures(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_fail", "title": "Repair local runner plan", "consecutive_failures": 2, "last_failure_error": "failed twice"}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["deep_reasoning_escalation"] is True
    assert "Fable 5 escalation lane" in receipt["model_route"]


def test_runner_does_not_mutate_kanban_sidecar_or_dashboard(tmp_path):
    profile, board_db, sidecar, snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_safe", "title": "Review local markdown report", "priority": 1}],
    )
    before_board = board_db.read_bytes()
    before_sidecar = sidecar.read_bytes()
    before_summary = (snapshot_dir / "summary.json").read_bytes()

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert board_db.read_bytes() == before_board
    assert sidecar.read_bytes() == before_sidecar
    assert (snapshot_dir / "summary.json").read_bytes() == before_summary
    assert receipt["dashboard_actions_invoked"] == []
    assert receipt["db_writes"] == []
    assert receipt["cron_changes"] == []
    assert receipt["runtime_changes"] == []


def test_runner_receipts_are_json_markdown_and_0600(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_receipt", "title": "Review local report", "priority": 1}],
    )
    output_dir = tmp_path / "out"

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=output_dir)

    json_path = Path(receipt["receipt_paths"]["json"])
    md_path = Path(receipt["receipt_paths"]["markdown"])
    assert json_path == output_dir / "autonomy-runner-dry-run.json"
    assert md_path == output_dir / "autonomy-runner-dry-run.md"
    assert json_path.exists()
    assert md_path.exists()
    assert stat.S_IMODE(json_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(md_path.stat().st_mode) == 0o600


def test_runner_cli_dry_run_command_works_with_fixture(tmp_path, monkeypatch):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_cli", "title": "Review local CLI runner receipt", "priority": 1}],
    )
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profile.parent)
    args = _parser().parse_args(
        [
            "autonomy",
            "runner",
            "dry-run",
            "--profile",
            "nick-core-native",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )

    assert autonomy_cli.cmd_autonomy(args) == 0
    receipt = _read_receipt(tmp_path / "out")
    assert receipt["runner_version"] == "autonomy-runner-v1.1-dry-run"
    assert receipt["selected_task"]["id"] == "t_cli"


def test_runner_stale_snapshot_blocks_with_receipt(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_stale", "title": "Review stale local report", "priority": 1}],
        stale_snapshot=True,
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "BLOCKED"
    assert receipt["selected_task"] is None
    assert receipt["kanban_source"]["freshness"] == "STALE"


def test_runner_no_eligible_task_receipt(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_done", "title": "Completed task", "status": "done", "priority": 9}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["receipt_type"] == "NO_ELIGIBLE_TASK"
    assert receipt["selected_task"] is None
    assert receipt["selection"]["selected_count"] == 0


def test_runner_no_model_calls_default_and_no_secret_leak(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_secret", "title": "Inspect token=super-secret-value-123456789", "body": "sk-fix...6789", "priority": 1}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")
    receipt_text = (tmp_path / "out" / "autonomy-runner-dry-run.json").read_text(encoding="utf-8")

    assert receipt["action_class"] == "ASK_NICK"
    assert receipt["no_model_calls"] is True
    assert receipt["model_calls_performed"] == []
    assert "super-secret-value-123456789" not in receipt_text
    assert "sk-fix...6789" not in receipt_text
    assert "[REDACTED]" in receipt_text


def test_runner_card_id_selects_requested_eligible_task(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_high", "title": "Review local high priority", "priority": 9},
            {"id": "t_requested", "title": "Review local requested task", "priority": 1},
        ],
    )

    receipt = run_dry_run(
        profile_name="nick-core-native",
        profile_path=profile,
        output_dir=tmp_path / "out",
        card_id="t_requested",
    )

    assert receipt["selection"]["selected_count"] == 1
    assert receipt["selected_task"]["id"] == "t_requested"


def test_runner_kanban_conflict_blocks_with_receipt(tmp_path):
    profile, board_db, _sidecar, snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_conflict", "title": "Review local conflict report", "priority": 1}],
    )
    root = profile.parent.parent
    other_db = _make_board_db(
        root / "kanban" / "boards" / "other-board" / "kanban.db",
        [{"id": "other", "title": "Other board task"}],
    )
    (root / "kanban" / "current").write_text("other-board\n", encoding="utf-8")

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert board_db != other_db
    assert receipt["action_class"] == "BLOCKED"
    assert receipt["selected_task"] is None
    assert receipt["kanban_source"]["freshness"] == "CONFLICT"
    assert receipt["source_snapshot"]["path"] == str(snapshot_dir)


def test_runner_runtime_scope_is_approval_card(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_runtime", "title": "Change gateway runtime config", "priority": 4}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "APPROVAL_CARD"
    assert "runtime/config/cron/service/provider/MCP scope requires approval" in receipt["stop_conditions"]


def test_runner_forbidden_scope_is_exact_hard_stop(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_public", "title": "Publish customer-facing production announcement", "priority": 6}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "FORBIDDEN_WITHOUT_SCOPE"
    assert "Codex implementation lane" not in receipt["model_route"]


def test_runner_common_words_do_not_false_positive_as_forbidden_scope(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [{"id": "t_words", "title": "Review productivity threshold architecture notes", "priority": 2}],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] != "FORBIDDEN_WITHOUT_SCOPE"
    assert receipt["deep_reasoning_escalation"] is True


def test_runner_exam_prep_vendor_background_is_approval_card_not_forbidden(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {
                "id": "t_c38c058f",
                "title": "[idea] Verified NEC-cited journeyman electrician exam prep",
                "body": (
                    "Interview 5 recent exam candidates. Ask what jurisdiction/test vendor "
                    "they used and whether they would pay for vendor-neutral, code-cited explanations. "
                    "Pick one jurisdiction/vendor/NEC edition and validate public course claims before building."
                ),
                "priority": 40,
            }
        ],
    )

    receipt = run_dry_run(
        profile_name="nick-core-native",
        profile_path=profile,
        output_dir=tmp_path / "out",
        card_id="t_c38c058f",
    )

    assert receipt["action_class"] == "APPROVAL_CARD"
    assert receipt["research_first_required"] is True
    assert "BLOCKED" not in receipt["model_route"]
    assert "Codex implementation lane" not in receipt["model_route"]


def test_runner_actual_vendor_payment_or_contract_decision_remains_forbidden(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {
                "id": "t_vendor_pay",
                "title": "Approve vendor payment and sign vendor contract",
                "body": "Choose vendor pricing and pay the vendor invoice for the production rollout.",
                "priority": 50,
            }
        ],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "FORBIDDEN_WITHOUT_SCOPE"
    assert "BLOCKED" in receipt["model_route"]
    assert "Codex implementation lane" not in receipt["model_route"]


def test_runner_customer_production_vendor_integration_remains_gated(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {
                "id": "t_vendor_integration",
                "title": "Connect production customer vendor integration",
                "body": "Update KVS customer records through a vendor integration.",
                "priority": 50,
            }
        ],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "FORBIDDEN_WITHOUT_SCOPE"
    assert "BLOCKED" in receipt["model_route"]


def test_runner_public_education_claims_require_approval_and_research(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {
                "id": "t_public_claims",
                "title": "Validate NEC-cited public course claims for exam prep",
                "body": "Research current code citations and compliance-sensitive public education claims before implementation.",
                "priority": 40,
            }
        ],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")

    assert receipt["action_class"] == "APPROVAL_CARD"
    assert receipt["research_first_required"] is True
    assert "Codex implementation lane" not in receipt["model_route"]



def test_runner_candidates_list_returns_multiple_eligible_ids_from_fixture(tmp_path):
    profile, board_db, sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_high", "title": "Review local high priority", "priority": 9},
            {"id": "t_mid", "title": "Patch local tests", "body": "Run pytest", "priority": 5},
            {"id": "t_done", "title": "Completed task", "status": "done", "priority": 99},
        ],
    )
    before_board = board_db.read_bytes()
    before_sidecar = sidecar.read_bytes()

    payload = list_candidates(profile_name="nick-core-native", profile_path=profile, limit=10)

    assert payload["ok"] is True
    assert payload["candidate_count"] == 2
    ids = [item["id"] for item in payload["eligible_candidates"]]
    assert ids == ["t_high", "t_mid"]
    assert payload["mutations_performed"] == []
    assert payload["dashboard_actions_invoked"] == []
    assert payload["model_calls_performed"] == []
    assert board_db.read_bytes() == before_board
    assert sidecar.read_bytes() == before_sidecar


def test_runner_cli_candidates_command_writes_private_candidate_artifacts(tmp_path, monkeypatch, capsys):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_one", "title": "Review local one", "priority": 2},
            {"id": "t_two", "title": "Review local two", "priority": 1},
        ],
    )
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profile.parent)
    out = tmp_path / "candidates"
    args = _parser().parse_args(
        [
            "autonomy",
            "runner",
            "candidates",
            "--profile",
            "nick-core-native",
            "--output-dir",
            str(out),
        ]
    )

    assert autonomy_cli.cmd_autonomy(args) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["candidate_count"] == 2
    json_path = out / "autonomy-runner-candidates.json"
    md_path = out / "autonomy-runner-candidates.md"
    assert json_path.exists()
    assert md_path.exists()
    assert stat.S_IMODE(json_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(md_path.stat().st_mode) == 0o600


def test_runner_dry_run_receipt_exposes_alternate_candidate_ids_safely(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_high", "title": "Review local high", "priority": 9},
            {"id": "t_alt", "title": "Inspect token=super-secret-value-123456789", "body": "sk-" + "testsecretvalue123456", "priority": 1},
        ],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out")
    receipt_text = (tmp_path / "out" / "autonomy-runner-dry-run.json").read_text(encoding="utf-8")
    ids = [item["id"] for item in receipt["selection"]["eligible_candidates"]]

    assert ids == ["t_high", "t_alt"]
    assert "super-secret-value-123456789" not in receipt_text
    assert "sk-" + "testsecretvalue123456" not in receipt_text
    assert "[REDACTED]" in receipt_text


def test_runner_card_id_missing_or_ineligible_fails_safely(tmp_path):
    profile, board_db, sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_high", "title": "Review local high", "priority": 9},
            {"id": "t_done", "title": "Done card", "status": "done", "priority": 1},
        ],
    )
    before_board = board_db.read_bytes()
    before_sidecar = sidecar.read_bytes()

    missing = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "missing", card_id="t_missing")
    ineligible = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "ineligible", card_id="t_done")

    assert missing["selected_task"] is None
    assert ineligible["selected_task"] is None
    assert "requested card id was not eligible: t_missing" in missing["selection"]["reasons"]
    assert "requested card id was not eligible: t_done" in ineligible["selection"]["reasons"]
    assert missing["mutations_performed"] == []
    assert ineligible["mutations_performed"] == []
    assert board_db.read_bytes() == before_board
    assert sidecar.read_bytes() == before_sidecar


def test_runner_card_id_high_stakes_card_remains_gated(tmp_path):
    profile, _board_db, _sidecar, _snapshot_dir = _make_profile_with_snapshot(
        tmp_path,
        [
            {"id": "t_safe", "title": "Review local high", "priority": 9},
            {"id": "t_kvs", "title": "Run KVS production customer price sync", "body": "Update POS", "priority": 1},
        ],
    )

    receipt = run_dry_run(profile_name="nick-core-native", profile_path=profile, output_dir=tmp_path / "out", card_id="t_kvs")

    assert receipt["selected_task"]["id"] == "t_kvs"
    assert receipt["action_class"] == "FORBIDDEN_WITHOUT_SCOPE"
    assert "BLOCKED" in receipt["model_route"]
    assert "Codex implementation lane" not in receipt["model_route"]
    assert receipt["dashboard_actions_invoked"] == []
    assert receipt["model_calls_performed"] == []
