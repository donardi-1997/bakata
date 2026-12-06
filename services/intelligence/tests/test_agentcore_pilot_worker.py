import unittest
from unittest.mock import Mock
from test_observed_market import packet,NOW
from intelligence.agentcore_pilot_worker import run_once

class WorkerTests(unittest.TestCase):
    def setup_run(self):
        p=packet()
        self.p=p; self.claim=Mock(return_value={"attempt_id":"a"*64,"snapshot":p})
        self.finish=Mock()
        self.invoke=Mock(return_value={"results":[]})
    def run_it(self):
        return run_once(self.p["identity"],self.p["request_id"],claim=self.claim,finish=self.finish,invoke=self.invoke,clock=lambda:NOW)
    def test_success(self):
        self.setup_run()
        self.assertEqual(self.run_it()["references"],[])
        self.invoke.assert_called_once()
        self.finish.assert_called_once_with(self.p["request_id"],"a"*64,"completed",0,0)
    def test_claim_failure_no_search(self):
        self.setup_run();self.claim.side_effect=ValueError("already attempted")
        with self.assertRaises(ValueError): self.run_it()
        self.invoke.assert_not_called();self.finish.assert_not_called()
    def test_uncertain_no_retry(self):
        self.setup_run();self.invoke.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError): self.run_it()
        self.invoke.assert_called_once()
        self.finish.assert_called_once_with(self.p["request_id"],"a"*64,"uncertain",None,None)
    def test_completion_failure_no_retry(self):
        self.setup_run();self.finish.side_effect=RuntimeError("db")
        with self.assertRaises(RuntimeError): self.run_it()
        self.invoke.assert_called_once();self.finish.assert_called_once()
