"""Offline validation of the Host Agent IAM proposal, units and runbooks.

No AWS, no network, no certificate, no host: JSON policies are checked
statically, session templates are rendered and narrowed locally, and the
proposed systemd/runbook artefacts are checked for the separation
contract. Live IAM enforcement is only proven by the sandbox negative
tests in docs/host-agent-operations-runbook.md (step A-5).
"""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_iam as iam  # noqa: E402
import host_agent_slot as slot  # noqa: E402

OP = "a" * 64
OTHER_OP = "b" * 64
PROPOSAL = ROOT / "infra/iam/bakata-host-agent-identity.proposed.json"
UNITS = ROOT / "infra/host-agent/systemd"
RUNBOOK = ROOT / "docs/host-agent-operations-runbook.md"
ED25519 = ROOT / "docs/host-agent-ed25519-contract.md"


def actions_of(policy):
    found = []
    for row in policy["Statement"]:
        action = row["Action"]
        found.extend([action] if isinstance(action, str) else action)
    return found


def resources_of(policy):
    found = []
    for row in policy["Statement"]:
        resource = row["Resource"]
        found.extend([resource] if isinstance(resource, str) else resource)
    return found


class ProposalShapeTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(PROPOSAL.read_text(encoding="utf-8"))

    def test_proposal_is_offline_and_valid(self):
        self.assertIs(iam.validate_proposal(self.doc), self.doc)
        self.assertEqual(self.doc["mode"], "offline-candidate")
        self.assertIs(self.doc["activation"], False)
        self.assertIs(self.doc["execution_authority"], False)
        self.assertEqual(self.doc["account"], slot.ACCOUNT)
        self.assertEqual(self.doc["region"], slot.REGION)
        self.assertEqual(self.doc["bucket"], slot.BUCKET)
        self.assertEqual(self.doc["host_id"], "bakata-prod-4gb")

    def test_blocked_by_states_poll_signal_implemented_offline(self):
        # B-1: poll-signal is implemented offline; only live
        # accreditation (A-2/A-5/A-12) remains pending.
        blocked = "\n".join(self.doc["blocked_by"])
        self.assertIn("implemented offline (`poll-signal`)", blocked)
        self.assertIn("live accreditation (A-2/A-5/A-12) pending", blocked)
        self.assertIn("split units remain templates, not an accredited "
                      "install", blocked)
        self.assertNotIn("separately reviewed code change", blocked)
        self.assertNotIn("future", blocked)
        # Session narrowing: offline builder exists; live STS/Roles
        # Anywhere enforcement is still the accreditation gate.
        self.assertIn("session narrowing por operation_id implementado "
                      "offline", blocked)
        self.assertIn("host_agent_session_policy.py", blocked)
        self.assertIn("gate de acreditacion viva", blocked)

    def test_slot_constant_matches_runtime_reader(self):
        self.assertEqual(iam.SLOT_KEY, slot.slot_key("bakata-prod-4gb"))
        self.assertEqual(iam.PREFIX, "observability/host-agent/bakata-prod-4gb/")


class PollerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.doc = iam.load_proposal()
        self.policy = self.doc["roles"]["poller"]["inline_policy"]

    def test_poller_reads_only_the_exact_slot(self):
        rendered = iam.render_poller_session()
        self.assertEqual(rendered, self.policy)
        self.assertEqual(len(rendered["Statement"]), 1)
        self.assertEqual(actions_of(rendered), ["s3:GetObject"])
        self.assertEqual(resources_of(rendered), [iam.SLOT_ARN])

    def test_poller_cannot_reach_executor_inputs_or_outputs(self):
        for forbidden in ("approvals/", "artifacts/", "claims/", "receipts/",
                          "slot.json", "PutObject", "GetObjectVersion"):
            for resource in resources_of(self.policy):
                if forbidden == "slot.json":
                    continue
                self.assertNotIn(forbidden, resource)
        self.assertNotIn("s3:PutObject", actions_of(self.policy))
        self.assertNotIn("s3:GetObjectVersion", actions_of(self.policy))


