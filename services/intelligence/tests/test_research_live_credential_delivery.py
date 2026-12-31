import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from intelligence.catalog_census_coordinator import pristine_source_ref
from intelligence.dropify_capture import policy
from intelligence.research_credentials import SecretBinding, SCHEMA
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_credential_delivery import (
    ADMISSION_SCHEMA, FRAME_SCHEMA, binding_ref, delivery, provenance_ref,
)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=1795748400
        self.binding=SecretBinding("arn:aws:secretsmanager:us-east-1:123456789012:secret:bakata/research/dropify/pilot-Ab1234","a"*32,"123456789012","7")
        # The provenance commitment is the PRISTINE/sweep digest, never the
        # secret binding hash; both are 64-hex and must stay distinguishable.
        self.provenance=pristine_source_ref(checkpoint_name="catalog-pilot-ci",
            archive_sha256="b"*64, source_commit="c"*40)
        self.plan=policy("pilot-ci","7",1,3,self.now+120,"ci",self.provenance)
        self.ledger=PilotLedger.initialize(Path(tmp.name)/"ledger.sqlite",self.plan,now=self.now)
        self.addCleanup(self.ledger.close)
        self.client=Mock()
        self.client.get_secret_value.return_value={"ARN":self.binding.arn,"VersionId":self.binding.version,"VersionStages":["AWSCURRENT"],"SecretString":json.dumps({"schema":SCHEMA,"store_id":"7","token":"fixture-token-canary"})}
        self.invoke=Mock(return_value=b"synthetic projected response")
        self.admission=self.admission_for(self.binding)
        self.launch=delivery(self.ledger,self.binding,self.client,self.invoke,
                             admission=self.admission,clock=lambda:self.now)

    def admission_for(self, binding, *, provenance=None, credential=None, store=None):
        return {"schema":ADMISSION_SCHEMA,
                "plan":dict(self.plan, source_ref=self.provenance if provenance is None else provenance),
                "credential_ref":binding_ref(binding) if credential is None else credential,
                "credential_store":binding.store if store is None else store}

    def foreign(self):
        return SecretBinding("arn:aws:secretsmanager:us-east-1:210987654321:secret:bakata/research/dropify/foreign-Zz9876","d"*32,"210987654321","8")

    def test_page_one_positive_control_through_real_delivery(self):
        # Page 1 of a PRISTINE-shaped plan: both commitments are distinct and
        # the real delivery() verification runs (no stub of its checks).
        scope=self.ledger.start_page(now=self.now)
        self.assertEqual(self.launch(scope,timeout=30),b"synthetic projected response")
        self.assertEqual(self.plan["first"],1)
        self.assertNotEqual(self.provenance,binding_ref(self.binding))
        self.assertEqual(provenance_ref(self.plan["source_ref"]),self.provenance)
        self.client.get_secret_value.assert_called_once_with(SecretId=self.binding.arn,VersionId=self.binding.version,VersionStage="AWSCURRENT")
        self.invoke.assert_called_once()
        args,kwargs=self.invoke.call_args
        self.assertEqual(args,(scope,))
        self.assertEqual(json.loads(kwargs["stdin"]),{"schema":FRAME_SCHEMA,"store_id":"7","binding_ref":binding_ref(self.binding),"provenance_ref":self.provenance,"token":"fixture-token-canary"})
        self.assertNotIn("fixture-token-canary",repr(scope))

    def test_no_reservation_no_read(self):
        with self.assertRaises(ValueError):
            self.launch({"attempt":"a"*32},timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()

    def test_valid_provenance_with_foreign_secret_or_store_blocks_before_provider(self):
        foreign=self.foreign()
        scope=self.ledger.start_page(now=self.now)
        # Admission still names the reviewed secret: the foreign binding (and
        # its store) must not be usable even with a valid provenance digest.
        with self.assertRaises(ValueError):
            delivery(self.ledger,foreign,self.client,self.invoke,
                     admission=self.admission,clock=lambda:self.now)(scope,timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()
        # Same secret but the admission claims another store.
        with self.assertRaises(ValueError):
            delivery(self.ledger,self.binding,self.client,self.invoke,
                     admission=self.admission_for(self.binding,store="8"),
                     clock=lambda:self.now)(scope,timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()

    def test_valid_credential_with_foreign_provenance_blocks_before_provider(self):
        scope=self.ledger.start_page(now=self.now)
        # The admission's provenance differs from the ledger plan: a matching
        # secret binding must not accredit provenance.
        with self.assertRaises(ValueError):
            delivery(self.ledger,self.binding,self.client,self.invoke,
                     admission=self.admission_for(self.binding,provenance="d"*64),
                     clock=lambda:self.now)(scope,timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()
        # And the provenance digest is not accepted in the credential slot.
        with self.assertRaises(ValueError):
            delivery(self.ledger,self.binding,self.client,self.invoke,
                     admission=self.admission_for(self.binding,credential=self.provenance),
                     clock=lambda:self.now)(scope,timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()

    def test_rejects_malformed_admission_provenance(self):
        scope=self.ledger.start_page(now=self.now)
        for admission in (None,{},dict(self.admission,schema="bakata-census-window-admission-v2"),
                          self.admission_for(self.binding,provenance="not-hex"),
                          self.admission_for(self.binding,credential="A"*64)):
            with self.subTest(admission=admission),self.assertRaises(ValueError):
                delivery(self.ledger,self.binding,self.client,self.invoke,
                         admission=admission,clock=lambda:self.now)(scope,timeout=30)
        self.client.get_secret_value.assert_not_called()
        self.invoke.assert_not_called()

    def test_wrong_version_before_read(self):
        other=SecretBinding(self.binding.arn,"b"*32,self.binding.account,"7")
        scope=self.ledger.start_page(now=self.now)
        with self.assertRaises(ValueError):
            delivery(self.ledger,other,self.client,self.invoke,
                     admission=self.admission,clock=lambda:self.now)(scope,timeout=30)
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
