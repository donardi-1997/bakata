"""Offline tests for the host-pull dispatch entrypoint and workflow wiring.

Everything runs against in-memory fakes: the S3 store replays the checked-in
IAM policies, STS and boto3 are doubles, and no SSM surface exists anywhere on
the path under test.
"""
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in ("infra/ops-control", "scripts", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / folder))

import bakata_ops_pull_entry as entry  # noqa: E402
import release_host_pull as hp  # noqa: E402
import release_request_api as api  # noqa: E402
import test_bakata_ops_host_pull as base  # noqa: E402
import test_bci_host_agent_ed25519 as ed_fixtures  # noqa: E402
import test_bci_host_agent_release_policy as effective  # noqa: E402

WORKFLOW = ROOT / ".github/workflows/ops-deploy.yml"


class FakeSession:
    def __init__(self, factory, role, client):
        self.factory, self.role, self.client_obj = factory, role, client

    def client(self, name):
        self.factory.clients.append((self.role, name))
        if name != "s3":
            raise AssertionError("unexpected AWS client: " + name)
        return self.client_obj


class SessionFactory:
    """Role-scoped S3 sessions backed by one store; records every request."""

    def __init__(self, store):
        self.store = store
        self.requests = []
        self.clients = []

    def __call__(self, role, name, *, tags, policy):
        self.requests.append({"role": role, "name": name, "tags": tags,
                              "policy": policy})
        if role == hp.SLOT_WRITER_ROLE:
            slot = effective.SLOT_WRITER
            client = effective.PolicyS3(
                self.store, role, effective.DISPATCHER["inline_policy"],
                slot["inline_policy"], slot["identity_fence_policy"],
                tags=dict(tags), session=policy)
        elif role == hp.APPROVAL_WRITER_ROLE:
            client = effective.PolicyS3(
                self.store, role, effective.APPROVAL["inline_policy"])
        else:
            raise AssertionError("unexpected role: " + role)
        return FakeSession(self, role, client)


class EntryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = base.FakeS3()
        self.factory = SessionFactory(self.store)
        (self.dir / "plan.json").write_text(json.dumps(base.plan()))
        self.write_bundle(self.bundle())
        self.n = 0

    def bundle(self, **overrides):
        operation = base.core()
        row = {"owner_act": base.owner_act(),
               "signed_approval": ed_fixtures.signed_approval(
                   operation, base.approval()),
               "staging": base.STAGING, "operation_id": base.OP,
               "nonce": base.NONCE, "host_epoch": 1, "sequence": 1,
               "not_before": base.START.isoformat(),
               "claim_before": base.END.isoformat()}
        row.update(overrides)
        return row

    def observe_bundle(self, **overrides):
        operation = base.observe_operation()
        row = {"signed_approval": ed_fixtures.signed_approval(
                   operation, base.observe_approval(operation)),
               "operation_id": operation["operation_id"],
               "nonce": operation["nonce"],
               "host_epoch": operation["host_epoch"],
               "sequence": operation["sequence"],
               "not_before": operation["not_before"],
               "claim_before": operation["claim_before"]}
        row.update(overrides)
        return row

    def write_bundle(self, row):
        (self.dir / "bundle.json").write_text(json.dumps(row))

    def run_main(self, *, dispatch="true", enabled="true", owner=base.SUB,
                 factory=None, observe=None):
        self.n += 1
        output = self.dir / ("receipt-%d.json" % self.n)
        argv = ["--bundle", str(self.dir / "bundle.json"),
                "--dispatch", dispatch, "--dispatch-enabled", enabled,
                "--output", str(output)]
        if observe is None:
            argv += ["--plan", str(self.dir / "plan.json"),
                     "--owner-sub", owner]
        else:
            argv += ["--observe-profile", observe]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = entry.main(argv, session_factory=factory or self.factory,
                              clock=lambda: base.NOW)
        receipt = json.loads(output.read_text()) if output.exists() else None
        return code, receipt, json.loads(out.getvalue().splitlines()[-1])

    def slot_puts(self):
        return [put for put in self.store.puts if put["Key"] == hp.SLOT_KEY]


