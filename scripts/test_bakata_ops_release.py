import datetime as dt
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

import bakata_ops_release as release
from bpr_provenance import REQUIRED_CI_JOBS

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
        self.assertEqual(api.pages.call_args_list[1].args,("actions/runs/31/attempts/1/jobs","jobs"))
    def test_production_binding_is_explicit_but_not_attested(self):
        result,_=assess()
        binding=result["candidate_target_binding"]
        self.assertEqual(binding["managed_instance"],"mi-03c850e1e5e8f0cc5")
        self.assertEqual(binding["hostname"],"ip-172-26-1-7")
        self.assertEqual(binding["environment"],"production")
        self.assertFalse(result["target_binding_verified"])
        self.assertFalse(result["legacy_route"]["eligible"])
        self.assertEqual(result["legacy_route"]["document"],"Bakata-DeployDev")
        self.assertTrue(any(c["name"]=="legacy-deployment-route-reconciled" and c["state"]=="pending" for c in result["checks"]))
        self.assertFalse(result["deployment_authorized"])
    def test_qa_binding_is_distinct_and_still_paused(self):
        prod,_=assess()
        qa,_=assess("qa")
        self.assertNotEqual(prod["candidate_target_binding"]["managed_instance"],qa["candidate_target_binding"]["managed_instance"])
        self.assertEqual(qa["candidate_target_binding"]["activation"],"paused")
        self.assertFalse(qa["target_binding_verified"])
        self.assertFalse(qa["deployment_authorized"])
    def test_qa_paused(self):
        result,_=assess("qa")
        self.assertEqual(result["logical_instance"],"bakata-qa-2gb")
        self.assertTrue(any(c["name"]=="qa-activation-policy" and c["state"]=="blocked" for c in result["checks"]))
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
