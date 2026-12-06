from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import os
import unittest

from intelligence.research_live_staging import StagedPlan, _intent
from intelligence.research_live_staged_recovery import load_intent, recover_staged


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        run="pilot-ci-stage-0123456789abcdef"
        root=Path("/private/runs")/run
        self.plan=StagedPlan(run,100,"sha256:"+"a"*64,"sha256:"+"b"*64,
            "sha256:"+"c"*64,root,root/"pki-test"/"client")
        self.docker=Mock()
        self.docker.plan=self.plan

    def test_partial_inventory_and_order(self):
        p=self.plan
        db="d"*64
        net="e"*64
        self.docker.inspect.side_effect=lambda kind,ident:(
            {"Config":{"Labels":p.labels("database")},"Name":"/"+p.run+"-database"}
            if kind=="container" else {"Labels":p.labels("private")})
        self.docker.verify.side_effect=lambda kind,ident,role:self.docker.inspect(kind,ident)
        with patch("intelligence.research_live_staged_recovery._inventory",
                side_effect=[{db},{net},set(),set(),set(),set(),set()]), patch(
                "intelligence.research_live_staged_recovery.cleanup_private_files") as cleanup:
            self.docker.call.return_value=db
            result=recover_staged(p,"f"*64,None,self.docker)
        self.docker.call.assert_called_once_with(["container","rm",db])
        self.docker.remove_network.assert_called_once_with(net,"private")
        cleanup.assert_called_once_with(p)
        self.assertFalse(result["late_create_excluded"])

    def test_unexpected_role_blocks_all_mutation(self):
        self.docker.inspect.return_value={"Config":{"Labels":self.plan.labels("worker")}}
        with patch("intelligence.research_live_staged_recovery._inventory",return_value={"d"*64}), patch(
                "intelligence.research_live_staged_recovery.cleanup_private_files") as cleanup:
            with self.assertRaises(ValueError):
                recover_staged(self.plan,"f"*64,None,self.docker)
        self.docker.call.assert_not_called()
        self.docker.remove_network.assert_not_called()
        cleanup.assert_not_called()

    def test_identity_mismatch_blocks_all_mutation(self):
        self.docker.inspect.return_value={"Config":{"Labels":self.plan.labels("database")},
            "Name":"/foreign"}
        with patch("intelligence.research_live_staged_recovery._inventory",return_value={"d"*64}):
            with self.assertRaises(ValueError):
                recover_staged(self.plan,"f"*64,None,self.docker)
        self.docker.call.assert_not_called()

    def test_late_create_is_not_success(self):
        with patch("intelligence.research_live_staged_recovery._inventory",
                side_effect=[set(),set(),set(),set(),set(),{"d"*64}]), patch(
                "intelligence.research_live_staged_recovery.cleanup_private_files"):
            with self.assertRaisesRegex(RuntimeError,"Late staged"):
                recover_staged(self.plan,"f"*64,None,self.docker)

    @unittest.skipUnless(os.geteuid()==0,"root ownership integration")
    def test_intent_roundtrip_and_no_replacement(self):
        with TemporaryDirectory() as d:
            state=Path(d).resolve()
            root=state/"runs"/self.plan.run
            root.mkdir(parents=True,mode=0o700)
            root.parent.chmod(0o700)
            from dataclasses import replace
            plan=replace(self.plan,root=root,client_pki=root/"pki-test"/"client")
            ref=_intent(state,plan)
            self.assertEqual(load_intent(state),(plan,ref))
            with self.assertRaises(FileExistsError):_intent(state,plan)
            (state/"staged-intent.json").write_text('{"schema":"bad","schema":"duplicate"}')
            with self.assertRaises(ValueError):load_intent(state)

    def test_repeat_empty_inventory(self):
        with patch("intelligence.research_live_staged_recovery._inventory",return_value=set()), patch(
                "intelligence.research_live_staged_recovery.cleanup_private_files") as cleanup:
            for _ in range(2):
                self.assertEqual(recover_staged(self.plan,"f"*64,None,self.docker)["state"],"staged-reconciled")
        self.assertEqual(cleanup.call_count,2)
        self.docker.call.assert_not_called()


if __name__=="__main__":unittest.main()
