"""Local maintenance boundary contracts, no real host changes."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if os.name == "posix":
    import bakata_c1_local_writer_boundary as boundary


class ProposedSsmTests(unittest.TestCase):
    def test_separate_document_keeps_existing_identity_and_fixed_dispatch(self):
        folder = ROOT / "infra/ssm"
        old = json.loads((folder / "Bakata-Prod-Deploy.json").read_text())
        new = json.loads((folder / "Bakata-Prod-Deploy-C1.proposed.json").read_text())
        self.assertEqual(old["parameters"], new["parameters"])
        self.assertEqual(new["schemaVersion"], "2.2")
        self.assertEqual(len(new["mainSteps"]), 1)
        self.assertEqual(old["mainSteps"][0]["inputs"]["runCommand"][-1],
                         'exec /usr/local/sbin/bakata-prod-release "$SSM_Sha" "$SSM_CorrelationId"')
        commands = new["mainSteps"][0]["inputs"]["runCommand"]
        self.assertEqual(commands[:-1], old["mainSteps"][0]["inputs"]["runCommand"][:-1])
        self.assertEqual(commands[-1],
                         'exec /usr/bin/python3 -I -B /usr/local/lib/bakata-c1-package-guard/dispatch.py release "$SSM_Sha" "$SSM_CorrelationId"')
        self.assertEqual(new["mainSteps"][0]["inputs"]["timeoutSeconds"], "1800")
        self.assertEqual(new["mainSteps"][0]["action"], "aws:runShellScript")
        self.assertNotIn("{{", json.dumps(new))
        execution = json.loads((ROOT / "infra/iam/bakata-prod-execution.proposed.json").read_text())
        self.assertEqual(execution["document"]["name"], "Bakata-Prod-Deploy")
        self.assertFalse(execution["execution_authority"])
        self.assertFalse(execution["activation"])


@unittest.skipUnless(os.name == "posix", "Linux process boundary")
class WriterBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.masked = dict(LoadState="masked", ActiveState="inactive", SubState="dead",
                           UnitFileState="masked", Job="0")

    def test_persistent_mask_or_absence_only(self):
        self.assertEqual(boundary.ingress_row(self.masked), self.masked)
        absent = dict(self.masked, LoadState="not-found", UnitFileState="")
        self.assertEqual(boundary.ingress_row(absent), absent)
        for changes in (dict(LoadState="loaded", UnitFileState="disabled"),
                        dict(ActiveState="active"), dict(Job="42"),
                        dict(UnitFileState="masked-runtime"), dict(SubState="running")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "ingress-not-blocked"):
                boundary.ingress_row(dict(self.masked, **changes))

    def test_all_remote_ingress_variants_checked(self):
        calls = []
        def command(*args):
            calls.append(args[-1])
            return ("\n".join(k + "=" + v for k, v in self.masked.items()) + "\n").encode()
        rows = boundary.collect_ingress(command)
        self.assertEqual(set(rows), set(boundary.INGRESS))
        self.assertEqual(calls, list(boundary.INGRESS))

    @staticmethod
    def stat_line(*, flags=0, start="12345"):
        fields = ["S"] + ["0"] * 19
        fields[6] = str(flags)
        fields[19] = start
        return "123 (synthetic ) name) " + " ".join(fields) + "\n"

    def test_proc_starttime_parser(self):
        self.assertEqual(boundary.start_time(self.stat_line()), "12345")
        with self.assertRaisesRegex(ValueError, "proc-stat"):
            boundary.start_time("123 (bad) S 1")

    def fixture(self, root, *, uids="1000 1000 1000 1000", caps="0000000000000000", flags=0):
        path = root / "123"
        path.mkdir()
        (path / "stat").write_text(self.stat_line(flags=flags))
        (path / "status").write_text("Uid:\t" + uids + "\nCapEff:\t" + caps
                                     + "\nCapPrm:\t" + caps + "\nCapAmb:\t0000000000000000\n")
        (path / "cgroup").write_text("0::/system.slice/example.service\n")
        return path

    def test_nonprivileged_and_kernel_thread_are_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.fixture(Path(tmp))
            self.assertIsNone(boundary.process_row(path))
            (path / "status").write_text("Uid:\t0 0 0 0\nCapEff:\t0\nCapPrm:\t0\nCapAmb:\t0\n")
            with self.assertRaisesRegex(ValueError, "executable-missing"):
                boundary.process_row(path)
            (path / "stat").write_text(self.stat_line(flags=0x00200000))
            self.assertIsNone(boundary.process_row(path))

    def test_privileged_process_cannot_be_silently_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.fixture(Path(tmp), caps="0000000000000001")
            with self.assertRaisesRegex(ValueError, "executable-missing"):
                boundary.process_row(path)
            # The host interpreter is root-owned on the Linux CI runner.
            exe = Path("/usr/bin/python3").resolve()
            (path / "exe").symlink_to(exe)
            row = boundary.process_row(path)
            self.assertEqual(row["exe"], str(exe))
            self.assertEqual(row["start"], "12345")
            self.assertEqual(row["cgroup"], "/system.slice/example.service")
            (path / "cgroup").write_text("1:name=systemd:/foreign\n")
            with self.assertRaisesRegex(ValueError, "cgroup-v2"):
                boundary.process_row(path)

    def test_review_is_observation_not_authorization(self):
        digest, machine = "a"*64, "b"*64
        expected = {"ingress": {"fixture": self.masked}, "processes": {"123": {"fixture": True}}}
        boot = "11111111-1111-1111-1111-111111111111"
        policy = dict(schema=boundary.SCHEMA, machine_sha256=machine, boot_id=boot,
                      maintenance_review_sha256=digest, review="independent fixture",
                      expected=expected)
        raw = json.dumps(policy).encode()
        with patch.object(boundary, "boot_id", return_value=boot), \
                patch.object(boundary.admission, "require_identity", return_value=machine), \
                patch.object(boundary, "read_policy", return_value=raw), \
                patch.object(boundary, "collect_ingress", return_value=expected["ingress"]) as ingress, \
                patch.object(boundary, "collect_processes", return_value=expected["processes"]) as processes:
            receipt = boundary.observe(review_sha256=digest, machine=machine)
            self.assertEqual(receipt["boot_id"], boot)
            with patch.object(boundary, "boot_id", return_value="22222222-2222-2222-2222-222222222222"):
                with self.assertRaisesRegex(ValueError, "boot-drift"):
                    boundary.observe(review_sha256=digest, machine=machine)
            self.assertFalse(receipt["writer_exclusion_proven"])
            self.assertFalse(receipt["installation_authorized"])
            self.assertEqual(ingress.call_count, 2)
            self.assertEqual(processes.call_count, 2)
            processes.return_value = {"999": {}}
            with self.assertRaisesRegex(ValueError, "inventory-drift"):
                boundary.observe(review_sha256=digest, machine=machine)
            with self.assertRaisesRegex(ValueError, "boundary-policy"):
                boundary.observe(review_sha256="c"*64, machine=machine)


if __name__ == "__main__":
    unittest.main()
