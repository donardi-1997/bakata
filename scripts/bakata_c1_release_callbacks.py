"""Transaction-bound callbacks for the existing release executor.

The caller supplies a durable prepared descriptor, independently validated
backend, and exclusive operations lock through the outer executor. No live
CLI or production deployment is authorized by this module.
"""
from pathlib import Path

import bakata_c1_swap_journal as journal
from bakata_c1_swap_executor import Swap


class ReleaseCallbacks:
    def __init__(self, prepared, ledger, backend, checkpoint=None):
        journal.validate(prepared)
        journal.require(prepared["phase"] == "prepared", "c1-callback-descriptor-not-prepared")
        self.prepared = prepared
        self.ledger, self.backend = ledger, backend
        self.checkpoint = checkpoint or (lambda phase: None)
        self.swap = Swap(ledger, backend, self.checkpoint)

    def _record(self):
        row = self.ledger.read()
        if row is not None:
            for key, value in self.prepared.items():
                if key not in ("phase", "candidate_id"):
                    journal.require(row[key] == value, "c1-callback-transaction-drift")
        return row

    def _untouched(self, data):
        r = self.prepared
        journal.require(data["slots"] == {"canonical": r["old_policy"]["wordpress_id"],
                                         "previous": None, "next": None}
                        and data["policy"] == r["old_policy"],
                        "c1-callback-untouched-runtime-unverified")
        journal.require((data["database_id"], data["gateway_id"], data["base_network_id"],
                         data["app_network_id"], data["outbound_network_id"]) ==
                        (r["database_id"], r["old_policy"]["gateway_id"], r["base_network_id"],
                         r["old_policy"]["app_network_id"], r["old_policy"]["outbound_network_id"]),
                        "c1-callback-infrastructure-drift")
        self.backend.verify_original(r)

    def preflight(self):
        """Read-only check under the outer lock, before marker/pointer changes."""
        row = self._record()
        if row is None:
            data = self.backend.inventory(self.prepared)
            self._untouched(data)
            if data["pointer_release"] != self.prepared["old_release"]:
                journal.require(journal.outer_decision(self.prepared, data["outer"],
                                                       data["pointer_release"]) == "rollback",
                                "c1-callback-pointer-drift")
        else:
            self.swap._inventory(row)

    def apply(self, release):
        r = self.prepared
        row = self._record()
        release = Path(release)
        journal.require(release in (journal.up.RELEASES/r["old_release"],
                                    journal.up.RELEASES/r["new_release"]),
                        "c1-callback-release-drift")
        data = self.backend.inventory(row or r)
        journal.require(data["pointer_release"] == release.name
                        and journal.outer_decision(row or r, data["outer"],
                                                   data["pointer_release"]) == "rollback",
                        "c1-callback-outer-state-unverified")
        if release.name == r["new_release"]:
            journal.require(row is None, "c1-callback-active-swap")
            self.checkpoint("before-inner-journal")
            return self.swap.stage(r)
        if row is None:
            self._untouched(data)
            return {"state": "rolled-back", "transaction": r["transaction"],
                    "wordpress_id": r["old_policy"]["wordpress_id"], "journal_retained": False}
        result = self.swap.recover()
        journal.require(result["state"] == "rolled-back", "c1-callback-rollback-unverified")
        return result

    def finalize(self, receipt):
        """Called only after the exact outer terminal receipt is durable."""
        r = self.prepared
        row = self._record()
        data = self.backend.inventory(row or r)
        journal.require(data["outer"] == receipt and receipt.get("c1_transaction") == r["transaction"]
                        and receipt.get("state") in ("succeeded", "rolled-back"),
                        "c1-callback-terminal-evidence-drift")
        decision = journal.outer_decision(row or r, receipt, data["pointer_release"])
        expected = "commit" if receipt["state"] == "succeeded" else "rollback"
        journal.require(decision == expected, "c1-callback-terminal-pointer-drift")
        self.checkpoint("outer-terminal")
        if row is None:
            journal.require(expected == "rollback", "c1-callback-missing-committed-journal")
            self._untouched(data)
            return {"state": "rolled-back", "transaction": r["transaction"],
                    "wordpress_id": r["old_policy"]["wordpress_id"], "journal_retained": False}
        result = self.swap.recover()
        journal.require(result["state"] == ("committed" if expected == "commit" else "rolled-back"),
                        "c1-callback-finalization-unverified")
        return result
