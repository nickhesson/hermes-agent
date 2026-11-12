from __future__ import annotations

import argparse
import json
import sqlite3
import stat

import pytest

from hermes_cli.autonomy import cli as autonomy_cli


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes")
    subparsers = parser.add_subparsers(dest="command")
    autonomy_cli.add_parser(subparsers, cmd_autonomy=autonomy_cli.cmd_autonomy)
    return parser


def _make_kanban_db(path, *, task_id="t_cli_snapshot", title="Repair local CLI snapshot acceptance", workspace=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if workspace is None:
        workspace = str(path.parent / "workspace")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE tasks ("
        "id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, "
        "consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT, "
        "last_failure_error TEXT, result TEXT, block_kind TEXT)"
    )
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            task_id,
            title,
            "Local worktree-only report generation failed twice; inspect logs before retry.",
            "ready",
            2,
            1,
            workspace,
            "pytest fixture failure with changed local assertion",
            "local assertion failed twice",
            "approval required",
        ),
    )
    conn.commit()
    conn.close()
    return path


def _make_profile(tmp_path):
    profiles_root = tmp_path / "profiles"
    profile = profiles_root / "nick-core-native"
    (profile / "cron").mkdir(parents=True)
    (profile / "cron" / "jobs.json").write_text(json.dumps({"jobs": []}), encoding="utf-8")
    kanban = _make_kanban_db(profile / "kanban.db", workspace=str(tmp_path / "workspace"))
    return profiles_root, profile, kanban