class DispatchEntryTests(EntryCase):
    def test_dispatches_stage_through_the_existing_dispatcher(self):
        code, receipt, summary = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(receipt["state"], "dispatched")
        self.assertEqual(summary["state"], "dispatched")
        self.assertEqual(receipt["transport"], "host-pull")
        self.assertIsNone(receipt["command_id"])
        self.assertFalse(receipt["ssm_invoked"])
        self.assertFalse(receipt["deployment_verified"])
        self.assertFalse(receipt["execution_authorized"])
        self.assertEqual([put["Key"] for put in self.store.puts],
                         [hp.approval_key(base.OP), hp.SLOT_KEY])
        self.assertEqual(self.slot_puts()[0]["IfNoneMatch"], "*")
        self.assertEqual(self.slot_puts()[0]["Key"], hp.SLOT_KEY)
        slot = hp.SlotProjection(self.factory(
            hp.SLOT_WRITER_ROLE, "check", tags=effective.SLOT_WRITER[
                "session_tags"].items(),
            policy=effective.SLOT_WRITER["session_policy"]).client("s3"),
            role=hp.SLOT_WRITER_ROLE).read()
        self.assertEqual(slot["state"], "ready")
        self.assertEqual(slot["row"]["type"], hp.RELEASE_STAGE)
        self.assertEqual(receipt["delivery"]["slot_version_id"],
                         receipt["slot"]["version_id"])

    def test_workers_assume_only_the_two_reviewed_roles_with_s3_only(self):
        self.run_main()
        roles = [request["role"] for request in self.factory.requests]
        self.assertEqual(roles, [hp.SLOT_WRITER_ROLE, hp.APPROVAL_WRITER_ROLE])
        slot_request = self.factory.requests[0]
        self.assertEqual(dict(slot_request["tags"]),
                         effective.SLOT_WRITER["session_tags"])
        self.assertEqual(slot_request["policy"],
                         effective.SLOT_WRITER["session_policy"])
        self.assertIsNone(self.factory.requests[1]["policy"])
        self.assertEqual({name for _role, name in self.factory.clients}, {"s3"})

    def test_no_opt_in_means_no_aws_session_and_no_write(self):
        for dispatch, enabled in (("false", "true"), ("true", "false"),
                                  ("True", "true"), ("true", "True"),
                                  ("", ""), ("true", "1")):
            factory = SessionFactory(self.store)
            code, receipt, summary = self.run_main(
                dispatch=dispatch, enabled=enabled, factory=factory)
            self.assertEqual(code, 2, (dispatch, enabled))
            self.assertEqual(receipt["state"], "blocked")
            self.assertEqual(receipt["reason"], "dispatch-disabled")
            self.assertEqual(summary["reason"], "dispatch-disabled")
            self.assertEqual(factory.requests, [])
            self.assertEqual(factory.clients, [])
        self.assertEqual(self.store.puts, [])

    def test_ssm_sender_is_rejected_and_no_flag_can_supply_one(self):
        slot, approval = entry.build_workers(self.factory, enabled=True)
        with self.assertRaisesRegex(hp.Rejected, "ssm-not-allowed-on-host-pull"):
            entry.execute(plan=base.plan(), bundle=self.bundle(),
                          owner_sub=base.SUB, dispatch_input=True,
                          bco_dispatch_enabled="true", slot=slot,
                          approval=approval, now=base.NOW,
                          send=lambda payload: base.COMMAND)
        self.assertEqual(self.store.puts, [])
        source = (ROOT / "scripts/bakata_ops_pull_entry.py").read_text()
        for forbidden in ("send_command", "boto3.client(\"ssm\"", "client(\"ssm\"",
                          "bakata_ops_ssm", "bakata_ops_dispatch", "command_id ="):
            self.assertNotIn(forbidden, source)
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                entry.main(["--plan", "p", "--bundle", "b", "--owner-sub", "x",
                            "--dispatch", "true", "--dispatch-enabled", "true",
                            "--output", "o", "--send", "x"])

    def test_non_s3_client_request_fails_the_worker_not_the_boundary(self):
        session = self.factory(hp.APPROVAL_WRITER_ROLE, "x", tags=(), policy=None)
        with self.assertRaisesRegex(AssertionError, "unexpected AWS client: ssm"):
            session.client("ssm")

    def test_tampered_dispatcher_receipt_with_ssm_fields_blocks(self):
        slot, approval = entry.build_workers(self.factory, enabled=True)
        for field, value in (("ssm_invoked", True), ("command_id", base.COMMAND),
                             ("deployment_verified", True),
                             ("execution_authorized", True)):
            row = hp._receipt("dispatched", now=base.NOW)
            row[field] = value
            with mock.patch.object(hp, "dispatch_host_pull", return_value=row):
                with self.assertRaisesRegex(entry.Blocked,
                                            "invalid-dispatch-receipt"):
                    entry.execute(plan=base.plan(), bundle=self.bundle(),
                                  owner_sub=base.SUB, dispatch_input=True,
                                  bco_dispatch_enabled="true", slot=slot,
                                  approval=approval, now=base.NOW)

    def test_busy_target_blocks_without_a_write(self):
        slot, approval = entry.build_workers(self.factory, enabled=True)
        receipt = entry.execute(
            plan=base.plan(), bundle=self.bundle(), owner_sub=base.SUB,
            dispatch_input=True, bco_dispatch_enabled="true", slot=slot,
            approval=approval, now=base.NOW, active_targets={"production"})
        self.assertEqual(receipt["state"], "blocked")
        self.assertEqual(receipt["reason"], "concurrency-busy")
        self.assertEqual(receipt["concurrency"]["group"], "host-pull-production")
        self.assertEqual(entry.exit_code(receipt), 2)
        self.assertEqual(self.store.puts, [])

    def test_bundle_is_closed_and_cannot_request_install(self):
        for row in ({**self.bundle(), "operation_type": hp.RELEASE_INSTALL},
                    {**self.bundle(), "install_pins": base.INSTALL_PINS},
                    {key: value for key, value in self.bundle().items()
                     if key != "nonce"}):
            self.write_bundle(row)
            code, receipt, summary = self.run_main()
            self.assertEqual((code, summary["reason"]), (2, "invalid-bundle"))
            self.assertEqual(receipt["state"], "blocked")
        self.assertEqual(self.factory.requests, [])
        self.assertEqual(self.store.puts, [])

    def test_owner_and_signature_mismatch_block_before_any_write(self):
        code, _receipt, summary = self.run_main(owner=base.OTHER_SUB)
        self.assertEqual((code, summary["reason"]), (2, "owner-mismatch"))
        self.write_bundle(self.bundle(signed_approval=None))
        code, _receipt, summary = self.run_main()
        self.assertEqual((code, summary["reason"]), (2, "signed-approval-required"))
        self.assertEqual(self.store.puts, [])

    def test_repeated_identity_is_stale_and_blocks(self):
        self.assertEqual(self.run_main()[0], 0)
        code, receipt, summary = self.run_main()
        self.assertEqual((code, summary["reason"]), (2, "stale-slot-identity"))
        self.assertEqual(receipt["state"], "blocked")
        self.assertEqual(len(self.slot_puts()), 1)


