"""Tests for the top-level `./hermes` launcher script."""

import runpy
import sys
import types
from pathlib import Path


def test_launcher_delegates_to_argparse_entrypoint(monkeypatch):
    """`./hermes` should use `hermes_cli.main`, not the legacy Fire wrapper."""
    launcher_path = Path(__file__).resolve().parents[2] / "hermes"
    called = []

    fake_main_module = types.ModuleType("hermes_cli.main")

    def fake_main():
        called.append("hermes_cli.main")

    fake_main_module.main = fake_main
    monkeypatch.setitem(sys.modules, "hermes_cli.main", fake_main_module)

    fake_cli_module = types.ModuleType("cli")

    def legacy_cli_main(*args, **kwargs):
        raise AssertionError("launcher should not import cli.main")

    fake_cli_module.main = legacy_cli_main
    monkeypatch.setitem(sys.modules, "cli", fake_cli_module)

    fake_fire_module = types.ModuleType("fire")

    def legacy_fire(*args, **kwargs):
        raise AssertionError("launcher should not invoke fire.Fire")

    fake_fire_module.Fire = legacy_fire
    monkeypatch.setitem(sys.modules, "fire", fake_fire_module)

    monkeypatch.setattr(sys, "argv", [str(launcher_path), "gateway", "status"])

    runpy.run_path(str(launcher_path), run_name="__main__")

    assert called == ["hermes_cli.main"]


# ── Re-exec into the checkout venv ─────────────────────────────────────────
#
# `./hermes` runs under whatever `python3` is first on PATH.  Outside an
# activated venv that interpreter usually lacks PyYAML & co, so the launcher
# re-runs itself under the checkout's own `.venv` instead of crashing.

import importlib.util
import os
import shutil

import pytest

_REPO_LAUNCHER = Path(__file__).resolve().parents[2] / "hermes"


class _Execd(Exception):
    pass


def _make_checkout(tmp_path, *, with_venv=True):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    launcher = checkout / "hermes"
    shutil.copy2(_REPO_LAUNCHER, launcher)
    if with_venv:
        bin_dir = checkout / ".venv" / "bin"
        bin_dir.mkdir(parents=True)
        python = bin_dir / "python"
        python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        python.chmod(0o755)
    return checkout, launcher


def _install_fakes(monkeypatch, *, deps_present):
    calls = {"execv": [], "main": 0}

    def fake_execv(path, argv):
        calls["execv"].append((path, list(argv)))
        raise _Execd()

    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, *args, **kwargs):
        if name in ("yaml", "dotenv") and not deps_present:
            return None
        return real_find_spec(name, *args, **kwargs)

    fake_main_module = types.ModuleType("hermes_cli.main")

    def fake_main():
        calls["main"] += 1

    fake_main_module.main = fake_main
    monkeypatch.setitem(sys.modules, "hermes_cli.main", fake_main_module)
    monkeypatch.setattr(os, "execv", fake_execv)
    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    return calls


@pytest.mark.skipif(os.name != "posix", reason="re-exec is POSIX-only")
def test_launcher_reexecs_into_checkout_venv_when_core_deps_missing(tmp_path, monkeypatch):
    checkout, launcher = _make_checkout(tmp_path)
    calls = _install_fakes(monkeypatch, deps_present=False)
    monkeypatch.setattr(sys, "argv", [str(launcher), "-p", "coder", "--version"])

    with pytest.raises(_Execd):
        runpy.run_path(str(launcher), run_name="__main__")

    venv_python = str(checkout / ".venv" / "bin" / "python")
    assert calls["execv"] == [
        (venv_python, [venv_python, os.path.realpath(launcher), "-p", "coder", "--version"])
    ]
    assert calls["main"] == 0


def test_launcher_does_not_reexec_when_core_deps_present(tmp_path, monkeypatch):
    _checkout, launcher = _make_checkout(tmp_path)
    calls = _install_fakes(monkeypatch, deps_present=True)
    monkeypatch.setattr(sys, "argv", [str(launcher), "--version"])

    runpy.run_path(str(launcher), run_name="__main__")

    assert calls["execv"] == []
    assert calls["main"] == 1


def test_launcher_does_not_loop_when_already_in_checkout_venv(tmp_path, monkeypatch):
    """A checkout venv that is itself missing deps must not exec itself forever."""
    checkout, launcher = _make_checkout(tmp_path)
    calls = _install_fakes(monkeypatch, deps_present=False)
    monkeypatch.setattr(sys, "prefix", str(checkout / ".venv"))
    monkeypatch.setattr(sys, "argv", [str(launcher), "--version"])

    runpy.run_path(str(launcher), run_name="__main__")

    assert calls["execv"] == []
    assert calls["main"] == 1


def test_launcher_without_a_checkout_venv_imports_directly(tmp_path, monkeypatch):
    """Nix store copies and Docker images have no venv beside the launcher."""
    _checkout, launcher = _make_checkout(tmp_path, with_venv=False)
    calls = _install_fakes(monkeypatch, deps_present=False)
    monkeypatch.setattr(sys, "argv", [str(launcher), "--version"])

    runpy.run_path(str(launcher), run_name="__main__")

    assert calls["execv"] == []
    assert calls["main"] == 1
