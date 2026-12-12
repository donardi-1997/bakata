"""Durable prepared descriptors and read-only boot eligibility.

All descriptor writers must hold the existing outer operations lock. This
module does not start, stop or recover Docker. A pending transaction blocks
normal startup until the reviewed recovery executor can reconcile it.
"""
import json
import os
from pathlib import Path
import stat

import bakata_c1_swap_journal as j
from bakata_c1_terminal_archive import TerminalArchive, digest

OUTER = Path("/var/lib/bakata/production/release-journal.json")
MARKER = Path("/var/lib/bakata/production/installation-in-progress")


class PreparedStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def descriptor(self, transaction):
        j.require(j.is_id(transaction), "c1-descriptor-invalid-transaction")
        owner = self.ledger
        path = owner.path.parent / ("prepared-" + transaction + ".json")

        class Descriptor(j.Journal):
            def custody(self):
                owner.custody()

        return Descriptor(path)

    def save(self, prepared):
        j.validate(prepared)
        j.require(prepared["phase"] == "prepared", "c1-descriptor-not-prepared")
        descriptor = self.descriptor(prepared["transaction"])
        existing = descriptor.read()
        if existing is not None:
            j.require(existing == prepared, "c1-descriptor-conflict")
            return existing
        return descriptor.begin(prepared)

    def read(self, transaction):
        row = self.descriptor(transaction).read()
        j.require(row is not None and row["transaction"] == transaction
                  and row["phase"] == "prepared", "c1-descriptor-missing-or-invalid")
        return row


def read_outer(path):
    """Do not follow symlinks, accept duplicate keys or trust writable custody."""
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    for parent in path.parents:
        row = parent.lstat()
        j.require(stat.S_ISDIR(row.st_mode), "c1-outer-parent-unsafe")
        if path == OUTER:
            j.require(row.st_uid == 0 and not row.st_mode & 0o022, "c1-outer-parent-unsafe")
    j.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
              and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
              and 0 < info.st_size <= j.MAX_BYTES, "c1-outer-receipt-unsafe")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        actual = os.fstat(stream.fileno())
        j.require((actual.st_dev, actual.st_ino, actual.st_size) ==
                  (info.st_dev, info.st_ino, info.st_size), "c1-outer-receipt-changed")
        raw = stream.read(j.MAX_BYTES + 1)
    j.require(len(raw) <= j.MAX_BYTES, "c1-outer-receipt-too-large")
    value = json.loads(raw, object_pairs_hook=j.unique)
    j.require(type(value) is dict and value.get("schema") == "bakata-prod-release-receipt-v1",
              "c1-outer-receipt-invalid")
    return value


def require_boot_clear(*, ledger=None, outer_path=OUTER, marker=MARKER,
                       policy_present=None, current=None):
    """Fail closed on pending C1; never mutate state from a boot check.

    Normal startup holds the existing release operations lock across this
    check and actual runtime readiness. Pending transactions need a separate
    reviewed recovery path; this check never reconciles them.
    """
    ledger = ledger or j.Journal()
    from bakata_prod_release_executor import require_package_clear_for
    require_package_clear_for(journal=outer_path, marker=marker)
    outer_path, marker = Path(outer_path), Path(marker)
    active = j.up.commerce_policy_present() if policy_present is None else policy_present
    state_exists = ledger.path.parent.exists() or ledger.path.parent.is_symlink()
    # An inactive installation with no C1 state is the legacy path.
    if not active and not state_exists:
        return "legacy"
    j.require(state_exists, "c1-boot-state-directory-missing")
    ledger.custody()
    require_no_bridge_maintenance(ledger)
    j.require(not marker.exists() and not marker.is_symlink(), "c1-boot-installation-pending")
    j.require(ledger.read() is None, "c1-boot-inner-transaction-pending")
    initial = ledger.path.parent / "initial-activation.json"
    j.require(not initial.exists() and not initial.is_symlink(),
              "c1-boot-initial-activation-pending")
    receipt = read_outer(outer_path)
    if receipt is None:
        return "clear"
    j.require(receipt.get("state") in ("succeeded", "rolled-back"),
              "c1-boot-outer-transaction-pending")
    transaction = receipt.get("c1_transaction")
    if transaction is None:
        return "clear"
    prepared = PreparedStore(ledger).read(transaction)
    evidence = TerminalArchive(ledger, prepared).read()
    j.require(evidence is not None and evidence["outer_sha256"] == digest(receipt),
              "c1-boot-terminal-evidence-missing-or-drifted")
    release = j.up.resolve_release() if current is None else Path(current)
    expected = prepared["new_release"] if receipt["state"] == "succeeded" else prepared["old_release"]
    j.require(release == j.up.RELEASES / expected and
              evidence["state"] == ("committed" if receipt["state"] == "succeeded" else "rolled-back"),
              "c1-boot-terminal-release-drift")
    return "clear"


