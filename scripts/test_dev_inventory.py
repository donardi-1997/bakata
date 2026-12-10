import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import dev_inventory


def result(stdout="", returncode=0, stderr=""):
    return {"command": [], "returncode": returncode, "stdout": stdout, "stderr": stderr}


class HumanSizeTest(unittest.TestCase):
    def test_decimal_and_binary_units(self):
        self.assertEqual(dev_inventory.human_size_to_bytes("8.54GB"), 8_540_000_000)
        self.assertEqual(dev_inventory.human_size_to_bytes("331.2MB"), 331_200_000)
        self.assertEqual(dev_inventory.human_size_to_bytes("1.5GiB"), 1_610_612_736)
        self.assertEqual(dev_inventory.human_size_to_bytes("0B"), 0)
        self.assertEqual(dev_inventory.human_size_to_bytes("not-a-size"), 0)


class DockerSpaceTest(unittest.TestCase):
    ROWS = [
        {"Active": "4", "Reclaimable": "8.54GB (57%)", "Size": "14.93GB",
         "TotalCount": "51", "Type": "Images"},
        {"Active": "0", "Reclaimable": "2.407GB", "Size": "10.32GB",
         "TotalCount": "257", "Type": "Build Cache"},
    ]

    def test_parses_docker_df_rows(self):
        report = dev_inventory.parse_docker_df(self.ROWS)
        self.assertEqual(report["Images"]["reclaimable_bytes"], 8_540_000_000)
        self.assertEqual(report["Build Cache"]["total_count"], "257")
        self.assertEqual(dev_inventory.parse_docker_df([{"Type": 1}, "bad"]), {})

    def test_docker_space_handles_a_failed_command(self):
        self.assertEqual(dev_inventory.docker_space(lambda command, timeout=0: result(returncode=1)), {})


class SandboxProjectTest(unittest.TestCase):
    def test_parses_only_sandbox_projects(self):
        self.assertEqual(dev_inventory.sandbox_project("bakata-sbx-55319b-control"),
                         {"instance": "55319b", "environment": "control"})
        self.assertIsNone(dev_inventory.sandbox_project("bakata-rc"))
        self.assertIsNone(dev_inventory.sandbox_project("bakata-sbx-55319b-qa"))

    def test_marks_unknown_instances_as_orphaned(self):
        worktrees = [{"instance": "aaaa11"}]
        projects = {
            "bakata-sbx-aaaa11-control": {
                "containers": [{"name": "a", "state": "running"}], "volumes": ["v1", "v2"]},
            "bakata-sbx-bbbb22-prod": {
                "containers": [{"name": "b", "state": "exited"}], "volumes": []},
            "unrelated": {"containers": [], "volumes": []},
        }
        rows = dev_inventory.sandbox_rows(worktrees, projects)
        self.assertEqual(len(rows), 2)
        by_project = {row["project"]: row for row in rows}
        self.assertFalse(by_project["bakata-sbx-aaaa11-control"]["orphaned"])
        self.assertEqual(by_project["bakata-sbx-aaaa11-control"]["running"], 1)
        self.assertEqual(by_project["bakata-sbx-aaaa11-control"]["volumes"], 2)
        self.assertTrue(by_project["bakata-sbx-bbbb22-prod"]["orphaned"])


class DockerPlanTest(unittest.TestCase):
    def test_plans_only_orphaned_projects_and_never_executes(self):
        rows = [
            {"project": "bakata-sbx-aaaa11-control", "instance": "aaaa11",
             "environment": "control", "orphaned": False, "running": 0,
             "containers": 0, "volumes": 2},
            {"project": "bakata-sbx-bbbb22-prod", "instance": "bbbb22",
             "environment": "prod", "orphaned": True, "running": 0,
             "containers": 0, "volumes": 2},
            {"project": "bakata-sbx-cccc33-control", "instance": "cccc33",
             "environment": "control", "orphaned": True, "running": 1,
             "containers": 1, "volumes": 0},
        ]
        plan = {row["project"]: row for row in dev_inventory.docker_plan(rows)}
        self.assertIsNone(plan["bakata-sbx-aaaa11-control"]["action"])
        self.assertIn("down --volumes", plan["bakata-sbx-bbbb22-prod"]["action"])
        self.assertTrue(plan["bakata-sbx-cccc33-control"]["action"].startswith("inspect"))


class BranchInventoryTest(unittest.TestCase):
    def test_classifies_merged_gone_and_stale_branches(self):
        now = 1_800_000_000
        refs = (
            f"main|{'a' * 40}|{now - 10 * 86400}|\n"
            f"old|{'b' * 40}|{now - 200 * 86400}|[gone]\n"
            f"fresh|{'c' * 40}|{now - 2 * 86400}|\n"
        )
        merged = "main\nold\n"

        def runner(command, timeout=0):
            if command[:2] == ["git", "for-each-ref"]:
                return result(refs)
            if command[:2] == ["git", "branch"]:
                return result(merged)
            raise AssertionError(command)

        rows = {row["branch"]: row for row in
                dev_inventory.branch_rows(runner=runner, stale_days=90, now=now)}
        self.assertEqual(rows["main"]["status"], ["merged"])
        self.assertEqual(rows["old"]["status"], ["merged", "upstream-gone", "stale"])
        self.assertEqual(rows["fresh"]["status"], ["active"])
        self.assertEqual(rows["old"]["age_days"], 200)


