import contextlib
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import research_boot_production_preflight as p


class PairTests(unittest.TestCase):
    def setUp(self):
        self.plan=SimpleNamespace(run="pilot-fixture",until=10,worker_image="w",database_image="d",
                                  proxy_image="p",root=Path("/tmp/fixture/run"),
                                  client_pki=Path("/tmp/fixture/run/pki/client"))
        self.binding=SimpleNamespace(**vars(self.plan),network_review_sha256="a"*64,
                                     database="db",proxy="px",private_network="pr",egress_network="eg")
        for name,value in (("_directory",None),("absent",True),("secure_file",None),("command","")):
            mock=patch.object(p,name,return_value=value)
            setattr(self,name,mock.start());self.addCleanup(mock.stop)

    def test_expired_exact_pair_is_read_only(self):
        p.check_pair(self.plan,"a"*64,self.binding,11)
        self.assertEqual(self.command.call_count,4)
        for call in self.command.call_args_list:
            self.assertIn("ls",call.args)
            self.assertIn("--filter",call.args)
        self.secure_file.assert_called_once_with(self.binding.root/"ledger.sqlite",0,33,0o640)

    def test_reject_drift(self):
        with self.assertRaisesRegex(ValueError,"Durable binding mismatch"):
            p.check_pair(self.plan,"b"*64,self.binding,11)
        self.command.assert_not_called()

    def test_reject_active(self):
        with self.assertRaisesRegex(ValueError,"Run not expired"):
            p.check_pair(self.plan,"a"*64,self.binding,10)
        self.command.assert_not_called()

    def test_reject_private_files(self):
        self.absent.return_value=False
        with self.assertRaisesRegex(ValueError,"Private runtime material remains"):
            p.check_pair(self.plan,"a"*64,self.binding,11)
        self.command.assert_not_called()

    def test_reject_exact_id_even_without_label(self):
        self.command.return_value="unexpected-container"
        with self.assertRaisesRegex(ValueError,"Published container still present"):
            p.check_pair(self.plan,"a"*64,self.binding,11)

    def test_reject_missing_binding(self):
        with self.assertRaisesRegex(ValueError,"Missing published binding"):
            p.check_pair(self.plan,"a"*64,None,11)
        self.command.assert_not_called()


ADMISSION={"composite_runtime":{"manifest":
    "/srv/bakata/releases/"+"a"*40+"-"+"b"*64+"/runtime-manifest.json"}}


class InspectProductionHistoricalTests(unittest.TestCase):
    @contextlib.contextmanager
    def patched_inspect(self,mode,**historical):
        # research_state is called once to choose the mode and, in the
        # first-install branch, again to re-check that nothing changed.
        states=["first-install","first-install"] if mode=="first-install" else [mode]
        with contextlib.ExitStack() as stack:
            enter=stack.enter_context
            enter(patch.object(os,"geteuid",return_value=0))
            enter(patch.object(p,"verify_production_host"))
            admission=enter(patch("intelligence.reader_admission.verify",
                                  return_value=ADMISSION))
            enter(patch.object(p,"_directory"))
            enter(patch.object(p,"absent",return_value=True))
            enter(patch.object(p,"boot_units",return_value={}))
            enter(patch.object(p,"prior_recovery",return_value={"state":"absent-clean-host"}))
            enter(patch.object(p,"command",return_value="inactive"))
            enter(patch.object(p,"daemon",return_value={"MainPID":"1"}))
            commerce=enter(patch.object(p,"commerce",return_value={"mode":"composite"}))
            enter(patch.object(p,"no_pilot"))
            enter(patch.object(p,"existing_lock",side_effect=lambda state:contextlib.nullcontext()))
            guarded=enter(patch.object(p,"guarded",return_value={"run":"guarded"}))
            staged=enter(patch.object(p,"staged",return_value={"run":"staged"}))
            historical_stop=enter(patch.object(p,"historical_stop",**historical))
            enter(patch.object(p,"historical_tables",return_value=["docker0"]))
            enter(patch.object(p,"research_state",side_effect=states))
            yield SimpleNamespace(guarded=guarded,staged=staged,historical_stop=historical_stop,
                                  admission=admission,commerce=commerce)

    def test_reconcile_rejects_absent_historical_pair(self):
        # D2b consumer regression: a reconcile preflight must report the
        # verify-only historical rejection instead of passing with no
        # historical tables verified.
        unavailable=ValueError("Historical stop intents absent")
        with self.patched_inspect("reconcile",side_effect=unavailable) as mocks:
            with self.assertRaisesRegex(ValueError,"Historical stop intents absent"):
                p.inspect_production()
            mocks.historical_stop.assert_called_once_with()

    def test_first_install_clean_host_still_passes(self):
        with self.patched_inspect("first-install",return_value=[]) as mocks:
            result=p.inspect_production()
            self.assertEqual(result["mode"],"first-install")
            self.assertEqual(result["historical_tables"],["docker0"])
            mocks.historical_stop.assert_not_called()
            mocks.guarded.assert_not_called()
            mocks.staged.assert_not_called()

    def test_verified_admission_release_binds_both_commerce_readings(self):
        # D1 efectiva wiring: the admission verified at the start is not
        # discarded; both commerce readings receive its release directory.
        with self.patched_inspect("first-install",return_value=[]) as mocks:
            p.inspect_production()
            mocks.admission.assert_called_once_with()
            admitted=Path("/srv/bakata/releases/"+"a"*40+"-"+"b"*64)
            self.assertEqual(mocks.commerce.call_count,2)
            for call in mocks.commerce.call_args_list:
                self.assertEqual(call.kwargs["admitted_release"],admitted)

    def test_commerce_drift_between_readings_is_rejected(self):
        # B4 double reading: a changed StartedAt/network/release between
        # the two fresh commerce() readings aborts the preflight.
        with self.patched_inspect("first-install",return_value=[]) as mocks:
            mocks.commerce.side_effect=[
                {"mode":"composite","wp":{"started_at":"t1"}},
                {"mode":"composite","wp":{"started_at":"t2"}}]
            with self.assertRaisesRegex(ValueError,"Commercial runtime changed"):
                p.inspect_production()


if __name__=="__main__":unittest.main()
