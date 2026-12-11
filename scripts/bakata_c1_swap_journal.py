"""Durable C1 swap journal and pure recovery decision contract.

No Docker, release pointer or topology policy writes. The future executor must
hold the existing operations lock across the complete transaction, including
all journal calls and inventory checks. Keep the active-C1 release gate until
the executor and abrupt-interruption proof are independently reviewed.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import bakata_prod_upstream as up

SCHEMA = "bakata-c1-swap-v1"
JOURNAL = Path("/var/lib/bakata-c1-swap/transaction.json")
PHASES = ("prepared", "candidate-recorded", "policy-updated", "verified", "committed")
SLOTS = ("canonical", "previous", "next")
MAX_BYTES = 8192


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def is_id(value):
    return isinstance(value, str) and up.C1_ID.fullmatch(value) is not None


def validate(record):
    require(type(record) is dict and set(record) == {
        "schema", "transaction", "phase", "old_release", "new_release",
        "old_policy", "candidate_id", "base_ip", "base_network_id", "database_id"
    }, "invalid-c1-swap-record")
    require(record["schema"] == SCHEMA and record["phase"] in PHASES,
            "invalid-c1-swap-phase")
    for key in ("transaction", "base_network_id", "database_id"):
        require(is_id(record[key]), "invalid-c1-swap-identity")
    for key in ("old_release", "new_release"):
        require(isinstance(record[key], str) and up.RELEASE_NAME.fullmatch(record[key]),
                "invalid-c1-swap-release")
    require(record["old_release"] != record["new_release"], "same-c1-swap-release")
    policy = record["old_policy"]
    require(type(policy) is dict and set(policy) == {
        "schema", "wordpress_id", "gateway_id", "gateway_image",
        "app_network_id", "outbound_network_id"
    } and policy["schema"] == "bakata-c1-wordpress-topology-v1",
            "invalid-c1-swap-policy")
    ids = [policy[key] for key in ("wordpress_id", "gateway_id", "app_network_id",
                                   "outbound_network_id")]
    ids += [record["base_network_id"], record["database_id"]]
    require(all(is_id(value) for value in ids) and len(set(ids)) == len(ids),
            "invalid-c1-swap-pins")
    require(isinstance(policy["gateway_image"], str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", policy["gateway_image"]),
            "invalid-c1-swap-image")
    require(isinstance(record["base_ip"], str), "invalid-c1-swap-address")
    address = ipaddress.IPv4Address(record["base_ip"])
    require(address in up.SUBNET and address not in
            (up.SUBNET.network_address, up.SUBNET.broadcast_address, up.SUBNET.network_address + 1),
            "invalid-c1-swap-address")
    candidate = record["candidate_id"]
    if record["phase"] == "prepared":
        require(candidate is None, "unexpected-c1-swap-candidate")
    else:
        require(is_id(candidate) and candidate not in ids, "invalid-c1-swap-candidate")
    return record


def outer_decision(record, outer, pointer_release):
    """Interpret only the exact bound, durable outer receipt, under the shared lock."""
    if (type(outer) is not dict
            or outer.get("schema") != "bakata-prod-release-receipt-v1"
            or outer.get("c1_transaction") != record["transaction"]
            or outer.get("runtime_required") is not True
            or outer.get("migration_policy") not in ("no-data-change", "backward-compatible")
            or outer.get("previous") != str(up.RELEASES / record["old_release"])
            or outer.get("target") != str(up.RELEASES / record["new_release"])):
        return "blocked"
    state = outer.get("state")
    if state == "succeeded" and pointer_release == record["new_release"]:
        return "commit"
    if state in ("switching", "verifying") and pointer_release in (
            record["old_release"], record["new_release"]):
        return "rollback"
    if state == "rolled-back" and pointer_release == record["old_release"]:
        return "rollback"
    return "blocked"


def advance(record, phase, candidate_id=None, *, outer=None, pointer_release=None):
    """Only adjacent phases; immutable original identity and network pins."""
    validate(record)
    index = PHASES.index(record["phase"])
    require(index + 1 < len(PHASES) and phase == PHASES[index + 1],
            "invalid-c1-swap-transition")
    if phase == "committed":
        require(outer_decision(record, outer, pointer_release) == "commit",
                "outer-release-commit-unverified")
    if phase == "candidate-recorded":
        candidate = candidate_id
    else:
        require(candidate_id is None, "candidate-replacement-refused")
        candidate = record["candidate_id"]
    return validate(dict(record, phase=phase, candidate_id=candidate))


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate-c1-swap-key")
        result[key] = value
    return result


class Journal:
    """Root-only durable state. Caller must already hold operations_lock."""
    def __init__(self, path=JOURNAL):
        self.path = Path(path)

    def custody(self):
        require(os.name == "posix", "c1-swap-linux-required")
        owner = os.geteuid()
        for directory in (self.path.parent, *self.path.parent.parents):
            entry = directory.lstat()
            # A test may use a private temp directory beneath sticky /tmp.
            # Production journal must instead use trusted root ancestors.
            require(stat.S_ISDIR(entry.st_mode), "unsafe-c1-swap-parent")
            if directory == self.path.parent:
                require(entry.st_uid == owner and stat.S_IMODE(entry.st_mode) == 0o700,
                        "unsafe-c1-swap-custody")
            elif self.path == JOURNAL:
                require(entry.st_uid == 0 and not entry.st_mode & 0o022,
                        "unsafe-c1-swap-parent")
        if self.path == JOURNAL:
            require(owner == 0, "c1-swap-root-required")

    validate_record = staticmethod(validate)

    def read(self):
        self.custody()
        try:
            entry = self.path.lstat()
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(entry.st_mode) and entry.st_uid == os.geteuid()
                and entry.st_nlink == 1 and stat.S_IMODE(entry.st_mode) == 0o600
                and 0 < entry.st_size <= MAX_BYTES, "unsafe-c1-swap-journal")
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            actual = os.fstat(stream.fileno())
            require((actual.st_dev, actual.st_ino, actual.st_size) ==
                    (entry.st_dev, entry.st_ino, entry.st_size), "c1-swap-journal-changed")
            raw = stream.read(MAX_BYTES + 1)
        require(len(raw) <= MAX_BYTES, "c1-swap-journal-too-large")
        return self.validate_record(json.loads(raw, object_pairs_hook=unique))

    def _write(self, record, previous):
        self.validate_record(record)
        self.custody()
        require(self.read() == previous, "c1-swap-journal-cas-failed")
        raw = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        require(len(raw) <= MAX_BYTES, "c1-swap-journal-too-large")
        fd, name = tempfile.mkstemp(prefix=".c1-swap-", dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            # All writers share the release lock. Initial create refuses overwrite by CAS.
            # Under the shared exclusive lock, a second CAS check plus atomic
            # rename avoids the crash window with two hardlinks to the journal.
            require(self.read() == previous, "c1-swap-journal-cas-failed")
            os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)
        require(self.read() == record, "c1-swap-journal-write-unverified")
        return record

    def begin(self, record):
        require(record.get("phase") == "prepared", "c1-swap-must-start-prepared")
        return self._write(record, None)

    def transition(self, previous, phase, candidate_id=None, *, outer=None, pointer_release=None):
        return self._write(advance(previous, phase, candidate_id, outer=outer,
                                   pointer_release=pointer_release), previous)


def recovery_plan(record, *, slots, policy, pointer_release, database_id,
                  gateway_id, base_network_id, app_network_id, outbound_network_id,
                  outer=None):
    """Pure intent only. Never execute actions from these strings directly.

    Inventory must be independently checked against immutable image, mounts,
    endpoint addresses, policy custody and actual container labels by the
    future executor, before any destructive operation. Unknown or ambiguous
    inventory always requires reconciliation. The outer release journal owns
    pointer rollback; this contract does not change it.
    """
    validate(record)
    original = record["old_policy"]
    old_id, new_id = original["wordpress_id"], record["candidate_id"]
    expected = dict(original, wordpress_id=new_id) if new_id else None
    def blocked(reason):
        return {"state": "reconciliation-required", "reason": reason, "actions": []}
    if (database_id, gateway_id, base_network_id, app_network_id, outbound_network_id) != (
            record["database_id"], original["gateway_id"], record["base_network_id"],
            original["app_network_id"], original["outbound_network_id"]):
        return blocked("infrastructure-identity-drift")
    if type(slots) is not dict or set(slots) != set(SLOTS):
        return blocked("invalid-slot-inventory")
    observed = [value for value in slots.values() if value is not None]
    known = {old_id} | ({new_id} if new_id else set())
    if any(not is_id(value) or value not in known for value in observed):
        return blocked("unknown-container")
    if len(set(observed)) != len(observed):
        return blocked("duplicate-container")
    if policy != original and (expected is None or policy != expected):
        return blocked("unrecognized-topology-policy")
    if pointer_release not in (record["old_release"], record["new_release"]):
        return blocked("unrecognized-release-pointer")
    decision = outer_decision(record, outer, pointer_release)
    if decision == "blocked":
        return blocked("outer-release-evidence-unverified")
    if record["phase"] == "committed" and decision != "commit":
        return blocked("outer-inner-commit-conflict")
    if decision == "commit":
        if (record["phase"] not in ("verified", "committed") or new_id is None or slots["canonical"] != new_id or slots["next"] is not None
                or slots["previous"] not in (None, old_id) or policy != expected
                or pointer_release != record["new_release"]):
            return blocked("committed-state-drift")
        if record["phase"] == "verified" and slots["previous"] != old_id:
            return blocked("previous-retired-before-commit")
        return {"state": "verify-committed" if record["phase"] == "committed" else "finalize-commit",
                "actions": [
            {"action": "verify-canonical-and-upstream", "id": new_id},
            *([{"action": "persist-inner-commit"}] if record["phase"] == "verified" else []),
            *([{"action": "retire-verified-previous", "id": old_id}]
              if slots["previous"] == old_id else []),
            {"action": "record-terminal-evidence"}]}
    if old_id not in observed or slots["next"] == old_id:
        return blocked("original-container-missing-or-misplaced")
    # A candidate created but not journaled is unknown above: never delete it.
    if new_id is not None and slots["previous"] == new_id:
        return blocked("candidate-in-previous-slot")
    if record["phase"] in ("prepared", "candidate-recorded") and policy != original:
        # Atomic policy update may have landed just before journal advance.
        if record["phase"] == "prepared" or expected is None or policy != expected:
            return blocked("premature-policy-update")
    actions = [{"action": "coordinate-outer-pointer-rollback",
                "release": record["old_release"]}]
    if new_id in observed:
        actions.append({"action": "remove-verified-candidate", "id": new_id})
    actions.extend([
        {"action": "restore-original-name-and-pinned-endpoints", "id": old_id,
         "base_ip": record["base_ip"], "commerce_ip": "172.30.246.3"},
        {"action": "restore-original-policy", "wordpress_id": old_id},
        {"action": "verify-original-runtime-and-upstream", "id": old_id},
        {"action": "record-terminal-evidence"}])
    return {"state": "rollback-required", "actions": actions}
