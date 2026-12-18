"""Offline tests for the Host Agent target (account/bucket/host) selection.

BC-4: the production default must be byte-identical to the former hard-coded
values, and an isolated sandbox is reachable only through an explicit,
validated selection that can never collide with production names.
No AWS, no network.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOST_AGENT = ROOT / "infra/host-agent"
sys.path.insert(0, str(HOST_AGENT))

import host_agent_target as target  # noqa: E402

PROD_ACCOUNT = "765761474007"
PROD_BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PROD_HOST = "bakata-prod-4gb"
SANDBOX = {
    "schema": "bakata-host-agent-sandbox-target-v1",
    "account": "765761474007",
    "bucket": "bakata-sbx-c8-sandbox",
    "host_id": "bakata-sbx-c8-sandbox",
    "role_suffix": "SbxC8",
}
PROPOSALS = (
    "infra/iam/bakata-host-agent-identity.proposed.json",
    "infra/iam/bakata-host-agent-bucket-guards.approved.json",
    "infra/host-agent/bakata-host-agent-broker.proposed.json",
)
PROBE = r"""
import json, sys
sys.path.insert(0, %(ha)r)
import host_agent_target as t
import host_agent_slot as slot
import host_agent_iam as iam
import host_agent_bucket_guards as guards
import host_agent_credentials as creds
import host_agent_sts_broker as broker
import host_agent_session_policy as session
out = {
    "sandbox": t.TARGET.sandbox,
    "slot": [slot.ACCOUNT, slot.REGION, slot.BUCKET],
    "iam": [iam.HOST_ID, iam.POLLER_ROLE_ARN, iam.EXECUTOR_ROLE_ARN,
            iam.SLOT_KEY, iam.POLLER_CN, iam.EXECUTOR_CN],
    "guards": [guards.ACCOUNT, guards.BUCKET, guards.HOST_PREFIX,
               guards.EXECUTOR_ROLE_ARN],
    "creds": [creds.BROKER_EMITTER_ROLE_ARN, creds.BROKER_PROFILE_NAME,
              creds._role_arn_for("poller"), creds._role_arn_for("executor")],
    "broker": [broker.BROKER_ROLE_ARN, broker.BROKER_ROLE_NAME,
               broker.BROKER_CN, broker.HOST_ID],
}
def render(path):
    return json.loads(t.render_text(open(path, encoding="utf-8").read()))
iam.validate_proposal(render(%(identity)r))
guards.validate_guards(render(%(guards)r))
broker.validate_broker_proposal(render(%(broker)r))
try:
    session._check_host(%(prod_host)r)
    out["prod_host_rejected"] = False
except Exception:
    out["prod_host_rejected"] = True