def _clear_kanban_env(monkeypatch):
    for var in ("HERMES_KANBAN_HOME", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
        monkeypatch.delenv(var, raising=False)


def _run_fixture_snapshot(tmp_path, monkeypatch, *, output_dir=None, sidecar_db=None):
    profiles_root, profile, kanban = _make_profile(tmp_path)
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    _clear_kanban_env(monkeypatch)
    output = output_dir or (tmp_path / "out")
    sidecar = sidecar_db or (tmp_path / "scratch" / "autonomy.db")
    args = _parser().parse_args(
        [
            "autonomy",
            "snapshot",
            "--profile",
            "nick-core-native",
            "--output-dir",
            str(output),
            "--sidecar-db",
            str(sidecar),
        ]
    )
    before = kanban.read_bytes()
    rc = autonomy_cli.cmd_autonomy(args)
    after = kanban.read_bytes()
    return rc, profile, kanban, before, after, output, sidecar


def test_autonomy_snapshot_help(capsys):
    parser = _parser()

    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["autonomy", "snapshot", "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "snapshot" in help_text
    assert "--profile" in help_text
    assert "--output-dir" in help_text
    assert "--sidecar-db" in help_text


def test_autonomy_snapshot_writes_temp_output_with_fixture_kanban(tmp_path, monkeypatch):
    rc, _profile, _kanban, before, after, output, sidecar = _run_fixture_snapshot(
        tmp_path, monkeypatch
    )

    assert rc == 0
    assert before == after
    assert sidecar.exists()
    assert (output / "NICK-INBOX-AUTONOMY-CONTROL-PLANE.md").exists()
    assert (output / "nick_inbox_autonomy_control_plane.json").exists()
    assert (output / "summary.json").exists()


def test_autonomy_snapshot_refuses_live_sidecar_path(tmp_path, monkeypatch):
    profiles_root, profile, _kanban = _make_profile(tmp_path)
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    live_sidecar = profile / autonomy_cli.LIVE_SIDECAR_REL
    args = _parser().parse_args(
        [
            "autonomy",
            "snapshot",
            "--profile",
            "nick-core-native",
            "--output-dir",
            str(tmp_path / "out"),
            "--sidecar-db",
            str(live_sidecar),
        ]
    )

    with pytest.raises(ValueError, match="live sidecar"):
        autonomy_cli.cmd_autonomy(args)

    assert not live_sidecar.exists()


def test_autonomy_snapshot_output_artifacts_are_0600(tmp_path, monkeypatch):
    rc, _profile, _kanban, _before, _after, output, sidecar = _run_fixture_snapshot(
        tmp_path, monkeypatch
    )

    assert rc == 0
    paths = [path for path in output.rglob("*") if path.is_file()] + [sidecar]
    assert paths
    for path in paths:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path


def test_autonomy_snapshot_acceptance_passes_on_fixture(tmp_path, monkeypatch):
    rc, _profile, _kanban, _before, _after, output, _sidecar = _run_fixture_snapshot(
        tmp_path, monkeypatch
    )

    acceptance = json.loads((output / "acceptance_checks.json").read_text(encoding="utf-8"))
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert rc == 0
    assert acceptance["ok"] is True
    assert all(acceptance["checks"].values())
    assert summary["acceptance_ok"] is True


def test_autonomy_snapshot_does_not_write_kanban_db(tmp_path, monkeypatch):
    rc, _profile, _kanban, before, after, _output, _sidecar = _run_fixture_snapshot(
        tmp_path, monkeypatch
    )

    assert rc == 0
    assert before == after


def test_autonomy_snapshot_does_not_write_old_live_artifact_dir(tmp_path, monkeypatch):
    profiles_root, profile, kanban = _make_profile(tmp_path)
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    old_dir = profile / autonomy_cli.OLD_LIVE_ARTIFACT_REL
    old_dir.mkdir(parents=True)
    marker = old_dir / "marker.txt"
    marker.write_text("unchanged", encoding="utf-8")
    before = marker.read_bytes()

    args = _parser().parse_args(
        [
            "autonomy",
            "snapshot",
            "--profile",
            "nick-core-native",
            "--sidecar-db",
            str(tmp_path / "scratch" / "autonomy.db"),
        ]
    )
    (tmp_path / "workspace").mkdir()
    monkeypatch.chdir(tmp_path / "workspace")
    assert autonomy_cli.cmd_autonomy(args) == 0

    assert kanban.exists()
    assert marker.read_bytes() == before


def test_autonomy_snapshot_refuses_old_live_artifact_dir(tmp_path, monkeypatch):
    profiles_root, profile, _kanban = _make_profile(tmp_path)
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    args = _parser().parse_args(
        [
            "autonomy",
            "snapshot",
            "--profile",
            "nick-core-native",
            "--output-dir",
            str(profile / autonomy_cli.OLD_LIVE_ARTIFACT_REL / "nested"),
            "--sidecar-db",
            str(tmp_path / "scratch" / "autonomy.db"),
        ]
    )

    with pytest.raises(ValueError, match="old live artifact"):
        autonomy_cli.cmd_autonomy(args)


def _run_snapshot_for_profile(tmp_path, profiles_root, *, output=None, sidecar=None):
    output = output or (tmp_path / "out")
    sidecar = sidecar or (tmp_path / "scratch" / "autonomy.db")
    args = _parser().parse_args(
        [
            "autonomy",
            "snapshot",
            "--profile",
            "nick-core-native",
            "--output-dir",
            str(output),
            "--sidecar-db",
            str(sidecar),
        ]
    )
    rc = autonomy_cli.cmd_autonomy(args)
    return rc, output, sidecar


def test_autonomy_snapshot_reads_active_board_from_boards_store(tmp_path, monkeypatch):
    profiles_root, profile, legacy = _make_profile(tmp_path)
    # Stale legacy per-profile DB has a different task than the boards store.
    board_db = _make_kanban_db(
        tmp_path / "kanban" / "boards" / "studio-board" / "kanban.db",
        task_id="t_boards_store",
        title="Refresh studio board snapshot fixture",
    )
    (tmp_path / "kanban" / "current").write_text("studio-board\n", encoding="utf-8")
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    _clear_kanban_env(monkeypatch)

    rc, output, _sidecar = _run_snapshot_for_profile(tmp_path, profiles_root)

    assert rc == 0
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert summary["kanban_db_path"] == str(board_db.resolve())
    assert summary["kanban_board"] == "studio-board"
    assert summary["kanban_source"] == "boards-store"
    payload = (output / "nick_inbox_autonomy_control_plane.json").read_text(encoding="utf-8")
    assert "t_boards_store" in payload
    assert "t_cli_snapshot" not in payload
    assert legacy.exists()


def test_autonomy_snapshot_falls_back_to_legacy_when_current_missing(tmp_path, monkeypatch):
    profiles_root, profile, legacy = _make_profile(tmp_path)
    # Boards store absent: no <root>/kanban/current and no <root>/kanban.db.
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    _clear_kanban_env(monkeypatch)

    rc, output, _sidecar = _run_snapshot_for_profile(tmp_path, profiles_root)

    assert rc == 0
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert summary["kanban_db_path"] == str(legacy.resolve())
    assert summary["kanban_board"] is None
    assert summary["kanban_source"] == "legacy-profile"
    payload = (output / "nick_inbox_autonomy_control_plane.json").read_text(encoding="utf-8")
    assert "t_cli_snapshot" in payload


def test_autonomy_snapshot_prefers_default_board_root_db_over_legacy(tmp_path, monkeypatch):
    profiles_root, profile, _legacy = _make_profile(tmp_path)
    # Boards store exists with active board 'default' → <root>/kanban.db wins.
    root_db = _make_kanban_db(
        tmp_path / "kanban.db",
        task_id="t_root_default_board",
        title="Track default board root fixture",
    )
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    _clear_kanban_env(monkeypatch)

    rc, output, _sidecar = _run_snapshot_for_profile(tmp_path, profiles_root)

    assert rc == 0
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert summary["kanban_db_path"] == str(root_db.resolve())
    assert summary["kanban_board"] == "default"
    assert summary["kanban_source"] == "boards-store"
    payload = (output / "nick_inbox_autonomy_control_plane.json").read_text(encoding="utf-8")
    assert "t_root_default_board" in payload


def test_resolve_kanban_db_path_honours_board_env_override(tmp_path, monkeypatch):
    profiles_root, profile, _legacy = _make_profile(tmp_path)
    env_db = _make_kanban_db(
        tmp_path / "kanban" / "boards" / "env-board" / "kanban.db",
        task_id="t_env_board",
    )
    (tmp_path / "kanban" / "current").write_text("env-board\n", encoding="utf-8")
    _clear_kanban_env(monkeypatch)
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "env-board")

    path, board, source = autonomy_cli._resolve_kanban_db_path(profile)

    assert path == env_db.resolve()
    assert board == "env-board"
    assert source == "boards-store"


def test_autonomy_snapshot_does_not_expose_dashboard_route():
    routes = (autonomy_cli.Path(__file__).parents[2] / "hermes_cli" / "web_server.py").read_text(
        encoding="utf-8",
        errors="replace",
    )

    assert "autonomy-control-plane" not in routes
    assert "/api/autonomy" not in routes


def _write_generated(output_dir, text):
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "NICK-INBOX.md").write_text(text, encoding="utf-8")