class ObserveEntryTests(EntryCase):
    def test_observe_projects_only_the_profile_and_no_ssm(self):
        operation = base.observe_operation()
        self.write_bundle(self.observe_bundle())
        code, receipt, summary = self.run_main(observe="host-health")
        self.assertEqual(code, 0)
        self.assertEqual(receipt["state"], "dispatched")
        self.assertEqual(summary["state"], "dispatched")
        self.assertIsNone(receipt["command_id"])
        self.assertFalse(receipt["ssm_invoked"])
        self.assertEqual([put["Key"] for put in self.store.puts],
                         [hp.approval_key(operation["operation_id"]),
                          hp.SLOT_KEY])
        written = json.loads(self.store.current(hp.SLOT_KEY)["raw"])
        self.assertEqual(written["type"], hp.OBSERVE)
        self.assertEqual(written["parameters"], {"profile": "host-health"})

    def test_observe_bundle_is_closed(self):
        for row in ({**self.observe_bundle(), "staging": base.STAGING},
                    {key: value for key, value in self.observe_bundle().items()
                     if key != "nonce"}):
            self.write_bundle(row)
            code, receipt, summary = self.run_main(observe="host-health")
            self.assertEqual((code, summary["reason"]), (2, "invalid-bundle"))
            self.assertEqual(receipt["state"], "blocked")
        self.assertEqual(self.factory.requests, [])
        self.assertEqual(self.store.puts, [])

    def test_observe_rejects_an_ssm_sender(self):
        slot, approval = entry.build_workers(self.factory, enabled=True)
        with self.assertRaisesRegex(hp.Rejected, "ssm-not-allowed-on-host-pull"):
            entry.execute_observe(
                profile="host-health", bundle=self.observe_bundle(),
                dispatch_input=True, bco_dispatch_enabled="true", slot=slot,
                approval=approval, now=base.NOW,
                send=lambda payload: base.COMMAND)
        self.assertEqual(self.store.puts, [])

    def test_sandbox_slot_session_has_no_production_policy(self):
        path = self.dir / "target.json"
        path.write_text(json.dumps({
            "schema": "bakata-host-agent-sandbox-target-v1",
            "account": "765761474007", "bucket": "bakata-sbx-c8-sandbox",
            "host_id": "bakata-sbx-c8-sandbox", "role_suffix": "SbxC8",
            "slot_writer_role_name": "bakata-sbx-c8-slot-writer",
            "approval_publisher_role_name": "bakata-sbx-c8-approval-publisher"}))
        sandbox = hp.resolve_target({hp.TARGET_ENV: str(path)})
        self.assertEqual(entry.slot_session_scope(sandbox), ((), None))
        tags, policy = entry.slot_session_scope(hp.PROD_TARGET)
        self.assertEqual(dict(tags), effective.SLOT_WRITER["session_tags"])
        self.assertEqual(policy, effective.SLOT_WRITER["session_policy"])


