"""Dated incident notices and durable, current-state-checked recovery delivery."""

from cron import delivery_queue, incidents
from cron.jobs import get_job
from hermes_time import now


def failure_context(job: dict) -> str:
    """A failure notice describes one attempt, never an undated permanent outage."""
    text = f"\nFailed run: {now().isoformat(timespec='seconds')}."
    if job.get('_gateway_unreachable'):
        attempts = int((job.get('unreachable_retry') or {}).get('attempt') or 0)
        text += f" Gateway unavailable before submission; automatic retries attempted: {attempts}."
    return text + f" Current status and history: `hermes cron runs {job['id']}`."


def queue_recoveries(job: dict) -> None:
    """Keep pending state across an enqueue failure; the queue's key prevents duplicates."""
    for incident in incidents.pending_recoveries(job['id']):
        resolved = incident['closed_at']
        key = f"recovery:{incident['id']}:{resolved}"
        payload = dict(job, execution_id=key, _recovery_incident_id=incident['id'],
                       _incident_resolved_at=resolved)
        payload.pop('_failure_incident_id', None)
        payload.pop('last_delivery_queued', None)
        content = (
            f"✅ Cron '{job.get('name') or job['id']}' recovered. "
            f"The run completed successfully at {resolved}. "
            f"The earlier failure alert (last failure: {incident['last_seen_at']}) is resolved. "
            "This confirms job completion, not an independent audit of its output."
        )
        delivery_queue.enqueue(key, payload, content, for_failure=True)
        incidents.recovery_queued(incident['id'], resolved)


def notice_is_current(job: dict) -> bool:
    """Recheck immediately before sending; never resurrect a recovered/acknowledged alert."""
    recovery = job.get('_recovery_incident_id')
    iid = recovery or job.get('_failure_incident_id')
    if not iid:
        return True
    incident = incidents.get_incident(iid)
    if incident is None:
        return False
    if recovery:
        current_job = get_job(job['id'])
        if current_job is None or incidents.failed_since(job['id'], job['_incident_resolved_at']):
            return False
        return (incident['state'] == 'resolved'
                and incident['closed_at'] == job.get('_incident_resolved_at'))
    seen = job.get('_failure_incident_seen_at')
    return (incident['state'] in {'detected', 'alerted'}
            and (seen is None or incident['last_seen_at'] == seen))


def drain_incident_queue(adapters, loop) -> int:
    """Send queued worker results through this gateway's live adapters."""
    from cron import scheduler
    from cron.delivery_queue import _path, drain

    # Only restart-safe workers create the queue file.  Every gateway (macOS,
    # Windows, launchd, Docker) runs this housekeeping tick, so skip the sqlite
    # open/create entirely until a worker has actually queued something.
    if not _path().exists():
        return 0
    def send(queued_job, queued_content, queued_for_failure):
        if not notice_is_current(queued_job):
            queued_job["_notification_all_targets_suppressed"] = True
            return None
        error = scheduler._deliver_result(
            queued_job, queued_content, adapters=adapters, loop=loop,
            for_failure=queued_for_failure,
        )
        # The ping left the process: book the incident alerted. A notice every target hid
        # (warning notifications suppressed) is a durable disposition, not an alert.
        if (not error and queued_for_failure
                and not queued_job.get("_notification_all_targets_suppressed")
                and not queued_job.get("last_delivery_reached_none")
                and scheduler._resolve_delivery_targets(queued_job, for_failure=True)):
            scheduler._mark_incident_alerted(queued_job.get("_failure_incident_id"),
                                            queued_job.get("_failure_incident_seen_at"),
                                            confirmed=not bool(queued_job.get("last_delivery_unverified")))
            # A successful run can resolve the incident while this send is in flight.
            queue_recoveries(queued_job)
        return error

    return drain(send)
