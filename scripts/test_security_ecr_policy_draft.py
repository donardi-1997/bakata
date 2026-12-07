import unittest

from security_ecr_policy_draft import ENVIRONMENT, PULL, PUSH, SUBJECTS, TARGETS, policy


class EcrPolicyDraftTests(unittest.TestCase):
    def test_exact_targets_and_scope(self):
        draft = policy("123456789012", SUBJECTS[1])
        self.assertEqual(len(draft["repositories"]), 13)
        self.assertEqual({r["target"] for r in draft["repositories"]}, set(TARGETS))
        self.assertFalse(draft["publication_authorized"])
        self.assertFalse(draft["deployment_authorized"])
        for key, actions in (("publisher_permissions", PULL + PUSH), ("verifier_permissions", PULL)):
            auth, scoped = draft[key]["Statement"]
            self.assertEqual(auth["Action"], ["ecr:GetAuthorizationToken"])
            self.assertEqual(auth["Resource"], "*")
            self.assertEqual(set(scoped["Action"]), set(actions))
            self.assertEqual(set(scoped["Resource"]), {r["arn"] for r in draft["repositories"]})
            self.assertTrue(all("*" not in arn for arn in scoped["Resource"]))
        self.assertTrue(all(r["imageTagMutability"] == "IMMUTABLE" and r["scanOnPush"] for r in draft["repositories"]))

    def test_exact_subject_and_audience(self):
        for subject in SUBJECTS:
            statement = policy("123456789012", subject)["publisher_trust"]["Statement"][0]
            self.assertEqual(statement["Action"], "sts:AssumeRoleWithWebIdentity")
            self.assertEqual(statement["Condition"], {"StringEquals": {
                "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                "token.actions.githubusercontent.com:sub": subject}})
            self.assertTrue(subject.endswith(":environment:" + ENVIRONMENT))

    def test_reject_untrusted_inputs(self):
        for account in ("*", "123", "123456789012:role/admin", "12345678901a"):
            with self.assertRaises(ValueError):
                policy(account, SUBJECTS[0])
        for subject in ("*", "repo:donardi-1997/bakata:*", "repo:donardi-1997/bakata:pull_request",
                        "repo:donardi-1997/bakata:ref:refs/heads/openCode", "repo:other/bakata:environment:supply-chain-publish"):
            with self.assertRaises(ValueError):
                policy("123456789012", subject)


if __name__ == "__main__":
    unittest.main()
