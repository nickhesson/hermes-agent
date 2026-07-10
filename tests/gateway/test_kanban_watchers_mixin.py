"""Tests for the extracted GatewayKanbanWatchersMixin (god-file Phase 3).

The kanban watcher loops were lifted out of gateway/run.py into a mixin that
GatewayRunner inherits. These tests confirm the mixin exposes the methods and
that GatewayRunner picks them up via the MRO (behavior-neutral relocation).
"""

from __future__ import annotations

import inspect

from gateway.kanban_watchers import GatewayKanbanWatchersMixin

KANBAN_METHODS = [
    "_kanban_notifier_watcher",
    "_kanban_dispatcher_watcher",
    "_kanban_advance",
    "_kanban_unsub",
    "_kanban_rewind",
    "_deliver_kanban_artifacts",
]


def test_mixin_defines_kanban_methods():
    for m in KANBAN_METHODS:
        assert hasattr(GatewayKanbanWatchersMixin, m), f"mixin missing {m}"


def test_gateway_runner_inherits_mixin():
    # Import here so a heavy gateway import only happens if the first test passed.
    from gateway.run import GatewayRunner

    assert issubclass(GatewayRunner, GatewayKanbanWatchersMixin)
    # Each kanban method resolves to the mixin's implementation via the MRO.
    for m in KANBAN_METHODS:
        owner = next(c for c in GatewayRunner.__mro__ if m in c.__dict__)
        assert owner is GatewayKanbanWatchersMixin, (
            f"{m} resolved to {owner.__name__}, expected the mixin"
        )


def test_watcher_loops_are_coroutines():
    # The two long-running watchers are async loops.
    assert inspect.iscoroutinefunction(GatewayKanbanWatchersMixin._kanban_notifier_watcher)
    assert inspect.iscoroutinefunction(GatewayKanbanWatchersMixin._kanban_dispatcher_watcher)


def test_singleton_dispatcher_lock_is_exclusive(tmp_path):
    """Only one holder of the dispatcher lock at a time — the backstop that
    stops concurrent dispatchers double reclaiming and corrupting shared
    kanban SQLite index pages under wal_autocheckpoint=0."""
    import os

    from gateway.kanban_watchers import _acquire_singleton_lock, _release_singleton_lock

    lock = tmp_path / "kanban" / ".dispatcher.lock"

    h1, st1 = _acquire_singleton_lock(lock)
    assert st1 == "held" and h1 is not None

    # A second acquire while the first is held must be refused, not granted.
    h2, st2 = _acquire_singleton_lock(lock)
    assert st2 == "contended" and h2 is None

    # Releasing the first lets a fresh acquire succeed (lock is reusable).
    _release_singleton_lock(h1)
    h3, st3 = _acquire_singleton_lock(lock)
    assert st3 == "held" and h3 is not None
    _release_singleton_lock(h3)


def test_workspace_archive_gc_sweep_removes_expired_archives(tmp_path, monkeypatch):
    """The dispatcher's daily sweep delegates to gc_archived_workspaces per
    board: an expired archive of a done task goes, a fresh one stays."""
    import os
    import time
    from pathlib import Path

    from gateway.kanban_watchers import _workspace_archive_gc_sweep
    from hermes_cli import kanban_db as kb

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()

    def _archived_done_task(conn, title):
        tid = kb.create_task(conn, title=title)
        task = kb.get_task(conn, tid)
        ws = kb.resolve_workspace(task)
        kb.set_workspace_path(conn, tid, ws)
        (ws / "out.txt").write_text("x\n", encoding="utf-8")
        kb.complete_task(conn, tid, result="ok")
        return tid, kb.workspaces_root().parent / "artifacts" / tid

    with kb.connect() as conn:
        old_tid, old_dir = _archived_done_task(conn, "expired")
        _, fresh_dir = _archived_done_task(conn, "fresh")
        past = time.time() - 45 * 24 * 3600
        os.utime(old_dir, (past, past))
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET completed_at = ? WHERE id = ?",
                (int(past), old_tid),
            )

    results = _workspace_archive_gc_sweep(kb, 30)

    assert not old_dir.exists()
    assert fresh_dir.is_dir()
    by_board = dict(results)
    assert kb.DEFAULT_BOARD in by_board
    assert [e["task_id"] for e in by_board[kb.DEFAULT_BOARD]["removed"]] == [old_tid]