def select_boot_route(*, ledger=None, outer_path=OUTER, marker=MARKER,
                      policy_present=None, current=None):
    """Read-only dispatch selection under the shared operations lock.

    Never infer authority from a historical archive alone. A selected route
    still requires the corresponding authorized recovery executor. Pending
    legacy transactions and unknown/mixed C1 evidence require reconciliation.
    """
    from bakata_c1_initial_activation import ActivationJournal
    from bakata_prod_release_executor import read_installation_marker, c1_marker_bytes

    ledger = ledger or j.Journal()
    from bakata_prod_release_executor import require_package_clear_for
    require_package_clear_for(journal=outer_path, marker=marker)
    marker = Path(marker)
    active = j.up.commerce_policy_present() if policy_present is None else policy_present
    exists = os.path.lexists(ledger.path.parent)
    if not exists:
        j.require(not active and not os.path.lexists(marker), "c1-boot-unbound-state")
        receipt = read_outer(outer_path)
        j.require(receipt is None or (receipt.get("state") in ("succeeded","rolled-back")
                  and receipt.get("c1_transaction") is None), "c1-boot-outer-pending")
        return {"route":"normal","transaction":None}
    ledger.custody()
    require_no_bridge_maintenance(ledger)
    inner = ledger.read()
    receipt = read_outer(outer_path)
    initial = ActivationJournal(ledger.path.parent/"initial-activation.json").read()
    latch = ledger.path.parent/"access-fence"
    tx = None
    if os.path.lexists(latch):
        raw = read_installation_marker(latch)
        prefix = b"bakata-c1-installation-v1:"
        j.require(raw.startswith(prefix) and raw.endswith(b"\n"),
                  "c1-boot-fence-invalid")
        try:
            tx = raw[len(prefix):-1].decode("ascii")
        except UnicodeError:
            raise ValueError("c1-boot-fence-invalid") from None
        j.require(j.is_id(tx) and raw==c1_marker_bytes(tx), "c1-boot-fence-invalid")
    pending = os.path.lexists(marker)
    outer_tx = receipt.get("c1_transaction") if receipt else None
    outer_pending = receipt is not None and receipt.get("state") not in ("succeeded","rolled-back")
    if initial is not None:
        j.require(inner is None and not pending and not outer_pending
                  and (tx==initial["transaction"] or (tx is None and initial["phase"]=="prepared")),
                  "c1-boot-initial-conflict")
        return {"route":"initial-recovery","transaction":initial["transaction"]}
    if tx is not None:
        initial_archive = ActivationJournal(ledger.path.parent/("terminal-initial-"+tx+".json")).read()
        if initial_archive is not None:
            j.require(initial_archive["transaction"]==tx and inner is None and not pending
                      and not outer_pending and outer_tx!=tx, "c1-boot-initial-archive-conflict")
            return {"route":"initial-recovery","transaction":tx}
        j.require(active and outer_tx==tx and (inner is None or inner["transaction"]==tx),
                  "c1-boot-release-unbound")
        prepared = PreparedStore(ledger).read(tx)
        if pending:
            j.require(read_installation_marker(marker)==c1_marker_bytes(tx),
                      "c1-boot-marker-drift")
        else:
            evidence = TerminalArchive(ledger,prepared).read()
            j.require(inner is None and not outer_pending and evidence is not None
                      and evidence["outer_sha256"]==digest(receipt),
                      "c1-boot-terminal-unverified")
        return {"route":"release-recovery","transaction":tx}
    j.require(inner is None and not pending and not outer_pending, "c1-boot-recovery-unbound")
    require_boot_clear(ledger=ledger,outer_path=outer_path,marker=marker,
                       policy_present=active,current=current)
    return {"route":"normal","transaction":None}


def require_no_bridge_maintenance(ledger):
    # Even a pre-fence record or a damaged/dangling journal is a blocker.
    # Never route it into the ordinary release/boot path. The future
    # maintenance-specific entry must reconcile it under the operations lock.
    j.require(not os.path.lexists(ledger.path.parent / "bridge-maintenance.json"),
              "c1-bridge-maintenance-pending")


def require_normal_boot():
    """Ordinary startup must never consume a recovery selection."""
    selection = select_boot_route()
    j.require(selection["route"]=="normal", "c1-boot-recovery-required")
