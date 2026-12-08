import copy
import hashlib
import json
import unittest

import ecr_candidate_publish as p


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.repository = "bakata/runtime/intelligence"
        self.image_id = "sha256:" + "a"*64
        self.tag = "candidate-" + "b"*40 + "-123-1"
        media = "application/vnd.oci.image.manifest.v1+json"
        manifest = json.dumps({"schemaVersion": 2, "mediaType": media,
                               "config": {"digest": self.image_id},
                               "layers": [{"digest": "sha256:"+"c"*64}]})
        self.digest = "sha256:" + hashlib.sha256(manifest.encode()).hexdigest()
        self.response = {"images": [{"registryId": p.ACCOUNT, "repositoryName": self.repository,
                                     "imageId": {"imageTag": self.tag, "imageDigest": self.digest},
                                     "imageManifest": manifest, "imageManifestMediaType": media}], "failures": []}

    def test_tag_and_digest_lookup(self):
        for selector in ({"imageTag": self.tag}, {"imageDigest": self.digest}):
            self.assertEqual(p.manifest_digest(self.response, self.repository, selector, self.image_id), self.digest)

    def test_missing_tag_can_be_published(self):
        response = {"images": [], "failures": [{"imageId": {"imageTag": self.tag}, "failureCode": "ImageNotFound"}]}
        self.assertIsNone(p.manifest_digest(response, self.repository, {"imageTag": self.tag}, self.image_id))

    def test_missing_digest_is_error(self):
        response = {"images": [], "failures": [{"imageId": {"imageDigest": self.digest}, "failureCode": "ImageNotFound"}]}
        with self.assertRaises(ValueError):
            p.manifest_digest(response, self.repository, {"imageDigest": self.digest}, self.image_id)

    def test_denied_lookup_cannot_be_treated_as_missing(self):
        response = {"images": [], "failures": [{"imageId": {"imageTag": self.tag}, "failureCode": "AccessDenied"}]}
        with self.assertRaises(ValueError):
            p.manifest_digest(response, self.repository, {"imageTag": self.tag}, self.image_id)

    def test_manifest_tampering(self):
        response = copy.deepcopy(self.response)
        response["images"][0]["imageManifest"] += " "
        with self.assertRaises(ValueError):
            p.manifest_digest(response, self.repository, {"imageTag": self.tag}, self.image_id)

    def test_wrong_config_and_repo_and_tag(self):
        for repository, selector, config in (
            ("bakata/runtime/proxy", {"imageTag": self.tag}, self.image_id),
            (self.repository, {"imageTag": "other"}, self.image_id),
            (self.repository, {"imageTag": self.tag}, "sha256:"+"d"*64),
        ):
            with self.subTest(repository=repository, selector=selector, config=config), self.assertRaises(ValueError):
                p.manifest_digest(self.response, repository, selector, config)

    def test_candidate_tag(self):
        self.assertEqual(p.candidate_tag({"source_commit": "b"*40, "run_id": "123", "run_attempt": "1"}), self.tag)

    def test_invalid_tag_inputs(self):
        for commit, run, attempt in (("main", "123", "1"), ("b"*40, "0", "1"), ("b"*40, "123", "1; echo nope")):
            with self.assertRaises(ValueError):
                p.candidate_tag({"source_commit": commit, "run_id": run, "run_attempt": attempt})


if __name__ == "__main__":
    unittest.main()
