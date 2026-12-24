"""Offline tests for the attestor one-shot units and their closed entry.

Covers `infra/host-agent/host_agent_attest_entry.py` (fixed layout, closed
argument construction, create-only outbox) and the two proposed systemd
templates. No AWS, no systemd activation, no real keys: the verifier and
observer programs are replaced by recording fakes on every path.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra" / "host-agent"))
sys.path.insert(0, str(ROOT / "scripts"))

import host_agent_attest_entry as entry  # noqa: E402
import bakata_hostagent_package as package  # noqa: E402

CID = "ab" * 32
UNITS = {
    "verifier": ("bakata-attest-verifier@.service", "bakata-verifier"),
    "observer": ("bakata-attest-observer@.service", "bakata-observer"),
}


def signed(service, ok=True):
    return {
        "schema": "bakata-host-agent-%s-result-v1" % service,
        "ok": ok,
        "reason": None if ok else "results-mismatch",
        "detail": [] if ok else ["interval-bound"],
        "execution_authorized": False,
        "attestation": {"schema": "bakata-host-agent-act-v1"} if ok else None,
    }


class FakeService:
    def __init__(self, result=None, code=0):
        self.calls = []
        self.result = result
        self.code = code

    def main(self, argv, out=None):
        self.calls.append(list(argv))
        if self.result is not None and out is not None:
            out.write(json.dumps(self.result, sort_keys=True,
                                 separators=(",", ":")) + "\n")
        return self.code


class Fixture:
    def __init__(self, base, service="verifier"):
        self.root = Path(base)
        self.service = service
        config = self.root / "etc" / "bakata-attest" / service
        (config / "custody").mkdir(parents=True)
        (config / "registry.json").write_text("{}\n", encoding="utf-8")
        (config / "pin-sha256").write_text("a" * 64 + "\n", encoding="ascii")
        identity = ("svc-bakata-verifier-1" if service == "verifier"
                    else "svc-bakata-observer-1")
        (config / "identity").write_text(identity + "\n", encoding="ascii")
        (config / "roster.json").write_text("{}\n", encoding="utf-8")
        inbox = self.root / "var" / "lib" / "bakata" / "attest-inbox" / service / CID
        inbox.mkdir(parents=True)
        for name in ("receipt", "evidence"):
            (inbox / (name + ".json")).write_text("{}\n", encoding="utf-8")
        (inbox / "request.json").write_text(
            json.dumps({"correlation_id": CID}) + "\n", encoding="utf-8")
        self.outbox_dir = self.root / "var" / "lib" / "bakata" / "attest-outbox" / service
        self.outbox_dir.mkdir(parents=True)
        self.outbox = self.outbox_dir / (CID + ".json")

    def config(self):
        return self.root / "etc" / "bakata-attest" / self.service

    def inbox(self):
        return (self.root / "var" / "lib" / "bakata" / "attest-inbox"
                / self.service / CID)


class EntryLayoutTests(unittest.TestCase):
    def test_layout_relative_paths_are_fixed(self):
        with tempfile.TemporaryDirectory() as base:
            config, inbox, outbox = entry._layout(base, "verifier", CID)
            root = Path(base)
            self.assertEqual(config, root / "etc/bakata-attest/verifier")
            self.assertEqual(
                inbox, root / "var/lib/bakata/attest-inbox/verifier" / CID)
            self.assertEqual(
                outbox,
                root / "var/lib/bakata/attest-outbox/verifier" / (CID + ".json"))


class EntryArgumentTests(unittest.TestCase):
    def test_exact_closed_arguments(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            fake = FakeService(signed("verifier"))
            entry.run("verifier", CID, base, modules={"verifier": fake})
            self.assertEqual(len(fake.calls), 1)
            config, inbox = fixture.config(), fixture.inbox()
            self.assertEqual(fake.calls[0], [
                "--custody", str(config / "custody"),
                "--registry", str(config / "registry.json"),
                "--pin-sha256", "a" * 64,
                "--verifier-identity", "svc-bakata-verifier-1",
                "--roster", str(config / "roster.json"),
                "--receipt", str(inbox / "receipt.json"),
                "--evidence", str(inbox / "evidence.json"),
                "--request", str(inbox / "request.json"),
            ])

    def test_observer_uses_its_own_identity_flag(self):
        with tempfile.TemporaryDirectory() as base:
            Fixture(base, "observer")
            fake = FakeService(signed("observer"))
            entry.run("observer", CID, base, modules={"observer": fake})
            argv = fake.calls[0]
            self.assertIn("--observer-identity", argv)
            self.assertNotIn("--verifier-identity", argv)

    def test_invalid_correlation_ids_never_reach_the_program(self):
        with tempfile.TemporaryDirectory() as base:
            Fixture(base)
            fake = FakeService(signed("verifier"))
            for value in (".", "..", "a/b", "", "x" * 65, "with space", "ñ"):
                with self.assertRaises(entry.Refused) as caught:
                    entry.run("verifier", value, base,
                              modules={"verifier": fake})
                self.assertEqual(caught.exception.reason,
                                 "correlation-id-invalid")
            self.assertEqual(fake.calls, [])

    def test_invalid_or_missing_inputs_never_reach_the_program(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            fake = FakeService(signed("verifier"))
            for name, content in (("pin-sha256", "not-hex\n"),
                                  ("identity", "svc:with/slash\n")):
                path = fixture.config() / name
                original = path.read_text(encoding="ascii")
                path.write_text(content, encoding="ascii")
                with self.assertRaises(entry.Refused):
                    entry.run("verifier", CID, base,
                              modules={"verifier": fake})
                path.write_text(original, encoding="ascii")
            (fixture.config() / "pin-sha256").unlink()
            with self.assertRaises(entry.Refused) as caught:
                entry.run("verifier", CID, base, modules={"verifier": fake})
            self.assertEqual(caught.exception.reason, "input-unavailable")
            self.assertEqual(fake.calls, [])


class EntryOutboxTests(unittest.TestCase):
    def test_signed_result_is_written_once_and_never_replaced(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            fake = FakeService(signed("verifier"))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    entry.run("verifier", CID, base,
                              modules={"verifier": fake}), 0)
            first = fixture.outbox.read_text(encoding="ascii")
            self.assertTrue(first.endswith("\n"))
            self.assertTrue(json.loads(first)["ok"])
            with self.assertRaises(entry.Refused) as caught:
                entry.run("verifier", CID, base, modules={"verifier": fake})
            self.assertEqual(caught.exception.reason, "result-exists")
            self.assertEqual(fixture.outbox.read_text(encoding="ascii"), first)

    def test_rejection_is_printed_but_consumes_no_outbox_slot(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            rejecting = FakeService(signed("verifier", ok=False), code=2)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(
                    entry.run("verifier", CID, base,
                              modules={"verifier": rejecting}), 2)
            self.assertFalse(fixture.outbox.exists())
            self.assertEqual(json.loads(output.getvalue())["reason"],
                             "results-mismatch")
            # The same act can be retried after fixing an input.
            signing = FakeService(signed("verifier"))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    entry.run("verifier", CID, base,
                              modules={"verifier": signing}), 0)
            self.assertTrue(fixture.outbox.exists())

    def test_missing_outbox_directory_is_a_closed_refusal(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            fixture.outbox_dir.rmdir()
            fake = FakeService(signed("verifier"))
            with self.assertRaises(entry.Refused) as caught:
                entry.run("verifier", CID, base, modules={"verifier": fake})
            self.assertEqual(caught.exception.reason, "outbox-unavailable")
            # Refused BEFORE signing: no custody commit can be burned.
            self.assertEqual(fake.calls, [])

    def test_taken_outbox_slot_refuses_before_signing(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            fixture.outbox.write_text("taken\n", encoding="ascii")
            fake = FakeService(signed("verifier"))
            with self.assertRaises(entry.Refused) as caught:
                entry.run("verifier", CID, base, modules={"verifier": fake})
            self.assertEqual(caught.exception.reason, "result-exists")
            self.assertEqual(fake.calls, [])
            self.assertEqual(fixture.outbox.read_text(encoding="ascii"),
                             "taken\n")

    def test_signing_failure_releases_the_reservation(self):
        class Exploding:
            def main(self, argv, out=None):
                raise RuntimeError("boom")

        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            with self.assertRaises(RuntimeError):
                entry.run("verifier", CID, base,
                          modules={"verifier": Exploding()})
            self.assertFalse(fixture.outbox.exists())

    def test_request_correlation_must_match_the_instance(self):
        with tempfile.TemporaryDirectory() as base:
            fixture = Fixture(base)
            (fixture.inbox() / "request.json").write_text(
                json.dumps({"correlation_id": "other"}), encoding="utf-8")
            fake = FakeService(signed("verifier"))
            with self.assertRaises(entry.Refused) as caught:
                entry.run("verifier", CID, base, modules={"verifier": fake})
            self.assertEqual(caught.exception.reason,
                             "correlation-id-mismatch")
            self.assertEqual(fake.calls, [])
            self.assertFalse(fixture.outbox.exists())

    def test_malformed_or_authorizing_results_are_refused(self):
        with tempfile.TemporaryDirectory() as base:
            Fixture(base)
            bad_rows = (
                {"schema": "bakata-host-agent-verifier-result-v1"},
                dict(signed("verifier"), execution_authorized=True),
                dict(signed("verifier"), ok="yes"),
                dict(signed("observer")),
            )
            for row in bad_rows:
                fake = FakeService(row)
                with self.assertRaises(entry.Refused) as caught:
                    entry.run("verifier", CID, base,
                              modules={"verifier": fake})
                self.assertEqual(caught.exception.reason, "result-invalid")

    def test_main_maps_refusals_to_exit_codes(self):
        with tempfile.TemporaryDirectory() as base:
            Fixture(base)
            fake = FakeService(signed("verifier"))
            entry.SERVICES["verifier"] = fake
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(
                        entry.main(["--root", base, "verifier", CID]), 0)
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(
                        entry.main(["--root", base, "verifier", CID]), 3)
                self.assertIn("result-exists", stderr.getvalue())
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(
                        entry.main(["--root", base, "verifier", "a/b"]), 2)
            finally:
                entry.SERVICES["verifier"] = entry.host_agent_verifier
            with self.assertRaises(SystemExit) as caught:
                entry.main(["other", CID])
            self.assertEqual(caught.exception.code, 2)


class UnitTemplateTests(unittest.TestCase):
    def parse(self, name):
        text = (ROOT / "infra" / "host-agent" / "systemd" / name).read_text(
            encoding="utf-8")
        rows = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("["):
                continue
            key, _, value = line.partition("=")
            self.assertNotIn(key, rows, "duplicate key %s" % key)
            rows[key] = value
        return text, rows

    def test_units_are_oneshot_owner_started_and_networkless(self):
        for service, (name, user) in UNITS.items():
            text, rows = self.parse(name)
            self.assertEqual(rows["Type"], "oneshot", name)
            self.assertEqual(rows["User"], user, name)
            self.assertEqual(rows["Group"], user, name)
            self.assertEqual(
                rows["ExecStart"],
                "/usr/bin/python3 /opt/bakata-host-agent/infra/host-agent/"
                "host_agent_attest_entry.py %s %%i" % service, name)
            self.assertEqual(rows["RestrictAddressFamilies"], "AF_UNIX", name)
            self.assertEqual(rows["NoNewPrivileges"], "true", name)
            self.assertEqual(rows["UMask"], "0077", name)
            self.assertNotIn("[Install]", text, name)
            self.assertNotIn("ListenStream", text, name)
            self.assertNotIn("WantedBy", text, name)
            self.assertEqual(
                rows["ReadWritePaths"],
                "/etc/bakata-attest/%s/custody "
                "/var/lib/bakata/attest-outbox/%s" % (service, service), name)
            readonly = rows["ReadOnlyPaths"].split()
            self.assertIn("/opt/bakata-host-agent", readonly, name)
            self.assertIn("/var/lib/bakata/attest-inbox", readonly, name)
            self.assertIn("/etc/bakata-attest/%s" % service, readonly, name)

    def test_new_files_are_packageable(self):
        self.assertTrue(package._path_allowed(
            "infra/host-agent/host_agent_attest_entry.py"))
        for name, _user in UNITS.values():
            self.assertTrue(package._path_allowed(
                "infra/host-agent/systemd/" + name))


if __name__ == "__main__":
    unittest.main()