class ReconciliationTests(EntryCase):
    def assert_reconciliation(self, receipt, code, summary):
        self.assertEqual(code, 3)
        self.assertEqual(receipt["state"], "reconciliation-required")
        self.assertEqual(summary["state"], "reconciliation-required")
        self.assertEqual(receipt["concurrency"]["state"], "acquired")
        self.assertIsNotNone(receipt["approval"])
        self.assertIsNone(receipt["slot"])
        self.assertIsNone(receipt["delivery"])
        self.assertIsNone(receipt["command_id"])
        self.assertFalse(receipt["ssm_invoked"])
        self.assertFalse(receipt["deployment_verified"])
        self.assertEqual(len(self.slot_puts()), 1)

    def test_lost_cas_is_reconciliation_required_and_never_retried(self):
        def compete(fake, put):
            if put["Key"] == hp.SLOT_KEY and not fake.versions.get(hp.SLOT_KEY):
                fake.seed(hp.SLOT_KEY, api._canonical(hp.build_slot_state(
                    "suspended", host_epoch=1, sequence=1, now=base.NOW)))
        self.store.before_put = compete
        code, receipt, summary = self.run_main()
        self.assert_reconciliation(receipt, code, summary)
        self.assertIn("slot-reconciliation-required", receipt["reason"])
        # The competitor owns the slot; this entry never claims it.
        self.assertEqual(len(self.store.versions[hp.SLOT_KEY]), 1)
        self.assertEqual(json.loads(self.store.current(hp.SLOT_KEY)["raw"])["state"],
                         "suspended")

    def test_lost_write_response_is_reconciliation_required(self):
        def lose(fake, put):
            if put["Key"] == hp.SLOT_KEY:
                fake.lose_next = True
        self.store.before_put = lose
        code, receipt, summary = self.run_main()
        self.assert_reconciliation(receipt, code, summary)

    def test_exit_codes_distinguish_the_three_receipt_states(self):
        self.assertEqual(entry.exit_code({"state": "dispatched"}), 0)
        self.assertEqual(entry.exit_code({"state": "blocked"}), 2)
        self.assertEqual(entry.exit_code({"state": "reconciliation-required"}), 3)
        self.assertEqual(entry.exit_code({"state": "unknown"}), 2)

    def test_output_is_create_only(self):
        output = self.dir / "receipt.json"
        output.write_text("{}")
        argv = ["--plan", str(self.dir / "plan.json"),
                "--bundle", str(self.dir / "bundle.json"),
                "--owner-sub", base.SUB, "--dispatch", "true",
                "--dispatch-enabled", "true", "--output", str(output)]
        with contextlib.redirect_stdout(io.StringIO()):
            code = entry.main(argv, session_factory=self.factory,
                              clock=lambda: base.NOW)
        # The output is claimed before any AWS call, so nothing was written.
        self.assertEqual(code, 2)
        self.assertEqual(output.read_text(), "{}")
        self.assertEqual(self.factory.requests, [])
        self.assertEqual(self.store.puts, [])


