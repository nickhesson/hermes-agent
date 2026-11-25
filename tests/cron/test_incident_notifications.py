"""Owner notices follow current incident state, including silent job recovery."""
from cron import delivery_queue, incidents, jobs, scheduler


def setup_job(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    job = jobs.create_job("receipts", "every 15m", deliver="local", failure_deliver="telegram:owner")
    sent = []
    monkeypatch.setattr(scheduler, "_deliver_result", lambda job, text, **kw: sent.append((job, text, kw)))
    return job, sent


def test_alerted_incident_gets_one_recovery_on_failure_route(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "startup timeout")
    scheduler._mark_incident_alerted(iid)
    for _ in range(2):
        content, *_ = scheduler._compose_run_delivery(job, success=True, error=None,
                                                     final_response="[SILENT]", output_file=None)
        assert content == "[SILENT]"
        scheduler.drain_delivery_queue({}, None)
    assert len(sent) == 1
    assert "recovered" in sent[0][1].lower()
    assert "startup timeout" not in sent[0][1]  # concise and no raw error re-broadcast
    assert sent[0][2]["for_failure"] is True
    assert incidents.get_incident(iid)["state"] == "resolved"


def test_undelivered_failure_is_suppressed_after_recovery(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "startup timeout")
    delivery_queue.enqueue("old-failure", {**job, "_failure_incident_id": iid}, "failed", for_failure=True)
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    scheduler.drain_delivery_queue({}, None)
    assert sent == []
    assert delivery_queue.get_status("old-failure")["status"] == "suppressed"
    assert incidents.get_incident(iid)["state"] == "resolved"


def test_recovery_is_withheld_if_job_fails_again_before_delivery(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "startup timeout")
    scheduler._mark_incident_alerted(iid)
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    incidents.upsert_incident(job["id"], "startup timeout")
    scheduler.drain_delivery_queue({}, None)
    assert sent == []


def test_failure_notice_is_dated(tmp_path, monkeypatch):
    job, _ = setup_job(tmp_path, monkeypatch)
    content, *_ = scheduler._compose_run_delivery(job, success=False, error="startup timeout",
                                                 final_response="", output_file=None)
    assert "Failed run:" in content


def test_unsent_or_acknowledged_failures_do_not_send_recovery(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    incidents.upsert_incident(job["id"], "never alerted")
    iid, _ = incidents.upsert_incident(job["id"], "already acknowledged")
    scheduler._mark_incident_alerted(iid)
    incidents.ack_incident(iid)
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    scheduler.drain_delivery_queue({}, None)
    assert sent == []


def test_recovery_enqueue_failure_is_recoverable_without_duplicate(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "temporary failure")
    scheduler._mark_incident_alerted(iid)
    enqueue = delivery_queue.enqueue
    monkeypatch.setattr(delivery_queue, "enqueue", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk busy")))
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    monkeypatch.setattr(delivery_queue, "enqueue", enqueue)
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    scheduler.drain_delivery_queue({}, None)
    assert len(sent) == 1


def test_a_different_new_failure_supersedes_pending_recovery(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    job, sent = setup_job(tmp_path, monkeypatch)
    clock = [datetime(2026, 11, 25, tzinfo=UTC)]
    monkeypatch.setattr(incidents, "_hermes_now", lambda: clock[0])
    iid, _ = incidents.upsert_incident(job["id"], "startup timeout")
    scheduler._mark_incident_alerted(iid)
    clock[0] += timedelta(minutes=5)
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    clock[0] += timedelta(minutes=5)
    incidents.upsert_incident(job["id"], "different failure")
    scheduler.drain_delivery_queue({}, None)
    assert sent == []


def test_resolution_during_failure_send_queues_recovery(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "temporary failure")
    delivery_queue.enqueue("racing-failure", {**job, "_failure_incident_id": iid}, "failed", for_failure=True)

    def send(payload, text, **kw):
        sent.append(text)
        if text == "failed":
            scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)

    monkeypatch.setattr(scheduler, "_deliver_result", send)
    scheduler.drain_delivery_queue({}, None)
    assert len(sent) == 2 and "recovered" in sent[1]
    assert incidents.get_incident(iid)["state"] == "resolved"


def test_empty_response_does_not_resolve_a_real_incident(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "previous failure")
    scheduler._mark_incident_alerted(iid)
    scheduler._compose_run_delivery(job, success=True, error=None, final_response=" ", output_file=None)
    scheduler.drain_delivery_queue({}, None)
    assert sent == []
    assert incidents.get_incident(iid)["state"] == "alerted"


def test_unconfirmed_transport_still_throttles_but_does_not_claim_recovery(tmp_path, monkeypatch):
    job, sent = setup_job(tmp_path, monkeypatch)
    iid, _ = incidents.upsert_incident(job["id"], "failure")
    scheduler._mark_incident_alerted(iid, confirmed=False)
    assert scheduler._upsert_incident_for_failure(job, "failure")[0] is True
    scheduler._compose_run_delivery(job, success=True, error=None, final_response="[SILENT]", output_file=None)
    scheduler.drain_delivery_queue({}, None)
    assert sent == []


def test_worker_bookkeeping_cannot_upgrade_unconfirmed_queued_send(tmp_path, monkeypatch):
    from cron import executions, scheduler_bookkeeping
    job, _ = setup_job(tmp_path, monkeypatch)
    fire = executions.create_execution(job["id"], source="test")["id"]
    iid, _ = incidents.upsert_incident(job["id"], "failure")
    job["last_delivery_queued"] = fire
    delivery_queue.enqueue(fire, {**job, "_failure_incident_id": iid}, "failed", for_failure=True)

    def unconfirmed(payload, text, **kw):
        payload["last_delivery_unverified"] = True

    monkeypatch.setattr(scheduler, "_deliver_result", unconfirmed)
    scheduler.drain_delivery_queue({}, None)
    d = scheduler._RunDelivery(job, False, "failure", should_deliver=True, failure_incident_id=iid)
    assert scheduler_bookkeeping.finish_completed_run(d, None, fire)
    assert incidents.get_incident(iid)["alert_confirmed"] == 0
