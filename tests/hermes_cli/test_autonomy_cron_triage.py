from __future__ import annotations

import argparse
import hashlib
import json

import pytest

from hermes_cli.autonomy import cli as autonomy_cli
from hermes_cli.autonomy.cron_triage import (
    delivery_platforms,
    normalize_cause,
    platform_states,
    render_triage_text,
    triage_profile,
    triage_records,
)

TELEGRAM_OFF = "platform 'telegram' not configured/enabled"
CONFIG = {"platforms": {"telegram": {"enabled": False}, "discord": {"enabled": True}}}


def _job(job_id, name, **extra):
    record = {"id": job_id, "name": name, "enabled": True, "last_status": "ok", "deliver": "local"}
    record.update(extra)
    return record


def _records():
    return [
        _job("d1", "Cash-close watchdog", deliver="telegram:111", last_delivery_error=TELEGRAM_OFF),
        _job("d2", "GST watch", deliver="telegram", last_delivery_error=TELEGRAM_OFF),
        # Reaches telegram through `origin`; only its error names the platform.
        _job("d3", "Weekly meeting page", deliver="origin", last_delivery_error=TELEGRAM_OFF),
        _job(
            "f1",
            "Stock watch",
            last_status="error",
            failure_streak=1500,
            last_error="Script exited with code 1\nstderr:\nstock watch failed; run=20261204T161533-ee71334e1e3a; receipt=/x/latest.json",
        ),
        _job(
            "f2",
            "Stock watch (mirror)",
            last_status="error",
            failure_streak=40,
            last_error="Script exited with code 1\nstderr:\nstock watch failed; run=20261203T101010-aa11bb22cc33; receipt=/y/latest.json",
        ),
        _job("f3", "Family reminder", last_status="error", failure_streak=8, last_error="lucy_daily_error:lucy_telegram_not_connected"),
        # Delivers to telegram but has not run into it yet.
        _job("h1", "Monthly digest", deliver="telegram"),
        _job("h2", "Local report"),
        _job("p1", "Paused broken job", enabled=False, last_status="error", failure_streak=99, deliver="telegram"),
        _job("dc", "Discord job", deliver="discord", last_status="error", last_error="discord timed out"),
    ]


def test_platform_states_reads_explicit_flags_only():
    config = {
        "telegram": {"enabled": True},
        "platforms": {"telegram": {"enabled": False}, "discord": {"enabled": "yes"}, "slack": {}},
        "signal": {"enabled": False},
    }

    assert platform_states(config) == {"telegram": False, "signal": False}
    assert platform_states(None) == {}
    assert platform_states(["telegram"]) == {}


@pytest.mark.parametrize(
    ("deliver", "expected"),
    [
        ("telegram:123,local", {"telegram"}),
        (["discord:9", "photon"], {"discord", "photon"}),
        ("origin", set()),
        ("local", set()),
        (None, set()),
        ("", set()),
    ],
)
def test_delivery_platforms(deliver, expected):
    assert delivery_platforms(deliver) == expected


def test_normalize_cause_ignores_run_ids_paths_and_numbers():
    first = normalize_cause("Script exited with code 1; failed; run=20261204T161533-ee71334e1e3a; receipt=/a/b/latest.json")
    second = normalize_cause("Script exited with code 1; failed; run=20261203T101010-aa11bb22cc33; receipt=/c/latest.json")

    assert first == second
    assert normalize_cause("job 4ec752215f8c at 2026-12-04T10:15:34-06:00") == "job <id> at <time>"


def test_triage_groups_jobs_by_shared_cause_largest_first():
    report = triage_records(_records(), CONFIG)

    assert report["jobs_total"] == 10
    assert report["jobs_enabled"] == 9
    assert report["jobs_needing_attention"] == 7
    summary = [(group["kind"], [job["id"] for job in group["jobs"]]) for group in report["causes"]]
    assert summary == [
        ("delivery_misconfigured", ["d1", "d2", "d3"]),
        ("run_failed", ["f1", "f2"]),
        ("run_failed", ["f3"]),
        ("run_failed", ["dc"]),
    ]
    assert report["causes"][0]["cause"] == TELEGRAM_OFF
    # The paused job is not triaged.
    assert all(job["id"] != "p1" for group in report["causes"] for job in group["jobs"])


