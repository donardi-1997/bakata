"""Fail-closed orchestration for one production dispatch over the durable latch.

Pure orchestration: the caller injects the latch client and the SSM sender.
No AWS SDK, credentials, retries or deployment verification live here. A lost
or ambiguous send outcome leaves the latch latched for reconciliation; the
command is never sent twice.
"""
import release_dispatch_latch as latch
import release_request_api as requests

SCHEMA = "bakata-control-dispatch-outcome-v1"


def _outcome(state, *, command_id=None, dispatched=False, claim=None, reason=None):
    row = {"schema": SCHEMA, "state": state, "command_id": command_id,
           "dispatched": dispatched, "deployment_verified": False}
    if claim is not None:
        row["latch"] = {"etag": claim["etag"], "version_id": claim["version_id"]}
    if reason is not None:
        row["reason"] = reason
    return row


def _reconcile(durable, claim, now):
    try:
        return durable.advance(claim, "reconciliation-required", now=now)
    except Exception:
        return None


def dispatch_once(durable, claim, *, send, now):
    """reserved -> send-intent -> one send -> command-recorded.

    ``send`` receives the send-intent latch row and must return the exact SSM
    command id. Any failure after intent is reconciliation-required: this
    function never retries and never reports a verified deployment.
    """
    if (type(claim) is not dict or type(claim.get("row")) is not dict
            or claim["row"].get("phase") != "reserved"):
        raise latch.Blocked("claim-not-reserved")
    intent = durable.advance(claim, "send-intent", now=now)
    try:
        command_id = send(intent["row"])
    except Exception:
        _reconcile(durable, intent, now)
        return _outcome("reconciliation-required", claim=intent,
                        reason="send-outcome-unknown")
    if not requests._matches(command_id, latch.COMMAND):
        _reconcile(durable, intent, now)
        return _outcome("reconciliation-required", claim=intent,
                        reason="command-id-invalid")
    try:
        recorded = durable.advance(intent, "command-recorded", now=now,
                                   command_id=command_id)
    except Exception:
        _reconcile(durable, intent, now)
        return _outcome("reconciliation-required", command_id=command_id,
                        claim=intent, reason="command-record-unverified")
    return _outcome("dispatched", command_id=command_id, dispatched=True,
                    claim=recorded)
