from pathlib import Path
import tempfile
import unittest

from bpr_qa_docker_switch import DockerDisposableAdapter, SwitchError, tree_digest, CONFIG


class BprQaDockerSwitchTests(unittest.TestCase):
    def test_tree_digest_changes_with_content(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path).resolve()
            f = root / "fixture"
            f.write_bytes(b"a")
            original = tree_digest(root)
            f.write_bytes(b"b")
            self.assertNotEqual(original, tree_digest(root))

    def test_symlink_not_hashed(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path).resolve()
            (root / "link").symlink_to("/etc/passwd")
            with self.assertRaises(SwitchError):
                tree_digest(root)

    def test_live_names_and_untrusted_workspace_rejected_before_docker(self):
        for scope, work in (("bakata-lightsail-qa", "/opt/bakata-qa/candidate"),
                            ("bakata-cd-abcdef", "/tmp"),
                            ("bakata-cd-abcdef", "/opt/bakata-qa/candidate")):
            with self.subTest(scope=scope), self.assertRaises((SwitchError, OSError)):
                DockerDisposableAdapter(scope, work, "a"*64, "b"*64,
                                        runner=lambda *a, **k: self.fail("Docker called"))

    def test_foreign_labels_rejected(self):
        a = object.__new__(DockerDisposableAdapter)
        a.scope = "bakata-cd-abcdef"
        a.runner = lambda *a, **k: '[{"Config":{"Labels":{"bakata.cd.rehearsal":"other"}}}]'
        with self.assertRaisesRegex(SwitchError, "foreign-disposable-resource"):
            a._inspect("container", "fixture")

    def test_environment_requires_disabled_payments_and_synthetic_db(self):
        a = object.__new__(DockerDisposableAdapter)
        a.env = None
        vals = {"WORDPRESS_DB_HOST":"db:3306", "WORDPRESS_DB_NAME":"drill",
                "WORDPRESS_DB_USER":"drill", "WORDPRESS_DB_PASSWORD":"a"*48,
                "WORDPRESS_CONFIG_EXTRA":CONFIG, "BQI_QA_MP_SANDBOX_APPROVED":"0"}
        def check():
            a._environment({"Config":{"Env":[k+"="+v for k,v in vals.items()]}})
        check()
        vals["BQI_QA_MP_SANDBOX_APPROVED"] = "1"
        with self.assertRaises(SwitchError):
            check()
        vals["BQI_QA_MP_SANDBOX_APPROVED"] = "0"
        vals["AWS_ACCESS_KEY_ID"] = "fixture"
        with self.assertRaises(SwitchError):
            check()

    def test_persistent_drift_prevents_remove(self):
        a = object.__new__(DockerDisposableAdapter)
        a.verify_release = lambda _: None
        a._persistent = lambda: (_ for _ in ()).throw(SwitchError("drift"))
        a.runner = lambda *a, **k: self.fail("Docker mutation attempted")
        with self.assertRaisesRegex(SwitchError, "drift"):
            a.recreate_wordpress("a"*64)


if __name__ == "__main__":
    unittest.main()