class Boto3FactoryTests(unittest.TestCase):
    def test_factory_assumes_with_tags_and_policy_and_requests_no_ssm(self):
        calls = []

        class Sts:
            def assume_role(self, **request):
                calls.append(request)
                return {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S",
                                        "SessionToken": "T"}}

        class Session:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def client(self, name):
                return Sts() if name == "sts" else (name, self.kwargs)

        fake = mock.Mock(Session=Session)
        with mock.patch.dict(sys.modules, {"boto3": fake}):
            factory = entry.boto3_session_factory()
            session = factory(hp.SLOT_WRITER_ROLE, "bco-pull-slot",
                              tags=((entry.SESSION_TAG, entry.SLOT_PURPOSE),),
                              policy={"Version": "2012-10-17", "Statement": []})
            plain = factory(hp.APPROVAL_WRITER_ROLE, "bco-pull-approval",
                            tags=(), policy=None)
        self.assertEqual(calls[0]["RoleArn"], hp.SLOT_WRITER_ROLE)
        self.assertEqual(calls[0]["Tags"], [{"Key": "bakata:purpose",
                                             "Value": "release-pull-slot-writer"}])
        self.assertEqual(calls[0]["DurationSeconds"], 900)
        self.assertEqual(json.loads(calls[0]["Policy"])["Version"], "2012-10-17")
        self.assertNotIn("Tags", calls[1])
        self.assertNotIn("Policy", calls[1])
        self.assertEqual(session.client("s3")[1]["aws_session_token"], "T")
        self.assertEqual(plain.client("s3")[0], "s3")

    def test_session_policy_is_the_reviewed_slot_writer_policy(self):
        self.assertEqual(entry._slot_session_policy(),
                         effective.SLOT_WRITER["session_policy"])
        self.assertEqual(entry.SLOT_PURPOSE,
                         effective.SLOT_WRITER["session_tags"][entry.SESSION_TAG])


class WorkflowWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        match = re.search(r"^  dispatch-production:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)",
                          cls.text, re.S | re.M)
        cls.job = match.group(0)
        marker = cls.job.index("name: Dispatch host-pull once")
        start = cls.job.rfind("\n      - ", 0, marker) + 1
        end = cls.job.find("\n      - ", marker)
        cls.pull_step = cls.job[start:end if end != -1 else None]

    def test_job_keeps_double_opt_in_environment_and_concurrency(self):
        header = self.job.split("    steps:", 1)[0]
        self.assertIn("inputs.dispatch == true", header)
        self.assertIn("vars.BCO_DISPATCH_ENABLED == 'true'", header)
        self.assertIn("environment: production", header)
        self.assertIn("host-pull-production", header)
        self.assertIn("cancel-in-progress: false", header)
        self.assertIn("inputs.transport == 'host-pull'", header)
        self.assertEqual(hp.concurrency_group("production"), "host-pull-production")

    def test_transport_is_an_explicit_input_defaulting_to_ssm(self):
        block = self.text.split("  transport:", 1)[1].split("\n      owner_sub:", 1)[0]
        self.assertIn("options: [ssm, host-pull]", block)
        self.assertIn("default: ssm", block)

    def test_branches_are_mutually_exclusive_per_transport(self):
        legacy = self.job.split("name: Dispatch once", 1)[1].split("run: |", 1)[0]
        self.assertIn("if: inputs.transport != 'host-pull'", legacy)
        self.assertIn("if: inputs.transport == 'host-pull'", self.pull_step)
        declare = self.job.split("name: Declare dispatch scope", 1)[1]
        self.assertIn("inputs.transport != 'host-pull'",
                      declare.split("run: |", 1)[0])

    def test_pull_step_invokes_the_entry_without_any_ssm_surface(self):
        self.assertIn("scripts/bakata_ops_pull_entry.py", self.pull_step)
        self.assertIn('--dispatch "$DISPATCH_INPUT"', self.pull_step)
        self.assertIn('--dispatch-enabled "$DISPATCH_ENABLED"', self.pull_step)
        self.assertIn("vars.BCO_DISPATCH_ENABLED", self.pull_step)
        for forbidden in ("ssm", "send-command", "bakata_ops_dispatch.py"):
            self.assertNotIn(forbidden, self.pull_step.lower())

    def test_pull_receipt_is_always_declared_and_uploaded(self):
        self.assertIn("ops-pull-dispatch-receipt.json", self.job)
        self.assertIn("RECONCILIATION REQUIRED", self.job)
        self.assertIn("HOST-PULL DISPATCH ONLY", self.job)


if __name__ == "__main__":
    unittest.main()
