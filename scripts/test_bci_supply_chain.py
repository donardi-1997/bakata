import json
from pathlib import Path
import tempfile
import unittest

from security_supply_chain import (
    deployment_script_refs,
    image_refs,
    inventory,
    requirements,
    runtime_manifest_refs,
    task_definition_refs,
    validate_dynamic_compose,
    verify_sbom,
)

ROOT = Path(__file__).resolve().parents[1]


class SupplyChainTests(unittest.TestCase):
    def test_digest_inventory_normalizes_tags(self):
        digest = "a" * 64
        source = f"FROM wordpress:php8.3@sha256:{digest} AS core\nFROM wordpress@sha256:{digest}"
        self.assertEqual(image_refs("infra/worker.Dockerfile", source), {f"wordpress@sha256:{digest}"})

    def test_digest_pinned_build_args_resolve_from(self):
        cli = "a" * 64
        fpm = "b" * 64
        source = (
            f"ARG WORDPRESS_CLI_IMAGE=wordpress:cli-php8.3@sha256:{cli}\n"
            f"ARG WORDPRESS_FPM_IMAGE=wordpress@sha256:{fpm}\n"
            "FROM ${WORDPRESS_CLI_IMAGE} AS cli\n"
            "FROM ${WORDPRESS_FPM_IMAGE}\n"
        )
        self.assertEqual(
            image_refs("infra/worker.Dockerfile", source),
            {f"wordpress@sha256:{cli}", f"wordpress@sha256:{fpm}"},
        )
        with self.assertRaisesRegex(ValueError, "undefined image argument"):
            image_refs("infra/worker.Dockerfile", "FROM ${UNPINNED_IMAGE}\n")
        with self.assertRaisesRegex(ValueError, "unpinned"):
            image_refs("infra/worker.Dockerfile", "ARG BASE=wordpress:latest\nFROM ${BASE}\n")

    def test_unpinned_external_inputs_rejected(self):
        for path, source in [("Dockerfile", "FROM python:3.12"), ("compose.yaml", "  image: mariadb:11.4")]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                image_refs(path, source)

    def test_local_output_exclusion(self):
        self.assertEqual(image_refs("compose.yaml", "  image: bakata-bqi-qa-wp-cli:7.1.5"), set())

    def test_dynamic_compose_slots_are_allowlisted_and_complete(self):
        valid = "\n".join((
            "  image: ${BAKATA_CANDIDATE_MARIADB_IMAGE:?Set a verified candidate image}",
            "  image: ${BAKATA_CANDIDATE_WP_FPM_IMAGE:?Set a verified candidate image}",
            "  image: ${BAKATA_CANDIDATE_WP_CLI_IMAGE:?Set a verified candidate image}",
            "  image: ${BAKATA_CANDIDATE_NGINX_IMAGE:?Set a verified candidate image}",
        ))
        path = "infra/security-candidates/compose-root-fpm.override.yaml"
        self.assertEqual(image_refs(path, valid), set())
        validate_dynamic_compose(path, valid, ROOT)
        with self.assertRaisesRegex(ValueError, "unreviewed"):
            image_refs(path, valid.replace("BAKATA_CANDIDATE_WP_FPM_IMAGE", "UNREVIEWED_IMAGE"))
        with self.assertRaisesRegex(ValueError, "slots changed"):
            validate_dynamic_compose(path, valid.replace(
                "BAKATA_CANDIDATE_WP_FPM_IMAGE", "BAKATA_CANDIDATE_MARIADB_IMAGE"
            ), ROOT)

    def test_runtime_manifest_references_are_digest_pinned(self):
        digest = "a" * 64
        valid = json.dumps({
            "schema": 1,
            "images": {
                "wordpress": f"wordpress@sha256:{digest}",
                "db": f"ghcr.io/example/mariadb@sha256:{'b' * 64}",
            },
        })
        self.assertEqual(runtime_manifest_refs(valid), {
            f"wordpress@sha256:{digest}",
            f"ghcr.io/example/mariadb@sha256:{'b' * 64}",
        })
        with self.assertRaisesRegex(ValueError, "unpinned"):
            runtime_manifest_refs(valid.replace(f"wordpress@sha256:{digest}", "wordpress:latest"))
        with self.assertRaisesRegex(ValueError, "image set"):
            runtime_manifest_refs(json.dumps({
                "schema": 1,
                "images": {"wordpress": "wordpress@sha256:" + digest},
            }))

    def test_deployment_script_literals_fail_closed(self):
        good = "readonly WP_IMAGE='wordpress@sha256:" + "a" * 64 + "'\n"
        self.assertEqual(deployment_script_refs("scripts/bba-qa-deploy.sh", good),
                         {"wordpress@sha256:" + "a" * 64})
        with self.assertRaisesRegex(ValueError, "unpinned"):
            deployment_script_refs("scripts/bba-qa-deploy.sh", "readonly WP_IMAGE='wordpress:latest'\n")

    def test_ecs_task_image_requires_exact_repo_digest_template(self):
        template = {
            "Parameters": {
                "FixtureImageDigest": {
                    "Type": "String",
                    "Default": "",
                    "AllowedPattern": "^$|^sha256:[0-9a-f]{64}$",
                },
            },
            "Rules": {
                "DigestRequired": {
                    "Assertions": [{
                        "Assert": {
                            "Fn::Not": [{
                                "Fn::Equals": [{"Ref": "FixtureImageDigest"}, ""],
                            }],
                        },
                    }],
                },
            },
            "Resources": {
                "FixtureRepository": {"Type": "AWS::ECR::Repository"},
                "FixtureTask": {
                    "Type": "AWS::ECS::TaskDefinition",
                    "Condition": "FixtureEnabled",
                    "Properties": {
                        "ContainerDefinitions": [{
                            "Image": {
                                "Fn::Sub": "${FixtureRepository.RepositoryUri}@${FixtureImageDigest}",
                            },
                        }],
                    },
                },
            },
        }
        source = json.dumps(template)
        self.assertEqual(task_definition_refs("infra/research-aws/foundation.json", source), set())
        template["Resources"]["FixtureTask"]["Properties"]["ContainerDefinitions"][0]["Image"] = {
            "Fn::Sub": "${FixtureRepository.RepositoryUri}:latest",
        }
        with self.assertRaisesRegex(ValueError, "unreviewed dynamic image"):
            task_definition_refs("infra/research-aws/foundation.json", json.dumps(template))
        template = json.loads(source)
        template["Parameters"]["FixtureImageDigest"]["AllowedPattern"] = "^sha256:.*$"
        with self.assertRaisesRegex(ValueError, "not constrained and required"):
            task_definition_refs("infra/research-aws/foundation.json", json.dumps(template))

    def test_repository_inventory_covers_runtime_deployment_and_task_sources(self):
        result = inventory(ROOT)
        refs = {entry["image"] for entry in result["include"]}
        self.assertEqual(len(refs), 6)
        import json
        manifest = json.loads((ROOT / "docs/ci/required-step-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([entry["image"] for entry in result["include"]], manifest["security_inventory"])
        self.assertIn(
            "ghcr.io/dgcosenza/mariadb@sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7",
            refs,
        )
        self.assertIn(
            "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5",
            refs,
        )

    def test_requirements(self):
        pin = "Demo_Pkg==1.2.3 --hash=sha256:" + "b" * 64
        self.assertEqual(requirements(pin, True), {"demo-pkg": "1.2.3"})
        for source in ("demo>=1", "demo==1\nDemo==2", "demo==1", ""):
            with self.subTest(source=source), self.assertRaises(ValueError):
                requirements(source, True)

    def test_sbom_must_contain_every_declared_component(self):
        with tempfile.TemporaryDirectory() as tmp:
            req, bom = Path(tmp) / "requirements.txt", Path(tmp) / "sbom.json"
            req.write_text("demo==1.2\n", encoding="utf-8")
            bom.write_text(json.dumps({"bomFormat": "CycloneDX", "components": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_sbom(req, bom)
            bom.write_text(json.dumps({"bomFormat": "CycloneDX", "components": [
                {"name": "demo", "version": "1.2"}]}), encoding="utf-8")
            verify_sbom(req, bom)


if __name__ == "__main__":
    unittest.main()
