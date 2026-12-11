import base64
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
import zipfile
import bakata_control_portal_publish as p

class PublishTests(unittest.TestCase):
    def evidence(self):
        return {"source_commit":"a"*40,"package_sha256":"b"*64,"package_bytes":123}
    def test_outer_zip_checks_digest_and_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            data=io.BytesIO()
            with zipfile.ZipFile(data,"w") as z:
                for name in p.EXPECTED:
                    z.writestr(name,b"fixture")
            raw=data.getvalue()
            with self.assertRaises(ValueError):
                p.unpack(raw,"sha256:"+"0"*64,folder)
            self.assertEqual(list(folder.iterdir()),[])
            p.unpack(raw,"sha256:"+hashlib.sha256(raw).hexdigest(),folder)
            self.assertEqual({x.name for x in folder.iterdir()},p.EXPECTED)
    def test_dry_run_and_unverified_storage_no_write(self):
        read=Mock(return_value={})
        args=(read,p.ACCOUNT_ID,"fixture-bucket",{"account":"verified"},self.evidence(),Path("."))
        self.assertEqual(p.publish(*args)["publication"],"not-requested")
        self.assertEqual(read.call_count,1)
        self.assertEqual(read.call_args.args[:2],("s3api","list-object-versions"))
        read.reset_mock()
        with self.assertRaises(ValueError):
            p.publish(read,p.ACCOUNT_ID,"fixture-bucket",{"account":"blocked"},self.evidence(),Path("."),True)
        read.assert_not_called()
    def test_publish_is_conditional_binary_and_version_verified(self):
        evidence=self.evidence()
        read=Mock(side_effect=[{},{"VersionId":"v1"},{"VersionId":"v1","ChecksumSHA256":base64.b64encode(bytes.fromhex("b"*64)).decode(),
                 "ContentLength":123,"ServerSideEncryption":"AES256","ChecksumType":"FULL_OBJECT"}])
        result=p.publish(read,p.ACCOUNT_ID,"fixture-bucket",{"account":"verified"},evidence,Path("package"),True)
        self.assertEqual(result["publication"],"uploaded")
        put=read.call_args_list[1].args
        self.assertEqual(put[:2],("s3api","put-object"))
        self.assertEqual(put[put.index("--body")+1],str(Path("package")/"portal.zip"))
        self.assertEqual(put[put.index("--if-none-match")+1],"*")
        self.assertEqual(read.call_args.args[read.call_args.args.index("--version-id")+1],"v1")
    def test_ambiguous_history_never_writes(self):
        e=self.evidence()
        key=f"releases/{e['source_commit']}/{e['package_sha256']}/portal.zip"
        read=Mock(return_value={"DeleteMarkers":[{"Key":key}]})
        with self.assertRaises(ValueError):
            p.publish(read,p.ACCOUNT_ID,"fixture-bucket",{"account":"verified"},e,Path("."),True)
        self.assertEqual(read.call_count,1)
    def test_publisher_uses_real_source_topology_selector(self):
        from test_bci_topology import fixture_source
        from bpr_provenance import REQUIRED_CI_JOBS, CI_WORKFLOW
        source = "a" * 40
        ci_run = {"id": 3, "run_attempt": 1, "run_number": 3,
                  "path": CI_WORKFLOW, "head_branch": "main", "head_sha": source,
                  "event": "push", "status": "completed", "conclusion": "success",
                  "repository": {"full_name": p.REPOSITORY}}
        portal_run = dict(ci_run, id=5, run_number=5, path=p.WORKFLOW)
        ci_jobs = [{"name": name, "status": "completed", "conclusion": "success"}
                   for name in REQUIRED_CI_JOBS]
        portal_jobs = [{"name": name, "status": "completed", "conclusion": "success"}
                       for name in ("offline", "browser", "package")]
        artifact = {"id": 7, "name": f"bakata-control-portal-{source}-5-1",
                    "expired": False, "size_in_bytes": 100, "digest": "sha256:"+"b"*64}
        api = Mock()
        api.json.side_effect = lambda endpoint: fixture_source(endpoint, source)
        api.pages.side_effect = [[ci_run, portal_run], ci_jobs, portal_jobs, [artifact]]
        self.assertEqual(p.source_artifact(api, source)["artifact_id"], 7)
        self.assertEqual(api.json.call_count, 2)
        api = Mock()
        api.json.return_value = {}
        api.pages.side_effect = [[ci_run, portal_run]]
        with self.assertRaisesRegex(p.ProvenanceError, "ci-source-topology-unverified"):
            p.source_artifact(api, source)
        self.assertEqual(api.pages.call_count, 1)

    def test_artifact_requires_latest_successful_portal_run(self):
        source="a"*40
        run={"id":5,"run_attempt":1,"run_number":5,"path":p.WORKFLOW,"head_branch":"main",
             "head_sha":source,"event":"push","status":"completed","conclusion":"success","repository":{"full_name":p.REPOSITORY}}
        jobs=[{"name":name,"status":"completed","conclusion":"success"} for name in ("offline","browser","package")]
        artifact={"id":7,"name":f"bakata-control-portal-{source}-5-1","expired":False,"size_in_bytes":100,"digest":"sha256:"+"b"*64}
        with patch.object(p,"validate_ci_run",return_value={"run_id":3}):
            api=Mock()
            api.pages.side_effect=[[run],jobs,[artifact]]
            self.assertEqual(p.source_artifact(api,source)["artifact_id"],7)
            api.pages.side_effect=[[run,dict(run,id=6,run_number=6,conclusion="failure")]]
            with self.assertRaises(ValueError):
                p.source_artifact(api,source)

if __name__=="__main__":
    unittest.main()