class ExecutorPolicyTests(unittest.TestCase):
    def setUp(self):
        self.doc = iam.load_proposal()
        self.policy = self.doc["roles"]["executor"]["inline_policy"]

    def test_executor_prefix_bound_is_closed(self):
        self.assertEqual(set(actions_of(self.policy)),
                         {"s3:GetObject", "s3:GetObjectVersion", "s3:PutObject"})
        prefix = "arn:aws:s3:::" + slot.BUCKET + "/" + iam.PREFIX
        for resource in resources_of(self.policy):
            self.assertTrue(resource.startswith(prefix), resource)
        writes = [r for row in self.policy["Statement"]
                  if "s3:PutObject" in (row["Action"] if isinstance(
                      row["Action"], list) else [row["Action"]])
                  for r in (row["Resource"] if isinstance(
                      row["Resource"], list) else [row["Resource"]])]
        self.assertEqual(set(writes), {prefix + "claims/*", prefix + "receipts/*"})

    def test_executor_writes_are_create_only_and_encrypted(self):
        for row in self.policy["Statement"]:
            actions = row["Action"] if isinstance(row["Action"], list) else [row["Action"]]
            if "s3:PutObject" in actions:
                equals = row["Condition"]["StringEquals"]
                self.assertEqual(equals["s3:if-none-match"], "*")
                self.assertEqual(equals["s3:x-amz-server-side-encryption"], "AES256")
                self.assertEqual(equals["s3:ResourceAccount"], slot.ACCOUNT)

    def test_executor_session_narrows_to_one_operation(self):
        rendered = iam.render_executor_session(OP)
        resources = set(resources_of(rendered))
        prefix = iam.PREFIX
        self.assertIn("arn:aws:s3:::" + slot.BUCKET + "/" + prefix
                      + "claims/" + OP + ".json", resources)
        self.assertIn("arn:aws:s3:::" + slot.BUCKET + "/" + prefix
                      + "receipts/" + OP + ".json", resources)
        for resource in resources:
            self.assertNotIn(OTHER_OP, resource)
            self.assertNotIn("*", resource[len(iam.BUCKET_ARN) + 1:].split("claims/")[-1]
                             if "/claims/" in resource else "")
        writes = [r for r in resources if "/claims/" in r or "/receipts/" in r]
        for written in writes:
            self.assertTrue(written.endswith(OP + ".json"), written)
        # Pinned reads are exact keys too (no artifact is pinned without
        # an explicit digest; the runtime builder derives it from the
        # release.stage parameters and passes it here).
        self.assertTrue(any(r.endswith("/approvals/" + OP + ".json")
                            for r in resources))
        self.assertFalse(any(r.endswith("/artifacts/*") for r in resources))
        self.assertFalse(any("*" in r for r in resources))
        with_artifact = iam.render_executor_session(
            OP, artifact_digests=("3" * 64,))
        self.assertTrue(any(r.endswith("/artifacts/" + "3" * 64 + ".zip")
                            for r in resources_of(with_artifact)))
        with self.assertRaises(iam.InvalidPolicy):
            iam.render_executor_session(OP, artifact_digests=("not-hex",))

    def test_executor_session_rejects_bad_operation_ids(self):
        for bad in ("", "A" * 64, "a" * 63, OTHER_OP + "/x", None, 42):
            with self.assertRaises(iam.InvalidPolicy):
                iam.render_executor_session(bad)


class ForbiddenSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.doc = iam.load_proposal()

    def _role_policies(self):
        policies = [self.doc["roles"][r]["inline_policy"] for r in ("poller", "executor")]
        policies += [self.doc["session_contracts"][r]["inline_policy_template"]
                     for r in ("poller", "executor")]
        return policies

    def test_no_ssm_list_delete_or_wildcard_actions(self):
        for policy in self._role_policies():
            for action in actions_of(policy):
                self.assertFalse(action.startswith("ssm:"), action)
                self.assertFalse(action.startswith("ssmmessages:"), action)
                self.assertFalse(action.startswith("ec2messages:"), action)
                self.assertFalse(action.startswith("iam:"), action)
                self.assertNotEqual(action, "*")
                self.assertNotIn("List", action)
                self.assertNotIn("Delete", action)
                self.assertNotIn("CopyObject", action)

    def test_no_other_host_or_control_keys(self):
        for policy in self._role_policies():
            for resource in resources_of(policy):
                self.assertIn("observability/host-agent/bakata-prod-4gb/", resource)
                for forbidden in ("dispatch-latch", "dispatch-closeout", "ledger",
                                  "requests/", "prod4gb/", "other-host"):
                    self.assertNotIn(forbidden, resource)

    def test_poller_has_no_path_to_executor_role(self):
        for policy in self._role_policies():
            for action in actions_of(policy):
                self.assertFalse(action.startswith("sts:"), action)
        self.assertNotEqual(iam.POLLER_ROLE_ARN, iam.EXECUTOR_ROLE_ARN)
        self.assertNotEqual(iam.POLLER_CN, iam.EXECUTOR_CN)


class TrustTests(unittest.TestCase):
    def setUp(self):
        self.doc = iam.load_proposal()

    def test_trust_is_own_pki_only(self):
        for name, cn, anchor in (
                ("poller", iam.POLLER_CN, "${HostAgentPollerTrustAnchorArn}"),
                ("executor", iam.EXECUTOR_CN, "${HostAgentExecutorTrustAnchorArn}")):
            role = self.doc["roles"][name]
            row = role["trust_policy"]["Statement"][0]
            self.assertEqual(row["Principal"],
                             {"Service": "rolesanywhere.amazonaws.com"})
            self.assertEqual(row["Condition"]["StringEquals"]
                             ["aws:PrincipalTag/x509Subject/CN"], cn)
            self.assertEqual(row["Condition"]["StringEquals"]
                             ["aws:SourceAccount"], iam.ACCOUNT)
            self.assertEqual(row["Condition"]["ArnEquals"]
                             ["aws:SourceArn"], anchor)
            blob = json.dumps(role["trust_policy"])
            for forbidden in ("BakataProdSSMRole", "mi-00a0a0f9c8820db5c",
                              "aws:userid", "ssm.amazonaws.com", "Federated"):
                self.assertNotIn(forbidden, blob)
            # IAM role maximum is 3600 (IAM minimum/default); the
            # effective TTL is the 900 s profile/session duration.
            self.assertEqual(role["max_session_duration_seconds"], 3600)
            self.assertEqual(role["profile"]["duration_seconds"], 900)
            self.assertEqual(set(row["Action"]), {
                "sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"})
            self.assertIs(role["profile"]["enabled_proposed"], False)
            self.assertIs(role["profile"]["accept_role_session_name"], False)


