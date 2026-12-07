import copy
import unittest

import ecr_access_audit as a

SHA = "a" * 40


def env():
    return {"name": "ecr-release", "can_admins_bypass": False,
            "protection_rules": [{"type": "required_reviewers", "prevent_self_review": True,
                                  "reviewers": [{"type": "User", "reviewer": {"id": 1}}]}],
            "deployment_branch_policy": {"custom_branch_policies": True, "protected_branches": False}}


def pages():
    return [{"total_count": 1, "branch_policies": [{"name": a.BRANCH, "type": "branch"}]}]


def branch():
    return {"protected": True, "commit": {"sha": SHA}}


def protection():
    return {"required_pull_request_reviews": {"required_approving_review_count": 1, "dismiss_stale_reviews": True},
            "enforce_admins": {"enabled": True}, "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False}}


class AccessTests(unittest.TestCase):
    def test_exact_environment(self):
        self.assertEqual(a.check_environment("ecr-release", env(), pages()), [])

    def test_missing_protections(self):
        for field, value in (("can_admins_bypass", True), ("protection_rules", []),
                             ("deployment_branch_policy", None)):
            data = env()
            data[field] = value
            self.assertTrue(a.check_environment("ecr-release", data, pages()))

    def test_no_self_review(self):
        data = env()
        data["protection_rules"][0]["prevent_self_review"] = False
        self.assertTrue(a.check_environment("ecr-release", data, pages()))

    def test_exact_branch_only(self):
        for name, kind in (("release/*", "branch"), (a.BRANCH, "tag"), ("main", "branch")):
            self.assertTrue(a.check_environment("ecr-release", env(),
                            [{"total_count": 1, "branch_policies": [{"name": name, "type": kind}]}]))
        self.assertTrue(a.check_environment("ecr-release", env(), []))

    def test_branch_protection(self):
        self.assertEqual(a.check_branch(branch(), protection(), SHA), [])
        self.assertTrue(a.check_branch(branch(), protection(), "b"*40))
        for key in ("enforce_admins", "allow_force_pushes", "allow_deletions", "required_pull_request_reviews"):
            data = protection()
            del data[key]
            self.assertTrue(a.check_branch(branch(), data, SHA))

    def test_api_failure_is_blocked(self):
        def get(*args):
            raise ValueError("API unavailable")
        report = a.audit(SHA, a.SUBJECTS[0], get)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["publication_authorized"])

    def test_settings_pass_never_authorizes(self):
        def get(path, paginate):
            if path.endswith("/protection"):
                return protection()
            if "/branches/" in path:
                return branch()
            if paginate:
                return pages()
            if "/environments/" in path:
                return {**env(), "name": path.split("/")[-1]}
            if path.endswith("/sub"):
                return {"use_default": True, "use_immutable_subject": True}
            return {"full_name": a.REPO, "id": a.REPO_ID, "owner": {"id": a.OWNER_ID}}
        report = a.audit(SHA, a.SUBJECTS[0], get)
        self.assertEqual(report["status"], "settings-verified-not-authorization")
        self.assertTrue(report["live_subject_observation_required"])
        self.assertFalse(report["deployment_authorized"])
        self.assertEqual(a.audit(SHA, a.SUBJECTS[1], get)["status"], "blocked")

    def test_wildcard_subject_rejected(self):
        with self.assertRaises(ValueError):
            a.audit(SHA, "repo:*")


if __name__ == "__main__":
    unittest.main()
