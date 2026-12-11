"""C1 staged Docker swap executor, not a deploy entrypoint.

Caller must hold the existing operations lock throughout, verify release and
backup, and supply a reviewed backend that validates full live inventory and
container profiles before mutation. This module deliberately has no CLI or
production wiring. The old release adapter remains blocked for active C1.
"""
from pathlib import Path

import bakata_c1_swap_journal as journal


class Swap:
    """Coordinate exact-ID operations; the backend owns Docker and custody."""

    def __init__(self, ledger, backend, checkpoint=None):
        self.ledger, self.backend = ledger, backend
        self.checkpoint = checkpoint or (lambda phase: None)

    def _require(self, ok, reason):
        if not ok:
            raise ValueError(reason)

    def _inventory(self, record):
        data = self.backend.inventory(record)
        plan = journal.recovery_plan(record, **data)
        self._require(plan["state"] != "reconciliation-required", plan.get("reason"))
        return data, plan

    def stage(self, record):
        """Prepare and verify a replacement, without retiring the old container."""
        journal.validate(record)
        self._require(record["phase"] == "prepared", "swap-not-prepared")
        data, _ = self._inventory(record)
        original = record["old_policy"]
        old_id = original["wordpress_id"]
        self._require(journal.outer_decision(record, data["outer"], data["pointer_release"]) == "rollback"
                      and data["outer"]["state"] == "verifying"
                      and data["pointer_release"] == record["new_release"]
                      and data["policy"] == original
                      and data["slots"] == {"canonical": old_id, "previous": None, "next": None},
                      "swap-initial-state-unverified")
        self.backend.verify_original(record)
        record = self.ledger.begin(record)
        self.checkpoint("prepared")
        self.backend.detach_and_park(old_id, record)
        self.checkpoint("after-detach")
        # create_candidate MUST create stopped, with the pinned base network
        # configured (not running), no commercial attachment, and a transaction
        # label. Record its identity before connecting C1 or starting it.
        # No name-only destructive operations.
        candidate = self.backend.create_candidate(record)
        self.checkpoint("after-create-before-record")
        record = self.ledger.transition(record, "candidate-recorded", candidate)
        self.checkpoint("candidate-recorded")
        self._inventory(record)
        self.backend.attach_and_promote(candidate, record)
        self.backend.replace_policy(original, dict(original, wordpress_id=candidate), record)
        self.checkpoint("after-policy-before-record")
        record = self.ledger.transition(record, "policy-updated")
        self.checkpoint("policy-updated")
        self.backend.start(candidate, record)
        self.backend.verify_candidate(record)
        record = self.ledger.transition(record, "verified")
        self.checkpoint("verified")
        self._require(self.backend.inventory(record)["slots"] ==
                      {"canonical": candidate, "previous": old_id, "next": None},
                      "swap-verified-slots-drift")
        return record

    def recover(self):
        """Execute only a recognized recovery decision, under the outer lock.

        Rollback needs the outer pointer already restored. Commit requires
        the exact durable outer success receipt. A missing original, unknown
        candidate or mismatched inventory leaves the journal latched.
        Terminal archive/clear belongs to the future outer transaction.
        """
        record = self.ledger.read()
        self._require(record is not None, "swap-journal-missing")
        data, plan = self._inventory(record)
        original = record["old_policy"]
        old_id, candidate = original["wordpress_id"], record["candidate_id"]
        if plan["state"] == "rollback-required":
            self._require(data["pointer_release"] == record["old_release"],
                          "outer-pointer-rollback-required")
            if candidate is not None and candidate in data["slots"].values():
                self.backend.remove_candidate(candidate, record)
            self.backend.restore_original(old_id, record)
            self.backend.replace_policy(data["policy"], original, record)
            self.backend.start(old_id, record)
            self.backend.verify_original(record)
            actual = self.backend.inventory(record)
            self._require(actual["slots"] == {"canonical": old_id, "previous": None, "next": None}
                          and actual["policy"] == original, "swap-rollback-unverified")
            return {"state": "rolled-back", "transaction": record["transaction"],
                    "wordpress_id": old_id, "journal_retained": True}

        self._require(plan["state"] in ("finalize-commit", "verify-committed"), "swap-recovery-unrecognized")
        self.backend.verify_candidate(record)
        # Re-read durable outer and live inventory after verification.
        data, plan = self._inventory(record)
        self._require(plan["state"] in ("finalize-commit", "verify-committed"), "swap-commit-drift")
        if record["phase"] == "verified":
            record = self.ledger.transition(record, "committed", outer=data["outer"],
                                            pointer_release=data["pointer_release"])
            self.checkpoint("committed")
        data, plan = self._inventory(record)
        self._require(plan["state"] == "verify-committed", "swap-commit-unverified")
        if data["slots"]["previous"] == old_id:
            self.backend.retire_previous(old_id, record)
        self.backend.verify_candidate(record)
        actual, plan = self._inventory(record)
        self._require(actual["slots"] == {"canonical": candidate, "previous": None, "next": None}
                      and plan["state"] == "verify-committed", "swap-retirement-unverified")
        return {"state": "committed", "transaction": record["transaction"],
                "wordpress_id": candidate, "journal_retained": True}


