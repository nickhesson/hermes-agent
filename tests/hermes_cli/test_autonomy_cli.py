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


def _make_profile(tmp_path):
    profiles_root = tmp_path / "profiles"
    profile = profiles_root / "nick-core-native"
    (profile / "cron").mkdir(parents=True)
    (profile / "cron" / "jobs.json").write_text(json.dumps({"jobs": []}), encoding="utf-8")
    kanban = profile / "kanban.db"
    conn = sqlite3.connect(kanban)
    conn.execute(
        "CREATE TABLE tasks ("
        "id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, "
        "consecutive_failures INTEGER, created_at INTEGER, workspace_path TEXT, "
        "last_failure_error TEXT, result TEXT, block_kind TEXT)"
    )
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "t_cli_snapshot",
            "Repair local CLI snapshot acceptance",
            "Local worktree-only report generation failed twice; inspect logs before retry.",
            "ready",
            2,
            1,
            str(tmp_path / "workspace"),
            "pytest fixture failure with changed local assertion",
            "local assertion failed twice",
            "approval required",
        ),
    )
    conn.commit()
    conn.close()
    return profiles_root, profile, kanban


def _run_fixture_snapshot(tmp_path, monkeypatch, *, output_dir=None, sidecar_db=None):
    profiles_root, profile, kanban = _make_profile(tmp_path)
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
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


def test_autonomy_snapshot_does_not_expose_dashboard_route():
    routes = (autonomy_cli.Path(__file__).parents[2] / "hermes_cli" / "web_server.py").read_text(
        encoding="utf-8",
        errors="replace",
    )

    assert "autonomy-control-plane" not in routes
    assert "/api/autonomy" not in routes
