import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import zipfile

import bakata_ops_census_artifact as census
from test_bakata_ops_release import SHA, run, jobs
from test_bci_topology import fixture_source


def fixture(**changes):
    raw=b"synthetic-inner"
    receipt={"state":"CENSUS_RELEASE_PACKAGE_VERIFIED","commit":SHA,
             "sha256":hashlib.sha256(raw).hexdigest(),"files":2,"bytes":len(raw),"activation":False}
    receipt.update(changes)
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w") as z:
        z.writestr("bakata-census.zip",raw)
        z.writestr("receipt.json",json.dumps(receipt))
    outer=stream.getvalue()
    return outer,"sha256:"+hashlib.sha256(outer).hexdigest()


class CensusAdmissionTests(unittest.TestCase):
    def test_digest_and_receipt_and_trusted_verifier(self):
        raw,digest=fixture()
        with patch.object(census,"verify_package",return_value={"files":{"a":"x","b":"y"}}) as verify:
            result=census.bundle(raw,SHA,digest)
        self.assertFalse(result["activation"])
        verify.assert_called_once()

    def test_reject_activated_wrong_commit_and_wrong_digest(self):
        for overrides in ({"activation":True},{"commit":"b"*40},{"sha256":"b"*64}):
            raw,digest=fixture(**overrides)
            with patch.object(census,"verify_package") as verify:
                with self.assertRaisesRegex(census.ProvenanceError,"receipt-mismatch"):
                    census.bundle(raw,SHA,digest)
                verify.assert_not_called()
        raw,digest=fixture()
        with self.assertRaisesRegex(census.ProvenanceError,"digest-mismatch"):
            census.bundle(raw,SHA,"sha256:"+"0"*64)

    def receive_fixture(self, **binding_changes):
        raw,digest=fixture()
        api=Mock()
        api.json.side_effect=lambda endpoint: (run() if endpoint=="actions/runs/31"
                                               else fixture_source(endpoint, SHA))
        binding={"id":31,"repository_id":census.REPO_ID,"head_repository_id":census.REPO_ID,
                 "head_branch":"main","head_sha":SHA}
        binding.update(binding_changes)
        artifact={"name":"census-release-offline_contracts-31-1","id":22,
                  "expired":False,"size_in_bytes":len(raw),"digest":digest,"workflow_run":binding}
        api.pages.side_effect=[[artifact],[run()],jobs()]
        api.download.return_value=raw
        ci={"workflow":census.CI_WORKFLOW,"source_commit":SHA,"run_id":31,"run_attempt":1}
        return api,ci

    def test_exact_main_artifact(self):
        api,ci=self.receive_fixture()
        with patch.object(census,"is_main_ancestor",return_value=True), patch.object(census,"verify_package",return_value={"files":{"a":1,"b":2}}):
            result=census.receive_census(Path("."),SHA,api,ci,31,1)
        self.assertEqual(result["github_artifact_id"],22)
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["activation"])

    def test_reject_pr_and_other_attempt_before_download(self):
        api,ci=self.receive_fixture(head_branch="feature")
        with patch.object(census,"is_main_ancestor",return_value=True):
            with self.assertRaisesRegex(census.ProvenanceError,"binding-invalid"):
                census.receive_census(Path("."),SHA,api,ci,31,1)
        api.download.assert_not_called()
        with self.assertRaisesRegex(census.ProvenanceError,"exact-latest-main-ci"):
            census.receive_census(Path("."),SHA,api,ci,31,2)

if __name__=="__main__":
    unittest.main()