class ValidatorNegativeTests(unittest.TestCase):
    def setUp(self):
        self.doc = iam.load_proposal()

    def mutated(self, mutate):
        doc = copy.deepcopy(self.doc)
        mutate(doc)
        with self.assertRaises(iam.InvalidPolicy):
            iam.validate_proposal(doc)

    def test_rejects_ssm_action(self):
        def mutate(doc):
            doc["roles"]["executor"]["inline_policy"]["Statement"][0]["Action"] = [
                "ssm:SendCommand"]
        self.mutated(mutate)

    def test_rejects_list_and_delete(self):
        for action in ("s3:ListBucket", "s3:DeleteObject", "s3:CopyObject"):
            def mutate(doc, action=action):
                doc["roles"]["executor"]["inline_policy"]["Statement"][0]["Action"] = [
                    action]
            self.mutated(mutate)

    def test_rejects_widened_poller_resource(self):
        def mutate(doc):
            doc["roles"]["poller"]["inline_policy"]["Statement"][0]["Resource"] = (
                "arn:aws:s3:::" + slot.BUCKET + "/" + iam.PREFIX + "*")
        self.mutated(mutate)

    def test_rejects_other_host_resource(self):
        def mutate(doc):
            row = doc["roles"]["executor"]["inline_policy"]["Statement"][0]
            row["Resource"] = row["Resource"].replace("bakata-prod-4gb", "other-host")
        self.mutated(mutate)

    def test_rejects_unconditional_write(self):
        def mutate(doc):
            for row in doc["roles"]["executor"]["inline_policy"]["Statement"]:
                row.get("Condition", {}).get("StringEquals", {}).pop(
                    "s3:if-none-match", None)
        self.mutated(mutate)

    def test_rejects_ssm_bound_trust(self):
        def mutate(doc):
            doc["roles"]["poller"]["trust_policy"]["Statement"][0]["Principal"] = {
                "AWS": "arn:aws:iam::765761474007:role/BakataProdSSMRole"}
        self.mutated(mutate)

    def test_rejects_wildcard_cn_and_long_session(self):
        def mutate_cn(doc):
            doc["roles"]["executor"]["trust_policy"]["Statement"][0]["Condition"][
                "StringEquals"]["aws:PrincipalTag/x509Subject/CN"] = "*"
        self.mutated(mutate_cn)

        def mutate_session(doc):
            doc["roles"]["poller"]["max_session_duration_seconds"] = 43200
        self.mutated(mutate_session)

        def mutate_role_max_below_iam_minimum(doc):
            # 900 is below IAM's 3600 minimum for MaxSessionDuration.
            doc["roles"]["poller"]["max_session_duration_seconds"] = 900
        self.mutated(mutate_role_max_below_iam_minimum)

    def test_rejects_trust_without_exact_tag_and_source_actions(self):
        def mutate_missing_tag(doc):
            doc["roles"]["executor"]["trust_policy"]["Statement"][0][
                "Action"] = ["sts:AssumeRole", "sts:SetSourceIdentity"]
        self.mutated(mutate_missing_tag)

        def mutate_extra_action(doc):
            doc["roles"]["poller"]["trust_policy"]["Statement"][0][
                "Action"] = ["sts:AssumeRole", "sts:TagSession",
                             "sts:SetSourceIdentity", "s3:GetObject"]
        self.mutated(mutate_extra_action)

    def test_rejects_activation(self):
        self.mutated(lambda doc: doc.update(activation=True))