session._check_host(iam.HOST_ID)
print(json.dumps(out))
"""


def run_probe(env_extra=None, *, expect_ok=True):
    env = {k: v for k, v in os.environ.items()
           if k != target.ENV_VAR and not k.startswith("PYTHON")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(env_extra or {})
    code = PROBE % {
        "ha": str(HOST_AGENT), "identity": str(ROOT / PROPOSALS[0]),
        "guards": str(ROOT / PROPOSALS[1]), "broker": str(ROOT / PROPOSALS[2]),
        "prod_host": PROD_HOST}
    done = subprocess.run([sys.executable, "-c", code], env=env,
                          capture_output=True, text=True, timeout=120)
    if expect_ok:
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    return done


class TargetFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, row, name="target.json", raw=None):
        path = Path(self.tmp.name) / name
        path.write_bytes(raw if raw is not None
                         else json.dumps(row).encode("utf-8"))
        return str(path)


class ProductionDefault(unittest.TestCase):
    def test_default_equals_former_literals(self):
        self.assertIs(target.resolve({}), target.PROD)
        self.assertEqual(
            (target.PROD.account, target.PROD.region, target.PROD.bucket,
             target.PROD.host_id, target.PROD.role_suffix),
            (PROD_ACCOUNT, "us-east-1", PROD_BUCKET, PROD_HOST, ""))
        self.assertFalse(target.PROD.sandbox)
        for base in target.ROLE_BASES:
            self.assertEqual(target.PROD.role_arn(base),
                             "arn:aws:iam::765761474007:role/" + base)

    def test_modules_keep_production_values_without_selection(self):
        out = run_probe()
        self.assertFalse(out["sandbox"])
        self.assertEqual(out["slot"], [PROD_ACCOUNT, "us-east-1", PROD_BUCKET])
        self.assertEqual(out["iam"], [
            PROD_HOST,
            "arn:aws:iam::765761474007:role/BakataHostAgentPoller",
            "arn:aws:iam::765761474007:role/BakataHostAgentExecutor",
            "observability/host-agent/bakata-prod-4gb/slot.json",
            "bakata-host-agent-poller-bakata-prod-4gb",
            "bakata-host-agent-executor-bakata-prod-4gb"])
        self.assertEqual(out["guards"], [
            PROD_ACCOUNT, PROD_BUCKET, "observability/host-agent/bakata-prod-4gb/",
            "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"])
        self.assertEqual(out["creds"], [
            "arn:aws:iam::765761474007:role/BakataHostAgentBroker",
            "bakata-host-agent-broker-bakata-prod-4gb",
            "arn:aws:iam::765761474007:role/BakataHostAgentPoller",
            "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"])
        self.assertEqual(out["broker"], [
            "arn:aws:iam::765761474007:role/BakataHostAgentBroker",
            "BakataHostAgentBroker",
            "bakata-host-agent-broker-bakata-prod-4gb", PROD_HOST])

    def test_render_is_identity_for_production(self):
        text = (ROOT / PROPOSALS[0]).read_text(encoding="utf-8")
        self.assertEqual(target.render_text(text, target.PROD), text)

    def test_no_production_artifact_selects_the_sandbox(self):
        offenders = []
        for path in (ROOT / "infra").rglob("*"):
            if (path.is_file() and path.name != "host_agent_target.py"
                    and path.suffix in {".py", ".json", ".service", ".path",
                                        ".timer", ".socket", ".conf", ".env",
                                        ".sh", ".yml", ".yaml", ".md", ".template"}):
                if target.ENV_VAR in path.read_text(
                        encoding="utf-8", errors="replace"):
                    offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])


class SandboxSelection(TargetFiles):
    def test_valid_selection_is_isolated_from_production(self):
        chosen = target.resolve({target.ENV_VAR: self.write(SANDBOX)})
        self.assertTrue(chosen.sandbox)
        self.assertEqual(chosen.bucket, "bakata-sbx-c8-sandbox")
        self.assertEqual(chosen.host_id, "bakata-sbx-c8-sandbox")
        self.assertEqual(chosen.region, "us-east-1")
        for base in target.ROLE_BASES:
            self.assertEqual(chosen.role_name(base), base + "SbxC8")
            self.assertNotEqual(chosen.role_arn(base),
                                target.PROD.role_arn(base))
        with self.assertRaises(target.TargetError):
            chosen.role_name("BakataProdSSMRole")

    def test_modules_follow_the_selection_and_validate_rendered_proposals(self):
        out = run_probe({target.ENV_VAR: self.write(SANDBOX)})
        self.assertTrue(out["sandbox"])
        self.assertEqual(out["slot"],
                         [PROD_ACCOUNT, "us-east-1", "bakata-sbx-c8-sandbox"])
        flat = json.dumps(out)
        self.assertNotIn(PROD_BUCKET, flat)
        self.assertNotIn(PROD_HOST, flat)
        self.assertNotIn("HostAgentPoller\"", flat)
        self.assertEqual(out["iam"][0], "bakata-sbx-c8-sandbox")
        self.assertTrue(out["iam"][1].endswith("BakataHostAgentPollerSbxC8"))
        self.assertTrue(out["creds"][0].endswith("BakataHostAgentBrokerSbxC8"))
        self.assertEqual(out["broker"][1], "BakataHostAgentBrokerSbxC8")
        self.assertEqual(out["broker"][2],
                         "bakata-host-agent-broker-bakata-sbx-c8-sandbox")
        # The sandbox identity can never be exercised against the PROD host.
        self.assertTrue(out["prod_host_rejected"])

    def test_rendered_proposals_keep_no_production_literal(self):
        chosen = target.parse_sandbox(json.dumps(SANDBOX).encode("utf-8"))
        for relative in PROPOSALS:
            text = (ROOT / relative).read_text(encoding="utf-8")
            rendered = target.render_text(text, chosen)
            self.assertNotIn(PROD_BUCKET, rendered, relative)
            self.assertNotIn(PROD_HOST, rendered, relative)
            self.assertNotIn("HostAgentPoller\"", rendered, relative)
            self.assertNotIn("HostAgentExecutor\"", rendered, relative)
            self.assertNotIn("role/BakataHostAgentBroker\"", rendered, relative)
            json.loads(rendered)

    def test_invalid_selection_fails_closed_at_import(self):
        bad = self.write(dict(SANDBOX, bucket=PROD_BUCKET))
        done = run_probe({target.ENV_VAR: bad}, expect_ok=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("TargetError", done.stderr)
        empty = run_probe({target.ENV_VAR: ""}, expect_ok=False)
        self.assertNotEqual(empty.returncode, 0)
        missing = run_probe(
            {target.ENV_VAR: str(Path(self.tmp.name) / "none.json")},
            expect_ok=False)
        self.assertNotEqual(missing.returncode, 0)

    def test_rejections(self):
        cases = {
            "prod-bucket": dict(SANDBOX, bucket=PROD_BUCKET),
            "prod-host": dict(SANDBOX, host_id=PROD_HOST),
            "bucket-not-sbx": dict(SANDBOX, bucket="other-bucket-c8"),
            "host-not-sbx": dict(SANDBOX, host_id="bakata-c8-sandbox"),
            "suffix-empty": dict(SANDBOX, role_suffix=""),
            "suffix-not-sbx": dict(SANDBOX, role_suffix="C8"),
            "suffix-slash": dict(SANDBOX, role_suffix="Sbx/C8"),
            "account-short": dict(SANDBOX, account="12345"),
            "account-alpha": dict(SANDBOX, account="76576147400a"),
            "schema": dict(SANDBOX, schema="other"),
            "bucket-upper": dict(SANDBOX, bucket="bakata-sbx-C8"),
            "bucket-dots": dict(SANDBOX, bucket="bakata-sbx-c8..x"),
            "number-field": dict(SANDBOX, account=765761474007),
        }
        for name, row in cases.items():
            with self.subTest(name):
                with self.assertRaises(target.TargetError):
                    target.resolve({target.ENV_VAR: self.write(row, name + ".json")})

    def test_shape_rejections(self):
        extra = dict(SANDBOX, region="us-west-2")
        missing = {k: v for k, v in SANDBOX.items() if k != "role_suffix"}
        dup = (b'{"schema":"bakata-host-agent-sandbox-target-v1",'
               b'"account":"765761474007","account":"765761474007",'
               b'"bucket":"bakata-sbx-c8-sandbox","host_id":"bakata-sbx-c8-sandbox",'
               b'"role_suffix":"SbxC8"}')
        for name, raw in (("extra", json.dumps(extra).encode()),
                          ("missing", json.dumps(missing).encode()),
                          ("duplicate", dup), ("list", b"[]"),
                          ("garbage", b"\xff\xfe{"), ("big", b" " * 5000)):
            with self.subTest(name):
                path = self.write(None, name + ".json", raw=raw)
                with self.assertRaises(target.TargetError):
                    target.resolve({target.ENV_VAR: path})
        with self.assertRaises(target.TargetError):
            target.resolve({target.ENV_VAR: "relative/target.json"})
        with self.assertRaises(target.TargetError):
            target.resolve({target.ENV_VAR: self.tmp.name})


if __name__ == "__main__":
    unittest.main()
