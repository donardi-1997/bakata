import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from intelligence.dropify_capture import policy
from intelligence.research_credentials import SecretBinding, SCHEMA
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_credential_delivery import binding_ref, delivery, FRAME_SCHEMA


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=1795748400
        self.binding=SecretBinding("arn:aws:secretsmanager:us-east-1:123456789012:secret:bakata/research/dropify/pilot-Ab1234","a"*32,"123456789012","7")
        self.plan=policy("pilot-ci","7",1,3,self.now+120,"ci",binding_ref(self.binding))
        self.ledger=PilotLedger.initialize(Path(tmp.name)/"ledger.sqlite",self.plan,now=self.now)
        self.addCleanup(self.ledger.close)
        self.client=Mock()
        self.client.get_secret_value.return_value={"ARN":self.binding.arn,"VersionId":self.binding.version,"VersionStages":["AWSCURRENT"],"SecretString":json.dumps({"schema":SCHEMA,"store_id":"7","token":"fixture-token-canary"})}
        self.invoke=Mock(return_value=b"synthetic projected response")
        self.launch=delivery(self.ledger,self.binding,self.client,self.invoke,clock=lambda:self.now)

    def test_reserved_private_delivery(self):
        scope=self.ledger.start_page(now=self.now)
        self.assertEqual(self.launch(scope,timeout=30),b"synthetic projected response")
        self.client.get_secret_value.assert_called_once_with(SecretId=self.binding.arn,VersionId=self.binding.version,VersionStage="AWSCURRENT")
        self.invoke.assert_called_once()
        args,kwargs=self.invoke.call_args
        self.assertEqual(args,(scope,))
        self.assertEqual(json.loads(kwargs["stdin"]),{"schema":FRAME_SCHEMA,"store_id":"7","binding_ref":binding_ref(self.binding),"token":"fixture-token-canary"})
        self.assertNotIn("fixture-token-canary",repr(scope))

    def test_no_reservation_no_read(self):
        with self.assertRaises(ValueError):
            self.launch({"attempt":"a"*32},timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()

    def test_wrong_version_before_read(self):
        other=SecretBinding(self.binding.arn,"b"*32,self.binding.account,"7")
        scope=self.ledger.start_page(now=self.now)
        with self.assertRaises(ValueError):
            delivery(self.ledger,other,self.client,self.invoke,clock=lambda:self.now)(scope,timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()

    def test_expired_or_rotated_secret(self):
        scope=self.ledger.start_page(now=self.now)
        response=self.client.get_secret_value.return_value
        self.client.get_secret_value.return_value=dict(response,VersionStages=["AWSPREVIOUS"])
        with self.assertRaises(ValueError): self.launch(scope,timeout=30)
        self.invoke.assert_not_called()
        self.assertEqual(self.ledger.status()["state"],"reserved")

    def test_expiry_during_read(self):
        scope=self.ledger.start_page(now=self.now)
        response=self.client.get_secret_value.return_value
        def delayed(**kw):
            self.now+=46
            return response
        self.client.get_secret_value.side_effect=delayed
        with self.assertRaises(ValueError): self.launch(scope,timeout=30)
        self.invoke.assert_not_called()

    def test_exception_redacted(self):
        scope=self.ledger.start_page(now=self.now)
        self.invoke.side_effect=RuntimeError("fixture-token-canary")
        with self.assertRaises(ValueError) as ctx: self.launch(scope,timeout=30)
        self.assertNotIn("fixture-token-canary",str(ctx.exception))
        self.assertTrue(ctx.exception.__suppress_context__)
        self.assertEqual(self.ledger.status()["state"],"reserved")


if __name__=="__main__": unittest.main()
