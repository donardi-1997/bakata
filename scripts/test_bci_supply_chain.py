import json
from pathlib import Path
import tempfile
import unittest

from security_supply_chain import image_refs, requirements, verify_sbom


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
