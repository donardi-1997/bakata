"""Offline tests: no registry traffic, workload retries or real Docker."""
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, call
import bci_image_pull as p

REF = "php@sha256:" + "a" * 64


def result(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class ImagePullTests(unittest.TestCase):
    def test_hosted_boundary(self):
        e = dict(GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted",
                 RUNNER_OS="Linux", RUNNER_ARCH="X64")
        self.assertTrue(p.hosted(e))
        for key in e:
            self.assertFalse(p.hosted({**e, key: "other"}))

    def test_store_pins(self):
        source = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()
        self.assertEqual(len(p.store_images(source)), 3)
        with self.assertRaises(ValueError):
            p.store_images(source.replace("mariadb@sha256:", "mariadb:latest # "))

    def test_local_hit_does_not_pull(self):
        run = Mock(return_value=result(stdout="linux/amd64\n"))
        p.prefetch(REF, run, Mock())
        self.assertEqual(run.call_count, 1)

    def test_transient_then_success(self):
        run = Mock(side_effect=[result(1), result(1, stderr="context deadline exceeded"),
                                result(), result(stdout="linux/amd64\n")])
        sleep = Mock()
        p.prefetch(REF, run, sleep)
        sleep.assert_called_once_with(2)
        self.assertEqual(run.call_args_list[1].args[0],
                         ["docker", "pull", "--platform", "linux/amd64", REF])
        self.assertEqual(run.call_args_list[2].args[0], run.call_args_list[1].args[0])

    def test_bounded_failure(self):
        run = Mock(side_effect=[result(1)] + [result(1, stderr="500 Internal Server Error")] * 3)
        sleep = Mock()
        with self.assertRaisesRegex(RuntimeError, "attempts exhausted"):
            p.prefetch(REF, run, sleep)
        self.assertEqual(run.call_count, 4)
        self.assertEqual(sleep.call_args_list, [call(2), call(5)])

    def test_permanent_denials_not_retried(self):
        for message in ("403 Forbidden", "unauthorized", "manifest unknown",
                        "429 Too Many Requests", "digest mismatch", "unexpected error"):
            run = Mock(side_effect=[result(1), result(1, stderr=message)])
            sleep = Mock()
            with self.assertRaisesRegex(RuntimeError, "non-retryable"):
                p.prefetch(REF, run, sleep)
            self.assertEqual(run.call_count, 2)
            sleep.assert_not_called()

    def test_invalid_ref_or_platform_fails_closed(self):
        run = Mock()
        with self.assertRaises(ValueError):
            p.prefetch("php:latest", run)
        run.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "platform"):
            p.prefetch(REF, Mock(return_value=result(stdout="linux/arm64\n")))

    def test_timeout_retries_and_post_pull_check(self):
        run = Mock(side_effect=[result(1), subprocess.TimeoutExpired([], 90), result(), result(1)])
        sleep = Mock()
        with self.assertRaisesRegex(RuntimeError, "not available"):
            p.prefetch(REF, run, sleep)
        sleep.assert_called_once_with(2)