def test_triage_lists_disabled_platforms_and_every_job_that_depends_on_them():
    report = triage_records(_records(), CONFIG)

    (telegram,) = report["platforms_off"]
    assert telegram["platform"] == "telegram"
    assert [job["id"] for job in telegram["jobs_delivering_to_it"]] == ["d1", "d2", "h1"]
    assert [job["id"] for job in telegram["failing_jobs_naming_it"]] == ["f3", "d3"]
    assert telegram["already_undeliverable"] == 3


def test_triage_without_config_reports_no_platforms():
    report = triage_records(_records(), None)

    assert report["platforms_off"] == []
    assert report["jobs_needing_attention"] == 7


def test_render_triage_text():
    text = render_triage_text(triage_records(_records(), CONFIG), profile_name="nick")

    assert text.startswith("Cron triage for nick: 9 enabled jobs, 7 need attention.\n")
    assert (
        "  telegram: 3 jobs deliver to it (3 already failed delivery); 2 other jobs name it in their errors.\n"
        in text
    )
    assert f"  3 jobs cannot deliver: {TELEGRAM_OFF}\n" in text
    assert "  2 jobs failing, up to 1500 runs in a row: Script exited with code 1; stock watch failed;" in text
    assert "    Stock watch (f1), Stock watch (mirror) (f2)\n" in text


def test_render_triage_text_when_nothing_needs_attention():
    text = render_triage_text(triage_records([_job("h2", "Local report")], CONFIG), profile_name="nick")

    assert text == (
        "Cron triage for nick: 1 enabled jobs, 0 need attention.\n\nNo enabled job is failing or undeliverable.\n"
    )


def test_triage_redacts_secrets_in_errors():
    records = [_job("s1", "Leaky", last_status="error", last_error="upstream rejected api_key=abc123SECRETvalue456")]

    report = triage_records(records, CONFIG)

    assert "abc123SECRETvalue456" not in json.dumps(report)
    assert report["causes"][0]["cause"] == "upstream rejected [REDACTED]"


def _write_profile(root):
    (root / "cron").mkdir(parents=True)
    (root / "cron" / "jobs.json").write_text(json.dumps({"jobs": _records()}), encoding="utf-8")
    (root / "config.yaml").write_text(
        "platforms:\n  telegram:\n    enabled: false\n    token: not-a-real-token\n", encoding="utf-8"
    )


def _digest(root):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (root / "cron" / "jobs.json", root / "config.yaml")
    }


def test_triage_profile_reads_files_and_writes_nothing(tmp_path):
    profile = tmp_path / "nick"
    _write_profile(profile)
    before = _digest(profile)

    report = triage_profile(profile)

    assert report["jobs_needing_attention"] == 7
    assert report["platforms_off"][0]["platform"] == "telegram"
    assert "not-a-real-token" not in json.dumps(report)
    assert _digest(profile) == before
    assert sorted(path.name for path in profile.rglob("*")) == ["config.yaml", "cron", "jobs.json"]


def test_cron_triage_command_prints_text_and_json(tmp_path, monkeypatch, capsys):
    profiles_root = tmp_path / "profiles"
    _write_profile(profiles_root / "nick")
    monkeypatch.setattr(autonomy_cli, "DEFAULT_PROFILE_ROOT", profiles_root)
    parser = argparse.ArgumentParser(prog="hermes")
    autonomy_cli.add_parser(parser.add_subparsers(dest="command"), cmd_autonomy=autonomy_cli.cmd_autonomy)

    assert autonomy_cli.cmd_autonomy(parser.parse_args(["autonomy", "cron-triage", "--profile", "nick"])) == 0
    assert capsys.readouterr().out.startswith("Cron triage for nick: 9 enabled jobs, 7 need attention.")

    assert autonomy_cli.cmd_autonomy(parser.parse_args(["autonomy", "cron-triage", "--profile", "nick", "--json"])) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "nick"
    assert payload["jobs_needing_attention"] == 7