def _min_payload():
    # Minimal payload that passes every non-text check so we isolate the
    # placeholder-phrase gates.
    return {
        "inbox_views": {
            "executive_view": {"primary_cards": [], "highest_roi": {"title": "x"}},
            "validation": {"ok": True},
        }
    }


def test_acceptance_review_blocker_gate_allows_preview_blocker(tmp_path):
    # Regression: "premium-preview blocker" contains the substring "review
    # blocker" but is legitimate copy — the word-boundary gate must allow it.
    out = tmp_path / "out"
    _write_generated(out, "Triage Tiny Rhythm release-doctor premium-preview blocker")
    report = autonomy_cli._acceptance_report(_min_payload(), output_dir=out, permission_ok=True)
    assert report["checks"]["no_review_blocker"] is True


def test_acceptance_review_blocker_gate_allows_code_review_blocker(tmp_path):
    # Regression (2026-08-10 freeze): packet hard-gate copy
    # "code-review blocker" was tripping \breview blocker\b because '-' is a
    # non-word char, which stalled daily autonomy snapshot promotion for ~32d.
    out = tmp_path / "out"
    _write_generated(
        out,
        "Do not mark the existing code-review blocker `t_053c137a` done "
        "unless human/code-review criteria are actually satisfied.",
    )
    report = autonomy_cli._acceptance_report(_min_payload(), output_dir=out, permission_ok=True)
    assert report["checks"]["no_review_blocker"] is True


def test_acceptance_review_blocker_gate_catches_placeholder(tmp_path):
    out = tmp_path / "out"
    _write_generated(out, "suggested_action: review blocker")
    report = autonomy_cli._acceptance_report(_min_payload(), output_dir=out, permission_ok=True)
    assert report["checks"]["no_review_blocker"] is False


def test_acceptance_not_recorded_gate_word_boundary(tmp_path):
    out = tmp_path / "out"
    _write_generated(out, "value not recorded yet")
    report = autonomy_cli._acceptance_report(_min_payload(), output_dir=out, permission_ok=True)
    assert report["checks"]["no_not_recorded"] is False
