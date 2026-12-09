import base64
import hashlib
import io
import json
import unittest
import zipfile
from unittest.mock import Mock

import verify_control_portal_publication as verify

SHA = "a" * 40
APP = "// Release Center\nVersiones y commits de main\nrelease-environments\n".encode()
SHELL = b"<!doctype html><title>Bakata Control</title>"
CONFIG = {"origin": verify.ORIGIN, "authOrigin": "https://x.auth.us-east-1.amazoncognito.com", "clientId": "abc1234567"}


def package(app=APP, shell=SHELL, members=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in (members or verify.MEMBERS):
            archive.writestr(name, {"app.js": app, "index.html": shell}.get(name, b"# member\n"))
    return buffer.getvalue()


def reader(raw, account=verify.ACCOUNT, pointer=None, head=None):
    package_sha = hashlib.sha256(raw).hexdigest()
    pointer = pointer or {"bucket": "fixture-bucket", "version": "v1",
                          "key": f"releases/{SHA}/{package_sha}/portal.zip"}
    checksum = base64.b64encode(bytes.fromhex(package_sha)).decode("ascii")

    def read(*command):
        if command[:2] == ("sts", "get-caller-identity"):
            return {"Account": account}
        if command[:2] == ("cloudformation", "describe-stacks"):
            return {"Stacks": [{"StackName": verify.STACK, "StackStatus": "UPDATE_COMPLETE",
                                "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in
                                               (("PackageBucket", pointer["bucket"]), ("PackageKey", pointer["key"]),
                                                ("PackageVersion", pointer["version"]))]}]}
        if command[:2] == ("s3api", "head-object"):
            return dict({"VersionId": pointer["version"], "ContentLength": len(raw),
                         "ServerSideEncryption": "AES256", "ChecksumSHA256": checksum}, **(head or {}))
        if command[:2] == ("s3api", "get-object"):
            from pathlib import Path
            Path(command[-1]).write_bytes(raw)
            return {}
        raise AssertionError(command)
    return read, pointer


def fetcher(app=APP, shell=SHELL, config=CONFIG):
    def fetch(path):
        if path == "/app.js":
            return app
        if path == "/":
            return shell
        if path == "/config.json":
            return json.dumps(config).encode()
        raise AssertionError(path)
    return fetch


class PublicationVerificationTests(unittest.TestCase):
    def test_verified_only_when_all_three_facts_match(self):
        raw = package()
        read, _ = reader(raw)
        receipt = verify.verify(read, fetcher())
        self.assertEqual(receipt["decision"], "VERIFIED")
        self.assertEqual(receipt["source_commit"], SHA)
        self.assertTrue(receipt["served"]["release_center_present"])
        self.assertFalse(receipt["deployment_authorized"])
        self.assertEqual(receipt["package"]["sha256"], hashlib.sha256(raw).hexdigest())

    def test_served_bytes_must_equal_packaged_bytes(self):
        read, _ = reader(package())
        with self.assertRaisesRegex(ValueError, "served-app-js-mismatch"):
            verify.verify(read, fetcher(app=APP + b"// other\n"))
        with self.assertRaisesRegex(ValueError, "served-shell-mismatch"):
            verify.verify(read, fetcher(shell=b"other"))

    def test_release_center_marker_required(self):
        raw = package(app=b"// no marker\n")
        read, _ = reader(raw)
        with self.assertRaisesRegex(ValueError, "release-center-marker-missing"):
            verify.verify(read, fetcher(app=b"// no marker\n"))

    def test_config_is_strict(self):
        read, _ = reader(package())
        for config in (dict(CONFIG, origin="https://evil.example"), dict(CONFIG, extra="x"),
                       dict(CONFIG, clientId="bad id")):
            with self.assertRaisesRegex(ValueError, "config-invalid"):
                verify.verify(read, fetcher(config=config))

    def test_account_is_checked_before_anything_else(self):
        calls = []
        def read(*command):
            calls.append(command)
            return {"Account": "000000000000"}
        with self.assertRaisesRegex(ValueError, "wrong-account"):
            verify.verify(read, fetcher())
        self.assertEqual(len(calls), 1)

    def test_pointer_and_object_are_exact(self):
        raw = package()
        bad = {"bucket": "fixture-bucket", "version": "v1", "key": "releases/not-a-sha/x/portal.zip"}
        read, _ = reader(raw, pointer=bad)
        with self.assertRaisesRegex(ValueError, "package-pointer-invalid"):
            verify.verify(read, fetcher())
        read, _ = reader(raw, head={"ChecksumSHA256": "wrong"})
        with self.assertRaisesRegex(ValueError, "object-checksum-mismatch"):
            verify.verify(read, fetcher())
        read, _ = reader(raw, head={"VersionId": "other"})
        with self.assertRaisesRegex(ValueError, "object-version-invalid"):
            verify.verify(read, fetcher())

    def test_older_package_without_release_center_is_detected(self):
        old_app = b"// old portal without release center\n"
        raw = package(app=old_app, members=verify.REQUIRED)
        read, _ = reader(raw)
        with self.assertRaisesRegex(ValueError, "release-center-marker-missing"):
            verify.verify(read, fetcher(app=old_app))
        raw = package(members=verify.MEMBERS + ("evil.py",))
        read, _ = reader(raw)
        with self.assertRaisesRegex(ValueError, "unexpected-package-entries"):
            verify.verify(read, fetcher())

    def test_origin_is_fixed_and_bounded(self):
        with self.assertRaisesRegex(ValueError, "invalid-origin-path"):
            verify.fetch_origin("/evil")
        opener = Mock()
        response = Mock(status=200)
        response.read.return_value = b"x" * (verify.MAX_BYTES + 1)
        opener.return_value.__enter__ = Mock(return_value=response)
        opener.return_value.__exit__ = Mock(return_value=False)
        with self.assertRaisesRegex(ValueError, "origin-response-too-large"):
            verify.fetch_origin("/app.js", opener=opener)
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, verify.ORIGIN + "/app.js")


if __name__ == "__main__":
    unittest.main()
