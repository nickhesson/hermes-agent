"""Retry a gateway boot refusal only before a cron admission could have happened."""
from contextlib import asynccontextmanager

import pytest

from cron import jobs, scheduler, scheduler_authority
from hermes_cli import gateway_client


@pytest.mark.parametrize("state,retry", [("starting", True), ("draining", True), ("inaccessible", False)])
def test_gateway_refusal_retries_before_alerting(tmp_path, monkeypatch, state, retry):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    @asynccontextmanager
    async def unavailable():
        raise gateway_client.GatewayUnavailableError("Gateway starting: deadline", state, "deadline")
        yield

    monkeypatch.setattr(gateway_client, "connect_gateway", unavailable)
    monkeypatch.setattr("gateway.session_cron.owner_for_home", lambda home: None)
    job = jobs.create_job("collect receipts", "every 15m", deliver="telegram:owner")
    sent = []
    monkeypatch.setattr(scheduler, "_deliver_result", lambda *a, **kw: sent.append(a))
    scheduler.run_one_job(job)
    current = jobs.get_job(job["id"])
    assert current["last_status"] == "error"
    assert bool(current.get("unreachable_retry")) is retry
    if retry:
        assert current["unreachable_retry"]["attempt"] == 1
        assert sent == []


def test_disconnect_after_admission_is_never_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    class Peer:
        async def rpc(self, *a, **kw):
            raise gateway_client.GatewayUnavailableError("connection lost", "starting")

    @asynccontextmanager
    async def connected():
        yield Peer()

    monkeypatch.setattr(gateway_client, "connect_gateway", connected)
    monkeypatch.setattr("gateway.session_cron.owner_for_home", lambda home: None)
    job = {"id": "receipts", "execution_id": "possibly-accepted"}
    with pytest.raises(scheduler_authority.CronExecutionUnknown):
        scheduler_authority.run_canonical_job(job)
    assert not job.get("_model_unreachable")
    assert scheduler_authority.journal_path(job["id"], job["execution_id"]).exists()
