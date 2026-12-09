import json
import hashlib
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
import zipfile
import bakata_control_portal_preflight as p
from package_bakata_control_portal import ROOT,FILES,build

class PreflightTests(unittest.TestCase):
    def test_package_and_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            sha="a"*40
            build(folder/"portal.zip")
            (folder/"template.json").write_bytes((ROOT/"infra/ops-control/template.json").read_bytes())
            (folder/"source-commit").write_bytes((sha+"\n").encode("ascii"))
            def sums():
                (folder/"SHA256SUMS").write_text("".join(hashlib.sha256((folder/name).read_bytes()).hexdigest()+"  "+name+"\n" for name in ("portal.zip","template.json","source-commit")),encoding="ascii")
            sums()
            with patch.object(p,"is_main_ancestor",return_value=True),patch.object(p,"git_blob",side_effect=lambda root,sha,path:(ROOT/path).read_bytes()):
                self.assertEqual(p.verify_package(ROOT,folder,sha)["files"],len(FILES))
                (folder/"portal.zip").unlink()
                with zipfile.ZipFile(folder/"portal.zip","w") as z:
                    for name,path in FILES.items():
                        info=zipfile.ZipInfo(name)
                        info.external_attr=0o100644<<16
                        z.writestr(info,b"tampered" if name=="portal.py" else (ROOT/path).read_bytes())
                sums()
                with self.assertRaisesRegex(ValueError,"package-source-mismatch"):
                    p.verify_package(ROOT,folder,sha)
    def test_wrong_account_no_other_queries(self):
        read=Mock(return_value={"Account":"000000000000"})
        self.assertEqual(p.assess_aws(read,"111111111111"),{"account":"blocked"})
        read.assert_called_once_with("sts","get-caller-identity")
    def test_storage_retention_preserves_release_versions(self):
        template=json.loads((ROOT/"infra/ops-control/storage-template.json").read_text())
        self.assertEqual(template["Parameters"]["EnableEvidenceRetention"]["Default"],"false")
        bucket=template["Resources"]["PackageBucket"]
        self.assertEqual(bucket["DeletionPolicy"],"Retain")
        self.assertEqual(bucket["UpdateReplacePolicy"],"Retain")
        policy=bucket["Properties"]["LifecycleConfiguration"]["Fn::If"]
        self.assertEqual(policy[0],"EvidenceRetentionEnabled")
        self.assertEqual(policy[2],{"Ref":"AWS::NoValue"})
        self.assertEqual(policy[1]["Rules"],[{"Id":"ControlEvidence"+key.upper(),
            "Prefix":"observability/"+key+"/current.json","Status":"Enabled",
            "NoncurrentVersionExpiration":{"NoncurrentDays":30,"NewerNoncurrentVersions":10}}
            for key in ("p0","p1","p2","host","billing")])
        self.assertEqual(bucket["Properties"]["VersioningConfiguration"]["Status"],"Enabled")

    def test_missing_bucket_is_pending(self):
        read=Mock(side_effect=[{"Account":"111111111111"},{"AccountLimit":{"UnreservedConcurrentExecutions":10}}])
        self.assertEqual(p.assess_aws(read,"111111111111")["private-versioned-package-bucket"],"pending")
    def test_insecure_bucket_rejected(self):
        answers={
            "get-caller-identity":{"Account":"111111111111"},
            "get-account-settings":{"AccountLimit":{"UnreservedConcurrentExecutions":10}},
            "get-bucket-location":{"LocationConstraint":None},
            "get-bucket-versioning":{"Status":"Suspended"},
            "get-public-access-block":{"PublicAccessBlockConfiguration":{"BlockPublicAcls":False}},
            "get-bucket-policy-status":{"PolicyStatus":{"IsPublic":True}},
            "get-bucket-ownership-controls":{"OwnershipControls":{"Rules":[{"ObjectOwnership":"ObjectWriter"}]}},
            "get-bucket-encryption":{"ServerSideEncryptionConfiguration":{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}}}
        read=Mock(side_effect=lambda *cmd:answers[cmd[1]])
        result=p.assess_aws(read,"111111111111","fixture-bucket")
        self.assertEqual(result["bucket-versioning"],"blocked")
        self.assertEqual(result["bucket-not-public"],"blocked")
        self.assertEqual(result["bucket-public-access-block"],"blocked")
        self.assertEqual(result["bucket-owner-enforced"],"blocked")
        self.assertEqual(result["bucket-encryption"],"verified")
        for call in read.call_args_list[2:]:
            self.assertIn("--expected-bucket-owner",call.args)

    def test_exact_s3_object_version(self):
        evidence={"source_commit":"a"*40,"package_sha256":"b"*64,"package_bytes":123}
        good={"VersionId":"opaque-version","ChecksumSHA256":base64.b64encode(bytes.fromhex("b"*64)).decode("ascii"),
              "ContentLength":123,"ServerSideEncryption":"AES256","ChecksumType":"FULL_OBJECT"}
        read=Mock(return_value=good)
        args=(read,{"account":"verified","bucket-versioning":"verified"},"111111111111","fixture-bucket",evidence)
        result=p.assess_object(*args,"opaque-version")
        self.assertEqual(result["state"],"verified")
        self.assertEqual(result["key"],"releases/"+"a"*40+"/"+"b"*64+"/portal.zip")
        self.assertIn("--version-id",read.call_args.args)
        self.assertIn("--checksum-mode",read.call_args.args)
        for change in ({"VersionId":"other"},{"ChecksumSHA256":"wrong"},{"ContentLength":124},{"DeleteMarker":True},{"ChecksumType":"COMPOSITE"},{"ServerSideEncryption":None}):
            read.return_value=dict(good,**change)
            self.assertEqual(p.assess_object(*args,"opaque-version")["state"],"blocked")

    def test_object_not_read_when_prerequisites_missing(self):
        evidence={"source_commit":"a"*40,"package_sha256":"b"*64,"package_bytes":123}
        read=Mock()
        self.assertEqual(p.assess_object(read,{"account":"verified"},"111111111111","fixture-bucket",evidence)["state"],"pending")
        self.assertEqual(p.assess_object(read,{"account":"blocked"},"111111111111","fixture-bucket",evidence,"version")["state"],"blocked")
        self.assertEqual(p.assess_object(read,{"account":"verified"},"111111111111","fixture-bucket",evidence,"null")["state"],"blocked")
        read.assert_not_called()

if __name__=="__main__":
    unittest.main()