class GitLockTest(unittest.TestCase):
    def test_detects_stale_and_fresh_locks_without_deleting(self):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary) / "agent"
            (worktree / ".git").mkdir(parents=True)
            stale = worktree / ".git" / "index.lock"
            stale.write_text("stale", encoding="utf-8")
            old = time.time() - 3600
            os.utime(stale, (old, old))
            fresh = worktree / ".git" / "HEAD.lock"
            fresh.write_text("fresh", encoding="utf-8")
            rows = {Path(row["path"]).name: row for row in
                    dev_inventory.git_lock_rows([{"path": str(worktree)}])}
            self.assertTrue(rows["index.lock"]["stale"])
            self.assertFalse(rows["HEAD.lock"]["stale"])
            self.assertTrue(stale.exists())
            self.assertTrue(fresh.exists())

    def test_resolves_a_linked_worktree_gitdir_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary) / "agent"
            gitdir = Path(temporary) / "repo" / ".git" / "worktrees" / "agent"
            gitdir.mkdir(parents=True)
            worktree.mkdir()
            (worktree / ".git").write_text(f"gitdir: {gitdir.as_posix()}\n", encoding="utf-8")
            self.assertEqual(dev_inventory.git_dir(worktree), gitdir)


class WorktreeRowsTest(unittest.TestCase):
    def test_reads_branch_dirty_state_and_sandboxes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first, second = root / "one", root / "two"
            first.mkdir()
            (second / ".sandbox" / "control").mkdir(parents=True)
            (second / ".sandbox" / "control" / ".env").write_text("A=1\n", encoding="utf-8")
            porcelain = (
                f"worktree {first.as_posix()}\nHEAD {'a' * 40}\nbranch refs/heads/main\n\n"
                f"worktree {second.as_posix()}\nHEAD {'b' * 40}\ndetached\nlocked by agent\n\n"
            )

            def runner(command, timeout=0, cwd=None):
                if command[:3] == ["git", "worktree", "list"]:
                    return result(porcelain)
                if "status" in command and command[-1] == "--porcelain":
                    return result(" M changed.php\n?? new.py\n")
                raise AssertionError(command)

            rows = dev_inventory.worktree_rows(root=root, runner=runner)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["branch"], "main")
            self.assertEqual(rows[0]["dirty"], 2)
            self.assertEqual(rows[1]["branch"], "detached")
            self.assertTrue(rows[1]["locked"])
            self.assertEqual(rows[1]["sandboxes"], ["control"])
            self.assertNotEqual(rows[0]["instance"], rows[1]["instance"])


class CleanupTargetsTest(unittest.TestCase):
    ROWS = [
        {"project": "bakata-sbx-aaaa11-control", "orphaned": True, "running": 0},
        {"project": "bakata-sbx-bbbb22-prod", "orphaned": True, "running": 1},
        {"project": "bakata-sbx-cccc33-control", "orphaned": False, "running": 0},
    ]

    def test_accepts_only_stopped_orphans_by_default(self):
        targets, refused = dev_inventory.cleanup_targets(
            self.ROWS, [row["project"] for row in self.ROWS] + ["bakata-sbx-missing"])
        self.assertEqual([row["project"] for row in targets],
                         ["bakata-sbx-aaaa11-control"])
        reasons = {row["project"]: row["reason"] for row in refused}
        self.assertIn("running", reasons["bakata-sbx-bbbb22-prod"])
        self.assertIn("existing worktree", reasons["bakata-sbx-cccc33-control"])
        self.assertIn("unknown", reasons["bakata-sbx-missing"])

    def test_allow_owned_permits_an_explicitly_named_project(self):
        targets, refused = dev_inventory.cleanup_targets(
            self.ROWS, ["bakata-sbx-cccc33-control"], allow_owned=True)
        self.assertEqual(len(targets), 1)
        self.assertEqual(refused, [])

    def test_cleanup_targets_exactly_one_compose_project(self):
        calls = []

        def runner(command, timeout=0):
            calls.append(command)
            return {"returncode": 0, "stdout": "removed", "stderr": ""}

        result = dev_inventory.docker_cleanup("bakata-sbx-aaaa11-control", runner)
        self.assertEqual(calls, [["docker", "compose", "-p",
                                  "bakata-sbx-aaaa11-control", "down", "--volumes"]])
        self.assertEqual(result["returncode"], 0)
        self.assertNotIn("prune", " ".join(calls[0]))


if __name__ == "__main__":
    unittest.main()
