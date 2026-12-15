import datetime as dt
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

import bakata_ops_release as release
from bpr_provenance import REQUIRED_CI_JOBS
from test_bci_topology import fixture_source

SHA = "a"*40
def run(**overrides):
    value={"head_sha":SHA,"head_branch":"main","path":".github/workflows/ci.yml",
           "event":"push","status":"completed","conclusion":"success","id":31,
           "run_number":31,"run_attempt":1,"repository":{"full_name":release.REPOSITORY}}
    value.update(overrides)
    return value

def jobs():
    return [{"name":n,"status":"completed","conclusion":"success"} for n in REQUIRED_CI_JOBS]

def assess(target="production",runs=None,job_rows=None,ancestor=True):
    api=Mock()
    api.json.side_effect=lambda endpoint: fixture_source(endpoint, SHA)
    api.pages.side_effect=[runs if runs is not None else [run()],job_rows if job_rows is not None else jobs()]
    with patch.object(release,"is_main_ancestor",return_value=ancestor):
        result=release.plan(Path("."),SHA,target,api,now=dt.datetime(2026,12,6,tzinfo=dt.timezone.utc))
    return result,api

class ReleaseTests(unittest.TestCase):
    def test_green_is_not_authorization(self):
        result,api=assess()
        self.assertEqual(result["ci"]["run_id"],31)
        self.assertEqual(result["decision"],"NO-GO")
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["deployment_performed"])
        policy = result["candidate_identity"]["approval_policy"]
        self.assertTrue(policy["explicit_request_required"])
        self.assertFalse(policy["manual_approval_required"])
        self.assertFalse(policy["live_protection_verified"])
        self.assertEqual(api.pages.call_args_list[1].args,("actions/runs/31/attempts/1/jobs","jobs"))
    def test_independent_direct_route_metadata(self):
        prod,_=assess()
        qa,_=assess("qa")
        contract=prod["direct_store_contract"]
        self.assertEqual(contract["target"],"production")
        self.assertEqual(contract["source_ref"],"refs/heads/main")
        self.assertFalse(contract["qa_promotion_required"])
        self.assertFalse(contract["execution_enabled"])
        self.assertIn("isolated_candidate_acceptance",contract["required_gates"])
        self.assertEqual(prod["decision"],"NO-GO")
        self.assertIsNone(qa["direct_store_contract"])
        self.assertEqual(qa["candidate_target_binding"]["state"],"not-provisioned")
        self.assertEqual(qa["decision"],"NO-GO")

    def test_production_binding_is_explicit_but_not_attested(self):
        result,_=assess()
        binding=result["candidate_target_binding"]
        self.assertEqual(binding["managed_instance"],"mi-00a0a0f9c8820db5c")
        self.assertEqual(binding["hostname"],"ip-172-26-7-217")
        self.assertEqual(binding["environment"],"production")
        self.assertFalse(result["target_binding_verified"])
        self.assertFalse(result["candidate_identity"]["execution_authority"])
        self.assertFalse(result["candidate_identity"]["environment_protection_verified"])
        self.assertFalse(result["legacy_route"]["eligible"])
        self.assertEqual(result["legacy_route"]["document"],"Bakata-DeployDev")
        self.assertTrue(any(c["name"]=="legacy-deployment-route-reconciled" and c["state"]=="pending" for c in result["checks"]))
        self.assertFalse(result["deployment_authorized"])
    def test_qa_is_not_provisioned_and_not_synthesized(self):
        _prod,_=assess()
        qa,_=assess("qa")
        self.assertEqual(qa["logical_instance"],"bakata-qa")
        self.assertEqual(qa["candidate_target_binding"],{"environment":"qa","provisioned":False,
            "state":"not-provisioned","reason":"no-lightsail-instance; static-ip-released; ssm-node-retired"})
        self.assertEqual(qa["candidate_identity"]["activation"],"not-provisioned")
        self.assertFalse(qa["target_binding_verified"])
        self.assertFalse(qa["deployment_authorized"])
    def test_verified_artifact_does_not_authorize_deploy(self):
        api=Mock()
        api.json.side_effect=lambda endpoint: fixture_source(endpoint, SHA)
        api.pages.side_effect=[[run()],jobs()]
        with patch.object(release,"is_main_ancestor",return_value=True), \
             patch.object(release,"receive_bpr",return_value={"source_commit":SHA,"deployment_authorized":False}) as receive:
            result=release.plan(Path("."),SHA,"production",api,publisher_run=99,publisher_attempt=1)
        receive.assert_called_once()
        self.assertEqual(result["artifact_receipt"]["source_commit"],SHA)
        self.assertTrue(any(c["name"]=="immutable-artifact-and-provenance" and c["state"]=="verified" for c in result["checks"]))
        self.assertEqual(result["decision"],"NO-GO")
        self.assertFalse(result["deployment_authorized"])

    def test_invalid_artifact_receipt_blocks(self):
        api=Mock()
        api.json.side_effect=lambda endpoint: fixture_source(endpoint, SHA)
        api.pages.side_effect=[[run()],jobs()]
        with patch.object(release,"is_main_ancestor",return_value=True), \
             patch.object(release,"receive_bpr",side_effect=release.ProvenanceError("artifact-plan-binding-mismatch")):
            result=release.plan(Path("."),SHA,"production",api,publisher_run=99,publisher_attempt=1)
        self.assertIsNone(result["artifact_receipt"])
        self.assertTrue(any(c["name"]=="immutable-artifact-and-provenance" and c["state"]=="blocked" for c in result["checks"]))

    def test_receive_exact_bpr_publisher_and_recheck_ci(self):
        api=Mock()
        api.json.return_value=run(id=99,path=release.PUBLISH_WORKFLOW,event="workflow_dispatch")
        artifact={"name":f"bpr-release-{SHA}-99-1","id":17,"expired":False,
                  "size_in_bytes":4,"workflow_run":{"id":99}}
        api.pages.side_effect=[[{"name":"publish","status":"completed","conclusion":"success"}],
                               [artifact],[run()]]
        api.download.return_value=b"test"
        receipt={"source_commit":SHA,"ci_run_id":31,"ci_run_attempt":1,
                 "deployment_authorized":False,"deployment_performed":False}
        with patch.object(release,"is_main_ancestor",return_value=True), \
             patch.object(release,"verify_bundle",return_value=(receipt,{})) as verify:
            self.assertEqual(release.receive_bpr(Path("."),SHA,api,{"run_id":31,"run_attempt":1},99,1),receipt)
        api.download.assert_called_once_with("actions/artifacts/17/zip")
        self.assertEqual(verify.call_args.kwargs["remote_artifact"],artifact)

    def test_receive_rejects_wrong_artifact_without_download(self):
        api=Mock()
        api.json.return_value=run(id=99,path=release.PUBLISH_WORKFLOW,event="workflow_dispatch")
        api.pages.side_effect=[[{"name":"publish","status":"completed","conclusion":"success"}],
                               [{"name":f"bpr-release-{SHA}-99-2","id":17}]]
        with patch.object(release,"is_main_ancestor",return_value=True):
            with self.assertRaisesRegex(release.ProvenanceError,"not-unique"):
                release.receive_bpr(Path("."),SHA,api,{"run_id":31,"run_attempt":1},99,1)
        api.download.assert_not_called()

    def test_pinned_metadata_and_bytes_and_receipt(self):
        raw=b"test"
        h=hashlib.sha256(raw).hexdigest()
        pin=release.artifact_pin(17,"sha256:"+h)
        for fault in ("none","id","digest","bytes","receipt"):
            api=Mock()
            api.json.return_value=run(id=99,path=release.PUBLISH_WORKFLOW,event="workflow_dispatch")
            artifact={"name":f"bpr-release-{SHA}-99-1","id":17,"expired":False,
                      "digest":"sha256:"+h,"size_in_bytes":4,"workflow_run":{"id":99}}
            receipt={"source_commit":SHA,"ci_run_id":31,"ci_run_attempt":1,
                     "github_artifact_id":17,"github_artifact_sha256":h,
                     "deployment_authorized":False,"deployment_performed":False}
            if fault=="id": artifact["id"]=18
            if fault=="digest": artifact["digest"]="sha256:"+"0"*64
            if fault=="receipt": receipt["github_artifact_id"]=18
            api.pages.side_effect=[[{"name":"publish","status":"completed","conclusion":"success"}],
                                   [artifact],[run()]]
            api.download.return_value=b"evil" if fault=="bytes" else raw
            with patch.object(release,"is_main_ancestor",return_value=True), \
                 patch.object(release,"verify_bundle",return_value=(receipt,{})) as verify:
                args=(Path("."),SHA,api,{"run_id":31,"run_attempt":1},99,1)
                if fault=="none":
                    self.assertEqual(release.receive_bpr(*args,pin=pin),receipt)
                else:
                    with self.assertRaisesRegex(release.ProvenanceError,"selected-artifact-"):
                        release.receive_bpr(*args,pin=pin)
                if fault in ("id","digest"): api.download.assert_not_called()
                if fault in ("id","digest","bytes"): verify.assert_not_called()

    def test_binding_is_target_specific_and_non_authorizing(self):
        api=Mock()
        api.json.side_effect=lambda endpoint: fixture_source(endpoint, SHA)
        api.pages.side_effect=[[run()],jobs()]
        receipt={"source_commit":SHA,"deployment_authorized":False}
        with patch.object(release,"is_main_ancestor",return_value=True), \
             patch.object(release,"receive_bpr",return_value=receipt) as receive:
            result=release.plan(Path("."),SHA,"production",api,publisher_run=99,publisher_attempt=1,
                                expected_artifact_id=17,expected_github_digest="sha256:"+"a"*64)
        self.assertEqual(receive.call_args.kwargs["pin"],result["selected_artifact_pin"])
        binding=result["preparation_binding"]
        self.assertEqual(binding["receipt_sha256"],release.digest(receipt))
        self.assertEqual(binding["github_artifact_sha256"], "a"*64)
        import bakata_ops_deploy as deploy
        request = deploy.build(result, deploy.AUTHORIZATION["production"])
        self.assertEqual(request["artifact_sha256"], "a"*64)
        self.assertFalse(request["deployment_authorized"])
        self.assertEqual(binding["binding_sha256"],release.digest({k:v for k,v in binding.items() if k!="binding_sha256"}))
        self.assertEqual(binding["target"],"production")
        self.assertFalse(binding["deployment_authorized"])
        self.assertFalse(result["deployment_authorized"])
        self.assertEqual(result["decision"],"NO-GO")
        qa,_=assess("qa")
        self.assertIsNone(qa["preparation_binding"])
        self.assertTrue(any(c["name"]=="target-provisioning" and c["state"]=="blocked" for c in qa["checks"]))

    def test_partial_or_invalid_pin_never_queries_api(self):
        for kwargs in (
            {"expected_artifact_id":17},
            {"expected_github_digest":"sha256:"+"a"*64},
            {"expected_artifact_id":True,"expected_github_digest":"sha256:"+"a"*64},
            {"expected_artifact_id":17,"expected_github_digest":"latest"},
            {"expected_artifact_id":17,"expected_github_digest":"sha256:"+"a"*64},
            {"expected_artifact_id":17,"expected_github_digest":"sha256:"+"a"*64,
             "publisher_run":99,"publisher_attempt":1,"component":"intelligence-census"},
        ):
            api=Mock()
            with self.assertRaises(ValueError):
                release.plan(Path("."),SHA,"production",api,**kwargs)
            api.pages.assert_not_called()

    def test_census_component_uses_its_own_verifier(self):
        api=Mock()
        api.json.side_effect=lambda endpoint: fixture_source(endpoint, SHA)
        api.pages.side_effect=[[run()],jobs()]
        with patch.object(release,"is_main_ancestor",return_value=True), \
             patch.object(release,"receive_census",return_value={"decision":"verified"}) as census, \
             patch.object(release,"receive_bpr") as bpr:
            result=release.plan(Path("."),SHA,"production",api,publisher_run=31,publisher_attempt=1,component="intelligence-census")
        census.assert_called_once()
        bpr.assert_not_called()
        self.assertEqual(result["component"],"intelligence-census")
        self.assertIsNone(result["direct_store_contract"])
        self.assertEqual(result["decision"],"NO-GO")
        self.assertFalse(result["deployment_authorized"])

    def test_qa_not_provisioned(self):
        result,_=assess("qa")
        self.assertEqual(result["logical_instance"],"bakata-qa")
        self.assertTrue(any(c["name"]=="target-provisioning" and c["state"]=="blocked" for c in result["checks"]))
    def test_newer_failed_run_blocks(self):
        result,_=assess(runs=[run(),run(id=32,run_number=32,conclusion="failure")])
        self.assertIsNone(result["ci"])
    def test_wrong_sha_and_pr_runs_do_not_count(self):
        for wrong in (run(head_sha="b"*40),run(event="pull_request"),run(head_branch="feature")):
            result,_=assess(runs=[wrong])
            self.assertIsNone(result["ci"])
    def test_missing_or_skipped_job(self):
        for rows in (jobs()[:-1],jobs()+[jobs()[0]], [dict(j,conclusion="skipped") for j in jobs()]):
            result,_=assess(job_rows=rows)
            self.assertIsNone(result["ci"])
    def test_source_evidence_missing_blocks_plan(self):
        api=Mock()
        api.pages.side_effect=[[run()], jobs()]
        api.json.return_value={}
        with patch.object(release,"is_main_ancestor",return_value=True):
            result=release.plan(Path("."),SHA,"production",api)
        self.assertIsNone(result["ci"])
        self.assertFalse(result["deployment_authorized"])
        self.assertTrue(any(c["name"]=="exact-main-foundation"
                            and c["reason"]=="ci-source-topology-unverified"
                            for c in result["checks"]))
        self.assertEqual(api.pages.call_count,1)

    def test_no_api_if_not_ancestor(self):
        result,api=assess(ancestor=False)
        self.assertIsNone(result["ci"])
        api.pages.assert_not_called()
    def test_invalid_target_or_sha(self):
        for source,target in (("main","production"),(SHA,"dev"),(SHA,"bqi-qa")):
            with self.assertRaises(ValueError):
                release.plan(Path("."),source,target,Mock())

if __name__=="__main__":
    unittest.main()