class DockerIdentity:
    """Bounded exact-ID Docker operations for a reviewed backend.

    Inspect full profile via validate before each operation. This helper never
    decides whether a container belongs to a transaction by name alone.
    """
    def __init__(self, run, inspect, validate):
        self.run, self.inspect, self.validate = run, inspect, validate

    def checked(self, identity, record, role):
        journal.require(journal.is_id(identity), "invalid-docker-identity")
        expected = record["old_policy"]["wordpress_id"] if role == "original" else record["candidate_id"]
        journal.require(identity == expected and role in ("original", "candidate"), "foreign-docker-identity")
        info = self.inspect(identity)
        journal.require(info is not None and info.get("Id") == identity, "docker-identity-drift")
        self.validate(info, record, role)
        return info

    def stop(self, identity, record, role):
        info = self.checked(identity, record, role)
        if info["State"]["Running"]:
            self.run("stop", "--time", "20", identity)

    def disconnect(self, identity, record, role, network, network_id):
        journal.require((network, network_id) in (
            (journal.up.NETWORK, record["base_network_id"]),
            (journal.up.C1_APP, record["old_policy"]["app_network_id"])),
            "foreign-docker-network")
        info = self.checked(identity, record, role)
        binding = (info["NetworkSettings"]["Networks"] or {}).get(network)
        if binding is not None:
            journal.require(binding["NetworkID"] == network_id, "docker-network-identity-drift")
            self.run("network", "disconnect", network_id, identity)

    def connect(self, identity, record, role, network, network_id, address):
        journal.require((network, network_id, address) in (
            (journal.up.NETWORK, record["base_network_id"], record["base_ip"]),
            (journal.up.C1_APP, record["old_policy"]["app_network_id"], "172.30.246.3")),
            "foreign-docker-endpoint")
        info = self.checked(identity, record, role)
        binding = (info["NetworkSettings"]["Networks"] or {}).get(network)
        if binding is None:
            journal.require(not info["State"]["Running"], "docker-connect-requires-stopped")
            self.run("network", "connect", "--ip", address, network_id, identity)
        else:
            # The backend validates the exact network independently. Docker may
            # defer NetworkID allocation for a stopped, configured endpoint.
            running = info["State"]["Running"]
            journal.require((binding["NetworkID"] == network_id or
                             (not running and binding["NetworkID"] == ""))
                            and (binding.get("IPAMConfig") or {}).get("IPv4Address") == address
                            and (not running or binding.get("IPAddress") == address),
                            "docker-endpoint-drift")

    def rename(self, identity, record, role, name):
        allowed = {journal.up.WP, journal.up.WP + "-c1-previous", journal.up.WP + "-c1-next"}
        journal.require(name in allowed, "foreign-docker-name")
        info = self.checked(identity, record, role)
        if info["Name"] != "/" + name:
            journal.require(not info["State"]["Running"], "docker-rename-requires-stopped")
            self.run("rename", identity, name)

    def remove_stopped(self, identity, record, role):
        info = self.checked(identity, record, role)
        journal.require(not info["State"]["Running"], "docker-remove-requires-stopped")
        self.run("rm", identity)

    def start(self, identity, record, role):
        info = self.checked(identity, record, role)
        if not info["State"]["Running"]:
            self.run("start", identity)
