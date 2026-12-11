"""Durable first-release maintenance coordination, before the outer receipt.

Candidate only: the reviewed caller owns the shared operations lock and
supplies exact host-bound callbacks. No CLI or automatic boot recovery.
A crash leaves the maintenance record and/or access latch in place.
"""
import os

import bakata_c1_swap_journal as j
from bakata_c1_descriptor import PreparedStore
from bakata_c1_terminal_archive import digest

NAME = "bridge-maintenance.json"
SCHEMA = "bakata-c1-bridge-maintenance-v1"
PHASES = ("prepared", "fenced", "stopped", "enrolled", "ready")


def validate(row):
    j.require(type(row) is dict and set(row)=={
        "schema","phase","prepared","review_sha256","prior_outer_sha256","migration_policy"
    } and row["schema"]==SCHEMA and row["phase"] in PHASES,
        "c1-bridge-maintenance-invalid")
    prepared=j.validate(row["prepared"])
    j.require(prepared["phase"]=="prepared" and j.is_id(row["review_sha256"])
              and j.is_id(row["prior_outer_sha256"])
              and row["migration_policy"] in ("no-data-change","backward-compatible"),
              "c1-bridge-maintenance-binding-invalid")
    return row


class MaintenanceJournal(j.Journal):
    validate_record=staticmethod(validate)

    def __init__(self, ledger):
        self.ledger=ledger
        super().__init__(ledger.path.parent/NAME)

    def custody(self):
        self.ledger.custody()

    def transition(self, previous, phase):
        validate(previous)
        i=PHASES.index(previous["phase"])
        j.require(i+1<len(PHASES) and PHASES[i+1]==phase,
                  "c1-bridge-maintenance-transition-invalid")
        return self._write(dict(previous,phase=phase),previous)

    def clear_ready(self, row):
        # Caller has already revalidated the original, exact live evidence,
        # prepared descriptor and closed latch. Never remove the latch here.
        j.require(validate(row)["phase"]=="ready" and self.read()==row,
                  "c1-bridge-maintenance-not-ready")
        self.path.unlink()
        fd=os.open(self.path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        j.require(self.read() is None,"c1-bridge-maintenance-clear-failed")


def prepare(*, prepared, ledger, fence, review_sha256, prior_outer,
            migration_policy, verify, running, stop, enroll, verify_enrolled,
            start, verify_live):
    """Prepare the protected original; never move pointer or reopen access.

    All callbacks must be fixed and reviewed by the future host entrypoint.
    verify() rechecks exact descriptor, policy, outer receipt and writer/host
    admission, including current phase-appropriate inventory. running()
    returns a verified bool for only the original canonical WP. enroll()
    performs exact stopped-volume enrollment. verify_enrolled() is a static
    check, safe with WP stopped. verify_live() requires the actual running
    original and returns only after effective containment is established.
    Caller holds the shared lock across this entire function.
    """
    j.require(all(callable(x) for x in
                  (verify,running,stop,enroll,verify_enrolled,start,verify_live)),
              "c1-bridge-maintenance-verifiers-required")
    row=validate(dict(schema=SCHEMA,phase="prepared",prepared=prepared,
                      review_sha256=review_sha256,prior_outer_sha256=digest(prior_outer),
                      migration_policy=migration_policy))
    tx=prepared["transaction"]
    store=PreparedStore(ledger)
    journal=MaintenanceJournal(ledger)
    current=journal.read()
    verify()
    if current is None:
        j.require(not os.path.lexists(fence.path) and running() is True,
                  "c1-bridge-maintenance-fresh-runtime-required")
        store.save(prepared)
        current=journal.begin(row)
    else:
        j.require(dict(current,phase="prepared")==row and store.read(tx)==prepared,
                  "c1-bridge-maintenance-review-drift")
    # A prepared record may survive a crash before or during fence.close().
    # Only this exact transaction may close/reclose the latch.
    if current["phase"]=="prepared":
        verify()
        fence.close(tx)
        fence.verify_closed(tx)
        current=journal.transition(current,"fenced")

    def guarded():
        fence.verify_closed(tx)
        j.require(journal.read()==current and store.read(tx)==prepared,
                  "c1-bridge-maintenance-journal-drift")
        verify()

    if current["phase"]=="fenced":
        guarded()
        if running() is True:
            stop()
        j.require(running() is False,"c1-bridge-maintenance-not-stopped")
        guarded()
        current=journal.transition(current,"stopped")
    if current["phase"]=="stopped":
        guarded()
        j.require(running() is False,"c1-bridge-maintenance-unexpected-running")
        enroll()
        guarded()
        j.require(running() is False,"c1-bridge-maintenance-unexpected-running")
        verify_enrolled()
        current=journal.transition(current,"enrolled")
    if current["phase"]=="enrolled":
        guarded()
        verify_enrolled()
        # A crash after start but before recording ready is resumable only
        # after revalidating the complete layout, then effective live state.
        state=running()
        j.require(type(state) is bool,"c1-bridge-maintenance-runtime-unknown")
        if state is False:
            start()
        j.require(running() is True,"c1-bridge-maintenance-not-running")
        guarded()
        verify_live()
        guarded()
        current=journal.transition(current,"ready")
    guarded()
    j.require(running() is True,"c1-bridge-maintenance-not-running")
    verify_enrolled()
    verify_live()
    guarded()
    return current


def handoff(*, row, ledger, fence, verify_ready):
    """Clear only the maintenance journal, retaining the exact access latch.

    The release caller must hold the same lock into the preclosed release
    coordinator. A crash after clear and before outer receipt remains a
    blocked unbound latch requiring explicit reconciliation.
    """
    j.require(callable(verify_ready),"c1-bridge-maintenance-verifier-required")
    validate(row)
    journal=MaintenanceJournal(ledger)
    prepared=row["prepared"]
    tx=prepared["transaction"]
    j.require(row["phase"]=="ready" and journal.read()==row
              and PreparedStore(ledger).read(tx)==prepared,
              "c1-bridge-maintenance-not-ready")
    fence.verify_closed(tx)
    verify_ready()
    fence.verify_closed(tx)
    journal.clear_ready(row)
    fence.verify_closed(tx)
    return prepared
