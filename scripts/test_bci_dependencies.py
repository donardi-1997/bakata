import base64
from copy import deepcopy
import unittest

from bci_dependencies import check_npm, check_python, check_compose, check_dockerfile


class DependenciesTest(unittest.TestCase):
    def setUp(self):
        self.package = {"name": "qa", "devDependencies": {"test": "1.2.3"}}
        self.lock = {"name": "qa", "lockfileVersion": 3, "packages": {
            "": deepcopy(self.package),
            "node_modules/test": {"version": "1.2.3",
                "resolved": "https://registry.npmjs.org/test/-/test-1.2.3.tgz",
                "integrity": "sha512-" + base64.b64encode(b"x" * 64).decode()},
        }}

    def test_valid_npm(self):
        self.assertEqual(check_npm(self.package, self.lock), 1)

    def test_npm_rejects_drift(self):
        self.package["devDependencies"]["test"] = "^1.2.3"
        with self.assertRaises(ValueError):
            check_npm(self.package, self.lock)

    def test_npm_rejects_untrusted_inputs(self):
        for field, value in [
            ("resolved", "https://registry.npmjs.org.evil.invalid/test.tgz"),
            ("resolved", "http://registry.npmjs.org/test.tgz"),
            ("integrity", "sha512-invalid"), ("integrity", "sha1-abc"),
            ("version", "latest"), ("link", True),
        ]:
            with self.subTest(field=field, value=value):
                lock = deepcopy(self.lock)
                lock["packages"]["node_modules/test"][field] = value
                with self.assertRaises(ValueError):
                    check_npm(self.package, lock)

    def test_python_pins(self):
        pin = "boto3==1.44.12 --hash=sha256:" + "a" * 64
        self.assertEqual(check_python("# lock\n" + pin), 1)
        for content in ("", "boto3>=1.36", "boto3==1.44.12", pin + "\n" + pin,
                        "--extra-index-url https://example.invalid"):
            with self.subTest(content=content), self.assertRaises(ValueError):
                check_python(content)

    def test_compose_digests(self):
        line = "    image: wordpress@sha256:" + "a" * 64 + "\n"
        self.assertEqual(check_compose(line * 3), 3)
        with self.assertRaises(ValueError):
            check_compose(line * 2 + "    image: mariadb:11.4")
        with self.assertRaises(ValueError):
            check_compose(line)

    def test_dockerfile_base_digest(self):
        pinned = "FROM python:3.12-slim@sha256:" + "a" * 64
        self.assertEqual(check_dockerfile(pinned), 1)
        # Internal stages may build on an earlier stage; only the external
        # digest-pinned base is counted (MERGE-1 fixture-ci layer).
        staged = pinned + " AS base\nFROM base AS fixture-ci\nFROM base AS runtime\n"
        self.assertEqual(check_dockerfile(staged), 1)
        for source in ("FROM python:3.12-slim", "FROM latest", "",
                       "FROM runtime AS fixture-ci\n", pinned + " AS a\nFROM b\n"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                check_dockerfile(source)


if __name__ == "__main__":
    unittest.main()
