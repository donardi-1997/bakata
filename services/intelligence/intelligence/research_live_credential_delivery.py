"""Private per-page credential delivery; no launcher or provider client.

Only the reviewed controller may supply the SDK client and isolated
invocation. The invocation receives a bounded frame for stdin, never argv,
environment, a disk exchange, or logging. Do not expose the callback publicly.
"""
from dataclasses import asdict
import hashlib
import json
import time

from .research_credentials import SecretBinding, load_pinned
from .research_live_pilot import PilotLedger

FRAME_SCHEMA = "bakata-dropify-live-page-credential-v1"


def binding_ref(binding):
    if type(binding) is not SecretBinding:
        raise ValueError("Pinned credential binding required")
    return hashlib.sha256(json.dumps(asdict(binding),sort_keys=True,separators=(",",":")).encode()).hexdigest()


def delivery(ledger, binding, client, invoke, *, clock=time.time):
    """Return a launch_page callback bound to the authorized ledger and secret.

    Client must be regional, no retries or debug logging; invoke must use
    private stdin, a fixed image and independently verified egress/deadline.
    A secret or invocation failure retains the reservation. No fallback.
    """
    if type(ledger) is not PilotLedger or type(binding) is not SecretBinding:
        raise ValueError("Dedicated pilot ledger and secret binding required")
    ref = binding_ref(binding)
    def reserved(scope):
        with ledger._txn():
            state, page = ledger._reservation(scope,"reserved")
            now = int(clock())
            if (state["source_ref"] != ref or state["store"] != binding.store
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
            credential = load_pinned(client,binding)
            reserved(scope)
            remaining = min(deadline,scope["until"],reserved_at+45)-clock()
            if remaining <= 0:
                raise ValueError()
            frame = json.dumps({"schema":FRAME_SCHEMA,"store_id":credential.store,
                 "binding_ref":ref,"token":credential.token},separators=(",",":")).encode("ascii")
            if len(frame)>4096:
                raise ValueError()
            raw = invoke(scope,stdin=frame,timeout=remaining)
            if not isinstance(raw,bytes):
                raise ValueError()
            return raw
        except Exception:
            raise ValueError("Private page delivery blocked or uncertain; do not retry") from None
    return launch_page
