import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import bakata_c1_initial_activation as a
from bakata_c1_descriptor import require_boot_clear
from test_bci_c1_swap_journal import record,ident


def initial():
    r=record()
    return dict(schema=a.SCHEMA,transaction=r["transaction"],phase="prepared",
                release=r["old_release"],original_id=r["old_policy"]["wordpress_id"],
                candidate_id=None,base_ip=r["base_ip"],base_network_id=r["base_network_id"],
                database_id=r["database_id"],gateway_id=r["old_policy"]["gateway_id"],
                gateway_image=r["old_policy"]["gateway_image"],
                app_network_id=r["old_policy"]["app_network_id"],
                outbound_network_id=r["old_policy"]["outbound_network_id"],legacy_aliases=["db"],legacy_static=False)


def plan(row,slots,policy=None,**changes):
    data={k:row[k] for k in ("database_id","gateway_id","gateway_image","base_network_id",
                            "app_network_id","outbound_network_id")}
    data.update(slots=slots,policy=policy,pointer_release=row["release"])
    data.update(changes)
    return a.recovery_plan(row,**data)


class InitialActivationTests(unittest.TestCase):
    def setUp(self):
        self.r=initial()
        self.old=self.r["original_id"]
        self.new=ident(9)
        self.slots=dict(canonical=self.old,previous=None,next=None)

    def test_legacy_before_candidate_rolls_back_without_deleting_original(self):
        result=plan(self.r,self.slots)
        self.assertEqual(result["state"],"rollback-required")
        self.assertFalse(any("remove" in x["action"] for x in result["actions"]))

    def test_unknown_unrecorded_candidate_refused(self):
        result=plan(self.r,dict(canonical=None,previous=self.old,next=self.new))
        self.assertEqual(result["state"],"reconciliation-required")
        self.assertEqual(result["actions"],[])

    def test_policy_installed_before_commit_rolls_back(self):
        row=a.advance(self.r,"candidate-recorded",self.new)
        slots=dict(canonical=self.new,previous=self.old,next=None)
        result=plan(row,slots,a.expected_policy(row))
        self.assertEqual(result["state"],"rollback-required")
        self.assertEqual(result["actions"][0]["id"],self.new)
        self.assertEqual([x["action"] for x in result["actions"][:3]],
            ["stop-verified-candidate","remove-exact-initial-policy","remove-stopped-verified-candidate"])
        # Replan after policy removal and after candidate removal.
        self.assertEqual(plan(row,slots)["state"],"rollback-required")
        self.assertEqual(plan(row,dict(canonical=None,previous=self.old,next=None))["state"],
                         "rollback-required")

    def test_durable_commit_preserves_candidate(self):
        row=a.advance(self.r,"candidate-recorded",self.new)
        for phase in a.PHASES[2:]:
            row=a.advance(row,phase)
        result=plan(row,dict(canonical=self.new,previous=self.old,next=None),a.expected_policy(row))
        self.assertEqual(result["state"],"verify-committed")
        self.assertEqual(result["actions"][0]["id"],self.new)
        self.assertEqual(result["actions"][1]["id"],self.old)

    def test_drift_refused(self):
        for change in ({"database_id":"f"*64},{"pointer_release":"foreign"},
                       {"policy":{"foreign":True}},{"gateway_image":"sha256:"+"f"*64}):
            with self.subTest(change=change):
                data=dict(change)
                policy=data.pop("policy",None)
                self.assertEqual(plan(self.r,self.slots,policy,**data)["actions"],[])

    @unittest.skipUnless(os.name == "posix", "POSIX durable journal custody")
    def test_journal_durable_cas_and_boot_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            ledger=a.ActivationJournal(root/"initial-activation.json")
            ledger.begin(self.r)
            row=ledger.transition(self.r,"candidate-recorded",self.new)
            self.assertEqual(ledger.read(),row)
            self.assertEqual(ledger.path.stat().st_mode & 0o777,0o600)
            with self.assertRaisesRegex(ValueError,"cas"):
                ledger.transition(self.r,"candidate-recorded",ident(10))
            self.assertEqual(ledger.read(),row)
            with self.assertRaisesRegex(ValueError,"candidate-invalid"):
                ledger.transition(self.r,"candidate-recorded",self.r["database_id"])
            self.assertEqual(ledger.read(),row)
            with self.assertRaisesRegex(ValueError,"initial-activation-pending"):
                require_boot_clear(ledger=a.j.Journal(root/"transaction.json"),
                    outer_path=root/"outer",marker=root/"marker",policy_present=False)

    def test_skip_phase_refused(self):
        with self.assertRaisesRegex(ValueError,"transition-invalid"):
            a.advance(self.r,"committed")


if __name__=="__main__":
    unittest.main()
