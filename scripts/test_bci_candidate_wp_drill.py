#!/usr/bin/env python3
"""BCI static safety contract for the candidate-only functional drill."""
import unittest

import bakata_candidate_wp_drill as drill
import bakata_candidate_runtime_layer as runtime
import bakata_prod_upstream as upstream_pins
import bakata_candidate_rollback_drill as rollback
import bakata_candidate_admin_drill as admin
import bakata_candidate_readiness as readiness
import bakata_candidate_pki_provision as pki
import bakata_candidate_broker_install as broker_install
import research_dropi_credential_broker as broker


class CandidateWpDrillTests(unittest.TestCase):
    def test_exact_immutable_mounts(self):
        mounts = drill.mount_args()
        self.assertEqual(len(mounts), 4)
        self.assertEqual(mounts[::2], ["--mount"] * 2)
        self.assertTrue(all(entry.endswith(",readonly") for entry in mounts[1::2]))
        self.assertEqual(len(set(mounts[1::2])), 2)
        self.assertTrue(all(str(drill.RELEASE) in item for item in mounts[1::2]))
        self.assertNotIn(str(drill.ASSETS), " ".join(mounts))
        self.assertNotIn("current", " ".join(mounts))
        self.assertNotIn("/home/ubuntu", " ".join(mounts))

    def test_isolated_resources_are_distinct_from_old_drill(self):
        self.assertNotEqual(drill.DB, "bakata-restore-drill-20261208")
        self.assertNotEqual(drill.DB_VOLUME, "bakata-restore-drill-data-20261208")
        self.assertEqual(drill.COMMIT, "ee6bccce3425ece18f3a9e4f3415e0e05377e47c")
        self.assertEqual(len(drill.FONTS), 3)
        privileges = set(drill.CLONE_DB_PRIVILEGES.split(", "))
        self.assertEqual(privileges, {"SELECT", "INSERT", "UPDATE", "DELETE",
                                      "CREATE", "ALTER", "INDEX"})
        self.assertNotIn("DROP", privileges)
        self.assertNotIn("GRANT OPTION", privileges)

    def test_composite_manifest_binds_both_digests_and_sorted_bytes(self):
        manifest = runtime.manifest_for(
            {"z.php": b"z", "a.php": b"a"}, source_commit=upstream_pins.RECOVERY_CANDIDATE[0],
            bpr_sha256=upstream_pins.RECOVERY_CANDIDATE[1],
            auxiliary_sha256=upstream_pins.AUXILIARY_MANIFEST_SHA256)
        self.assertEqual(manifest["bpr_artifact_sha256"], drill.ARTIFACT)
        self.assertEqual(manifest["auxiliary_manifest_sha256"], drill.AUX)
        self.assertEqual([item["path"] for item in manifest["files"]], ["a.php", "z.php"])
        self.assertEqual([item["bytes"] for item in manifest["files"]], [1, 1])
        self.assertEqual(upstream_pins.RECOVERY_CANDIDATE[0], drill.COMMIT)

    def test_rollback_mount_contract_uses_exact_volume_and_readonly_sources(self):
        def layout(release):
            return {"Mounts": [
                {"Destination": "/var/www/html", "Name": drill.WP_VOLUME},
                *[{"Destination": "/var/www/html/" + relative,
                   "Source": str(release / relative), "Type": "bind", "RW": False}
                  for relative in ("wp-content/themes/bakata",
                                   "wp-content/plugins/bakata-core")]]}

        rollback.expected_mounts(layout(drill.RELEASE), drill.RELEASE)
        with self.assertRaises(ValueError):
            rollback.expected_mounts(layout(drill.BASE_RELEASE), drill.RELEASE)
        tampered = layout(drill.RELEASE)
        tampered["Mounts"][1]["RW"] = True
        with self.assertRaises(ValueError):
            rollback.expected_mounts(tampered, drill.RELEASE)
        self.assertEqual(rollback.STANDBY, drill.WP + "-rollback-standby")
        self.assertEqual(rollback.TRIAL, drill.WP + "-rollback-trial")

    def test_admin_probe_is_private_temporary_and_https_proxy_aware(self):
        self.assertTrue(admin.EMAIL.endswith("@example.invalid"))
        self.assertEqual(admin.SECRET.parent, drill.STATE)
        self.assertIn("X-Forwarded-Proto: https", admin.PROBE)
        self.assertIn("wp_delete_user", admin.REMOVE)
        self.assertIn("get_user_by('login'", admin.REMOVE)
        self.assertIn("wp_insert_user", admin.CREATE)

    def test_candidate_readiness_never_authorizes_or_claims_activation(self):
        checks = {key: True for key in
                  ("wp_isolated", "db_isolated", "internal_network",
                   "immutable_mounts", "candidate_receipt_present",
                   "tls_chain_present", "nginx_active", "broker_socket_active",
                   "backup_timer_active", "control_host_timer_active")}
        result = readiness.evaluate(checks)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["production_activated"])
        self.assertFalse(result["cutover_approved"])
        self.assertTrue(all(result["checks"].values()))
        self.assertFalse(readiness.evaluate({})["checks"]["tls_chain_present"])
        self.assertFalse(readiness.isolated({}, drill.NETWORK))

    def test_pki_bootstrap_is_candidate_private_and_source_pinned(self):
        self.assertEqual(pki.ROOT.parts[-3:], ("etc", "bakata", "credential-broker"))
        self.assertEqual(pki.PARENT, pki.ROOT.parent)
        self.assertEqual(pki.RECEIPT.parent, drill.STATE)
        self.assertEqual(len(pki.SOURCE_SHA), 64)
        self.assertEqual(pki.NAME, "bakata-credential-broker")

    def test_broker_install_uses_only_pinned_sources_and_inert_units(self):
        import hashlib
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        for name, digest in broker_install.FILES.items():
            normalized = (root / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(normalized).hexdigest(),
                             digest)
        self.assertEqual(broker_install.UNITS,
                         ("bakata-credential-broker.service",
                          "bakata-credential-broker.socket"))
        self.assertEqual(broker_install.RECEIPT.parent, drill.STATE)

    def test_candidate_writer_binding_is_disabled_tag_scoped_and_separate(self):
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        data = json.loads((root / "infra/research-worker/candidate-dropi-identity.json").read_text())
        self.assertEqual(data["writer_role"], broker.CANDIDATE_WRITER_ROLE)
        self.assertFalse(data["enabled"])
        self.assertFalse(data["identity_test_performed"])
        self.assertFalse(data["commercial_secret_write_allowed"])
        self.assertFalse(data["legacy_anchor_modified"])
        self.assertEqual(data["required_tag"], {"key": "environment", "value": "candidate"})
        self.assertEqual(data["secret_name"], broker.CANDIDATE_NAME)
        self.assertNotEqual(data["secret_name"], broker.NAME)
        self.assertEqual(set(data["actions"]), {"secretsmanager:DescribeSecret", "secretsmanager:PutSecretValue"})
        policy = json.loads((root / "infra/research-worker/candidate-dropi-writer-policy.json").read_text())
        self.assertEqual(len(policy["Statement"]), 1)
        statement = policy["Statement"][0]
        self.assertEqual(set(statement["Action"]), set(data["actions"]))
        self.assertEqual(statement["Effect"], "Allow")
        self.assertEqual(statement["Resource"], "arn:aws:secretsmanager:us-east-1:765761474007:secret:" + broker.CANDIDATE_NAME + "-??????")
        self.assertEqual(statement["Condition"], {"StringEquals": {"aws:ResourceTag/environment": "candidate"}})
        self.assertFalse(data["secret_provisioned"])
        self.assertFalse(data["role_policy_reconciled"])


if __name__ == "__main__":
    unittest.main()
