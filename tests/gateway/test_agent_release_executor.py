"""Regression tests for the bounded agent-release executor.

2026-07-01 incident: the previous thread-per-eviction design leaked
~3600 daemon threads over ~2 days when release_clients() hung against a
dead upstream, wedging the entire gateway (webui, api_server, cockpit
all hung-but-listening).  _schedule_agent_release must:

- run releases on a shared pool bounded at _AGENT_RELEASE_MAX_WORKERS
- never spawn a new thread per eviction
- drop (not queue) work once the backlog hits _AGENT_RELEASE_MAX_BACKLOG
"""

import threading
import time


def _make_runner():
    from gateway.run import GatewayRunner

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._agent_cache = {}
    runner._agent_cache_lock = threading.Lock()
    return runner


class _FakeAgent:
    def __init__(self, release_event=None, released_log=None):
        self._release_event = release_event
        self._released_log = released_log if released_log is not None else []

    def release_clients(self):
        if self._release_event is not None:
            # Simulate a teardown hung on a dead upstream.
            self._release_event.wait(timeout=30)
        self._released_log.append(self)


class TestBoundedRelease:
    def test_release_runs_and_completes(self):
        runner = _make_runner()
        released = []
        agent = _FakeAgent(released_log=released)
        runner._schedule_agent_release(agent, "test")
        deadline = time.time() + 5
        while not released and time.time() < deadline:
            time.sleep(0.01)
        assert released == [agent]

    def test_none_agent_is_ignored(self):
        runner = _make_runner()
        runner._schedule_agent_release(None, "test")
        assert getattr(runner, "_agent_release_executor", None) is None

    def test_custom_release_target_runs_on_bounded_pool(self):
        runner = _make_runner()
        agent = _FakeAgent()
        calls = []
        complete = threading.Event()

        def _target(evicted_agent):
            calls.append((evicted_agent, threading.current_thread().name))
            complete.set()

        runner._schedule_agent_release(
            agent,
            "custom",
            release_target=_target,
        )

        assert complete.wait(timeout=5)
        assert len(calls) == 1
        assert calls[0][0] is agent
        assert calls[0][1].startswith("agent-release")

    def test_hung_releases_do_not_grow_threads_unboundedly(self):
        runner = _make_runner()
        hang = threading.Event()  # never set until cleanup
        try:
            before = threading.active_count()
            for i in range(40):
                runner._schedule_agent_release(_FakeAgent(release_event=hang), f"hung-{i}")
            time.sleep(0.3)
            grown = threading.active_count() - before
            # Old behavior: +40 threads.  New behavior: at most the pool size.
            assert grown <= runner._AGENT_RELEASE_MAX_WORKERS, (
                f"thread count grew by {grown}; release work must stay on the "
                f"bounded pool ({runner._AGENT_RELEASE_MAX_WORKERS} workers)"
            )
        finally:
            hang.set()

    def test_backlog_cap_drops_instead_of_queueing_forever(self):
        runner = _make_runner()
        hang = threading.Event()
        try:
            for i in range(runner._AGENT_RELEASE_MAX_BACKLOG + 20):
                runner._schedule_agent_release(_FakeAgent(release_event=hang), f"b-{i}")
            assert runner._agent_release_backlog <= runner._AGENT_RELEASE_MAX_BACKLOG
        finally:
            hang.set()

    def test_backlog_drains_after_hang_clears(self):
        runner = _make_runner()
        hang = threading.Event()
        released = []
        for i in range(10):
            runner._schedule_agent_release(
                _FakeAgent(release_event=hang, released_log=released), f"d-{i}"
            )
        hang.set()
        deadline = time.time() + 10
        while len(released) < 10 and time.time() < deadline:
            time.sleep(0.01)
        assert len(released) == 10
        deadline = time.time() + 5
        while runner._agent_release_backlog and time.time() < deadline:
            time.sleep(0.01)
        assert runner._agent_release_backlog == 0
