"""Private per-page credential delivery; no launcher or provider client.

Only the reviewed controller may supply the SDK client and isolated
invocation. The invocation receives a bounded frame for stdin, never argv,
environment, a disk exchange, or logging. Do not expose the callback publicly.

Two commitments are checked independently at delivery time and neither hash
accredits the other:

- provenance: the ledger plan's PRISTINE/sweep ``source_ref`` (the digest
  re-verified by ``verify_pristine_claim``/``verify_sweep_claim``), linked to
  the window admission's plan;
- credential: ``binding_ref(SecretBinding)`` plus the exact provider store,
  linked to the admission written by the controller.

The admission is the same durable document the worker re-verifies against the
reserved ledger before any secret is read.
"""
from dataclasses import asdict
import hashlib
import json
import re
import time

from .research_credentials import SecretBinding, load_pinned
from .research_live_pilot import PilotLedger

FRAME_SCHEMA = "bakata-dropify-live-page-credential-v2"
ADMISSION_SCHEMA = "bakata-census-window-admission-v3"


def binding_ref(binding):
    if type(binding) is not SecretBinding:
        raise ValueError("Pinned credential binding required")
    return hashlib.sha256(json.dumps(asdict(binding),sort_keys=True,separators=(",",":")).encode()).hexdigest()


def provenance_ref(value):
    """PRISTINE/sweep provenance commitment; never a secret binding."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Provenance reference required")
    return value


def _admission(value):
    """Only the four fields delivery itself consumes, strictly typed."""
    if (not isinstance(value, dict) or value.get("schema") != ADMISSION_SCHEMA
            or not isinstance(value.get("plan"), dict)
            or not isinstance(value.get("credential_ref"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["credential_ref"])
            or not isinstance(value.get("credential_store"), str)
            or not re.fullmatch(r"[1-9][0-9]{0,9}", value["credential_store"])):
        raise ValueError("Verified window admission required")
    return value


def delivery(ledger, binding, client, invoke, *, admission, clock=time.time):
    """Return a launch_page callback bound to the authorized ledger and secret.

    Client must be regional, no retries or debug logging; invoke must use
    private stdin, a fixed image and independently verified egress/deadline.
    The admission must be the worker-verified window admission whose plan
    equals the reserved ledger plan. A secret or invocation failure retains
    the reservation. No fallback.
    """
    if type(ledger) is not PilotLedger or type(binding) is not SecretBinding:
        raise ValueError("Dedicated pilot ledger and secret binding required")
    admitted = _admission(admission)
    plan = admitted["plan"]
    provenance = provenance_ref(plan.get("source_ref"))
    credential = binding_ref(binding)
    def reserved(scope):
        with ledger._txn():
            state, page = ledger._reservation(scope,"reserved")
            now = int(clock())
            if (state["source_ref"] != provenance
                    or state["store"] != plan.get("store")
                    or state["store"] != binding.store
                    or plan.get("store") != binding.store
                    or admitted["credential_ref"] != credential
                    or admitted["credential_store"] != binding.store
                    or not page["reserved_at"] <= now < state["until"]
                    or now-page["reserved_at"] > 45):
                raise ValueError("Credential scope not authorized")
            return page["reserved_at"]
    def launch_page(scope, *, timeout):
        try:
            if type(timeout) not in (int,float) or not 0 < timeout <= 35:
                raise ValueError()
            deadline = clock()+timeout
            reserved_at = reserved(scope)
            credential_value = load_pinned(client,binding)
            reserved(scope)
            remaining = min(deadline,scope["until"],reserved_at+45)-clock()
            if remaining <= 0:
                raise ValueError()
            frame = json.dumps({"schema":FRAME_SCHEMA,"store_id":credential_value.store,
                 "binding_ref":credential,"provenance_ref":provenance,
                 "token":credential_value.token},separators=(",",":")).encode("ascii")
            if len(frame)>4096:
                raise ValueError()
            raw = invoke(scope,stdin=frame,timeout=remaining)
            if not isinstance(raw,bytes):
                raise ValueError()
            return raw
        except Exception:
            raise ValueError("Private page delivery blocked or uncertain; do not retry") from None
    return launch_page