class UnitTemplateTests(unittest.TestCase):
    def _text(self, name):
        return (UNITS / name).read_text(encoding="utf-8")

    def test_split_units_exist_and_are_hardened(self):
        expected_users = {
            "bakata-host-agent-poller@.service": "bakata-poller",
            "bakata-host-agent-executor@.service": "bakata-executor",
        }
        for name, user in expected_users.items():
            text = self._text(name)
            self.assertIn("User=" + user, text)
            self.assertNotIn("User=bakata-agent", text)
            self.assertIn("NoNewPrivileges=true", text)
            self.assertIn("ProtectSystem=strict", text)
            self.assertIn("CapabilityBoundingSet=", text)
            self.assertIn("PYTHONPATH=/opt/bakata-host-agent/infra/host-agent:"
                          "/opt/bakata-host-agent/scripts", text)
            self.assertIn("/etc/bakata/host-agent/identity.json", text)
            self.assertIn("NOT installed", text)
            self.assertNotIn("User=root", text)

    def test_poller_unit_is_signal_only_and_gap_is_stated(self):
        text = self._text("bakata-host-agent-poller@.service")
        self.assertIn("poll-signal", text)
        # Implemented offline; live accreditation (gate A-2) still pending.
        self.assertIn("IMPLEMENTED OFFLINE", text)
        self.assertIn("Live accreditation is still pending", text)
        self.assertNotIn("does not exist yet", text)
        self.assertIn("credentials-poller.json", text)
        self.assertIn("Group=bakata-poller", text)
        self.assertIn("--state-dir /var/lib/bakata/host-agent-poller", text)
        self.assertIn("--signal-dir /var/lib/bakata/host-agent-signal", text)
        self.assertIn(
            "--consumed-signal-dir /var/lib/bakata/host-agent-consumed", text)
        self.assertIn(
            "ReadWritePaths=/var/lib/bakata/host-agent-poller "
            "/var/lib/bakata/host-agent-signal", text)
        read_line = next(line for line in text.splitlines()
                         if line.startswith("ReadOnlyPaths="))
        self.assertIn("/var/lib/bakata/host-agent-consumed", read_line)
        self.assertIn("MemoryMax=192M", text)

    def _execstart(self, name):
        for line in self._text(name).splitlines():
            if line.startswith("ExecStart="):
                return line
        self.fail("no ExecStart in " + name)

    def test_unprivileged_units_wire_no_stage(self):
        for name in ("bakata-host-agent@.service",
                     "bakata-host-agent-poller@.service",
                     "bakata-host-agent-executor@.service"):
            execstart = self._execstart(name)
            self.assertIn("--no-stage", execstart, name)
            self.assertNotIn("--stage-only", execstart, name)
            self.assertNotIn("User=root", self._text(name), name)

    def test_stage_unit_is_stage_only_with_readonly_journal(self):
        name = "bakata-host-agent-stage@.service"
        text = self._text(name)
        execstart = self._execstart(name)
        self.assertIn("--stage-only", execstart)
        self.assertNotIn("--no-stage", execstart)
        self.assertIn("--policy-root /etc/bakata/host-agent/policy",
                      execstart)
        self.assertIn("User=root", text)
        # Root-exclusive credential config/cache, outside agent state.
        self.assertIn(
            "BAKATA_HOST_AGENT_CREDENTIALS_CONFIG="
            "/etc/bakata/host-agent/credentials-stage.json", text)
        write_line = next(line for line in text.splitlines()
                          if line.startswith("ReadWritePaths="))
        self.assertIn("/var/lib/bakata/host-agent-stage", write_line)
        self.assertNotIn("/var/lib/bakata/production", write_line)
        self.assertIn("/run/lock/bakata-candidate-ops.lock", write_line)
        read_line = next(line for line in text.splitlines()
                         if line.startswith("ReadOnlyPaths="))
        self.assertIn("/var/lib/bakata/production", read_line)

    def test_all_units_use_runbook_layout(self):
        # N2: every unit (stage root included) uses the §2.1 layout.
        for name in ("bakata-host-agent@.service",
                     "bakata-host-agent-poller@.service",
                     "bakata-host-agent-executor@.service",
                     "bakata-host-agent-stage@.service"):
            text = self._text(name)
            self.assertIn(
                "Environment=PYTHONPATH=/opt/bakata-host-agent/infra/"
                "host-agent:/opt/bakata-host-agent/scripts", text, name)
            self.assertNotIn(
                "PYTHONPATH=/opt/bakata-host-agent:/opt/bakata-control",
                text, name)
            execstart = self._execstart(name)
            self.assertIn(
                "/opt/bakata-host-agent/infra/host-agent/host_agent_cli.py",
                execstart, name)
            self.assertNotIn("/opt/bakata-host-agent/host_agent_cli.py",
                             execstart, name)

    def test_executor_unit_is_oneshot_without_timer(self):
        text = self._text("bakata-host-agent-executor@.service")
        # The automatic local trigger exists offline as the .path unit
        # (runbook §2.6/§4); neither unit is installed.
        self.assertIn("bakata-host-agent-signal@%i.path", text)
        self.assertIn("NOT installed, live", text)
        self.assertNotIn("future signal-only poller mode", text)
        self.assertNotIn("once the automatic local trigger exists", text)
        self.assertIn("Type=oneshot", text)
        self.assertIn("poll --cycles 1", text)
        # m3: --no-stage wires no stage executor, so a writable releases
        # tree would be vestigial; only executor state plus the shared
        # consumed-confirmation directory stay writable (the signal
        # directory is read-only here: no cross-write to poller files).
        write_line = next(line for line in text.splitlines()
                          if line.startswith("ReadWritePaths="))
        self.assertEqual(
            write_line,
            "ReadWritePaths=/var/lib/bakata/host-agent "
            "/var/lib/bakata/host-agent-consumed")
        self.assertNotIn("/srv/bakata/releases", write_line)
        read_line = next(line for line in text.splitlines()
                         if line.startswith("ReadOnlyPaths="))
        self.assertIn("/var/lib/bakata/host-agent-signal", read_line)
        # current must stay read-only: staging never switches the runtime.
        self.assertIn("ReadOnlyPaths=", text)
        self.assertIn("/srv/bakata/current", text)
        self.assertNotIn("ReadWritePaths=/srv/bakata/current", text)
        self.assertFalse((UNITS / "bakata-host-agent-executor@.timer").exists())

    def test_signal_path_unit_triggers_only_unprivileged_executor(self):
        text = self._text("bakata-host-agent-signal@.path")
        self.assertIn("NOT installed", text)
        # Watches exactly the poller's signal file in the shared
        # signal directory both split units are wired with.
        self.assertIn(
            "PathChanged=/var/lib/bakata/host-agent-signal/signal.json",
            text)
        self.assertIn("re-written", text)
        self.assertIn("PathChanged only reports changes after the "
                      "watcher is armed", text)
        # Activates only the existing unprivileged executor template,
        # propagating the instance; never the root stage unit.
        self.assertIn("Unit=bakata-host-agent-executor@%i.service", text)
        unit_lines = [line for line in text.splitlines()
                      if line.startswith("Unit=")]
        self.assertEqual(unit_lines,
                         ["Unit=bakata-host-agent-executor@%i.service"])
        # No AccuracySec in [Path] (systemd 255 ignores it there); the
        # poller alone marks the 120 s +/- 15 s cadence.
        self.assertNotIn("AccuracySec=120s", text)
        self.assertFalse(any(
            line.startswith("AccuracySec=") for line in text.splitlines()))
        self.assertIn("No `AccuracySec` directive", text)
        self.assertIn("120 s +/- 15 s", text)
        self.assertIn("WantedBy=multi-user.target", text)
        self.assertIn("[Path]", text)
        self.assertIn("[Install]", text)
        # No shell, no payload handling in the path unit itself.
        self.assertNotIn("ExecStart=", text)
        self.assertNotIn("ExecStartPre=", text)
        self.assertIn("never authority", text)
        self.assertIn("consumed-signal.json", text)
        self.assertIn("never deletes or rewrites signal.json", text)


class RunbookTests(unittest.TestCase):
    def setUp(self):
        self.runbook = RUNBOOK.read_text(encoding="utf-8")
        self.ed25519 = ED25519.read_text(encoding="utf-8")

    def test_install_runbook_covers_user_dirs_and_rollback(self):
        for needle in ("bakata-poller", "bakata-executor",
                       "/etc/bakata/host-agent",
                       "/var/lib/bakata/host-agent", "identity.json",
                       "PYTHONPATH", "Rollback", "rollback"):
            self.assertIn(needle, self.runbook)
        self.assertNotIn("bakata-agent", self.runbook)

    def test_runbook_provisions_root_custody_and_stat_gates(self):
        for needle in (
                "install -d -m 0751 -o root -g root "
                "/etc/bakata/host-agent",
                "install -d -m 0700 -o root -g root "
                "/etc/bakata/host-agent/policy",
                "stat -c '%n %U %a'",
                "sudo -u bakata-executor test -r "
                "/etc/bakata/host-agent/identity.json",
                "sudo -u bakata-poller test ! -r "
                "/etc/bakata/host-agent/<instancia>.env",
                "/srv/bakata/releases",
                "/run/lock/bakata-candidate-ops.lock",
                "/var/backups/bakata-prod-candidate",
                "/var/lib/bakata/production/release-journal.json",
                "/etc/bakata/runtime-consumes-current",
                "--stage-only", "--no-stage"):
            self.assertIn(needle, self.runbook)
        # The policy directory must never live under agent-writable state.
        self.assertNotIn("/var/lib/bakata/host-agent/policy", self.runbook)
        self.assertNotIn(
            "install -d -m 0700 -o root -g root /etc/bakata/host-agent\n",
            self.runbook)

    def test_runbook_provisions_shared_state_for_both_uids(self):
        # N1(d)/§3.7 + m2: pre-provisioned executor-owned lock, r/w gates
        # for root+executor, per-service private roots with only the
        # signal/consumed dirs shared, two-UID observe->stage->observe.
        for needle in (
                "install -m 0600 -o bakata-executor -g bakata-executor /dev/null",
                "/var/lib/bakata/host-agent/lock",
                "sudo -u bakata-executor test -w "
                "/var/lib/bakata/host-agent/lock",
                "test -w /var/lib/bakata/host-agent/lock",
                "dos UID reales",
                "observe→stage→observe",
                "ni exige\n`--registry` por diseño"):
            self.assertIn(needle, self.runbook)
        for needle in (
                "--signal-dir /var/lib/bakata/host-agent-signal",
                "/var/lib/bakata/host-agent-poller",
                "/var/lib/bakata/host-agent-stage",
                "sudo -u bakata-poller test ! -r "
                "/etc/bakata/host-agent/credentials-executor.json",
                "sudo -u bakata-executor test ! -r "
                "/etc/bakata/host-agent/credentials-poller.json",
                "sudo -u bakata-executor test ! -w "
                "/var/lib/bakata/host-agent-signal",
                "sudo -u bakata-poller test ! -w "
                "/var/lib/bakata/host-agent-consumed"):
            self.assertIn(needle, self.runbook)

    def test_accreditation_covers_ssm_disabled_and_pass_fail(self):
        for needle in ("PASS", "FAIL", "amazon-ssm-agent", "/root/.aws",
                       "900", "CloudTrail", "stage"):
            self.assertIn(needle, self.runbook)

    def test_runbook_states_poll_signal_and_helper_offline_status(self):
        for needle in ("poll-signal", "implementado offline",
                       "acreditación viva pendiente",
                       "host_agent_credentials.py", "host_agent_poll_signal.py",
                       "host_agent_ssm_meter.py", "8006", "16.214"):
            self.assertIn(needle, self.runbook)
        self.assertNotIn("Modo `poll-signal` del poller y disparo local "
                         "del ejecutor: no implementados", self.runbook)

    def test_runbook_states_session_narrowing_offline_live_gate_pending(self):
        for needle in ("host_agent_session_policy.py",
                       "Session narrowing por\n   `operation_id`: "
                       "**implementado offline**",
                       "session-policy-unavailable",
                       "imposición efectiva en vivo por Roles Anywhere/STS",
                       "gate de\n   acreditación viva (A-2/A-5/A-12)"):
            self.assertIn(needle, self.runbook)
        self.assertNotIn("el CLI\n   actual usa un único cliente sin "
                         "narrowing", self.runbook)

    def test_runbook_states_signal_path_trigger_offline_not_installed(self):
        for needle in ("bakata-host-agent-signal@.path", "PathChanged",
                       "/var/lib/bakata/host-agent-signal/signal.json",
                       "rearmed=true",
                       "Unit=bakata-host-agent-executor@%i.service",
                       "sin directiva `AccuracySec`",
                       "consumed-signal.json",
                       "signal-already-consumed", "implementado offline",
                       "no instalado"):
            self.assertIn(needle, self.runbook)
        # BAJO-1: no AccuracySec on the .path; the poller marks cadence.
        self.assertNotIn("AccuracySec=120s", self.runbook)
        self.assertIn("120 s ±15 s", self.runbook)
        self.assertIn("no la `.path`", self.runbook)
        # The manual start is no longer the (only) documented trigger.
        self.assertNotIn("Pendiente: el disparo local automático del "
                         "ejecutor desde la señal", self.runbook)

    def test_ed25519_contract_separates_purposes_and_defers_decisions(self):
        for needle in ("owner-authorization", "verifier-attestation",
                       "host-identity", "rotación",
                       "custodia", "A1", "generated here"):
            self.assertIn(needle, self.ed25519)


if __name__ == "__main__":
    unittest.main()
