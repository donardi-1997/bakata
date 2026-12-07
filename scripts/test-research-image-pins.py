"""Offline guard: research images use digest-pinned bases and hash-locked pip installs.

This proves the *inputs* are immutable references; it does not prove the referenced
artifacts were reviewed, scanned or that a rebuild is bit-for-bit identical.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
IMAGES = [
    "infra/research-aws/proxy.Dockerfile",
    "infra/research-aws/proxy-aws.Dockerfile",
    "infra/research-aws/coordinator.Dockerfile",
    "infra/research-worker/Dockerfile",
    "infra/research-worker/live.Dockerfile",
    "infra/research-aws/live-proxy.Dockerfile",
    "services/intelligence/Dockerfile",
]
LOCK = "infra/research-aws/coordinator-requirements.lock"
FROM = re.compile(r"^\s*FROM\s+(\S+)", re.I | re.M)
PINNED = re.compile(r"^[a-z0-9./_-]+(:[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
ARG = re.compile(r"^\s*ARG\s+([A-Za-z_][A-Za-z0-9_]*)=([^\s#]+)\s*$")
ARG_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
LOCK_LINE = re.compile(r"^[a-z0-9][a-z0-9._-]*==[A-Za-z0-9.+!_-]+ --hash=sha256:[0-9a-f]{64}$")


def violations(dockerfile_text):
    found = []
    args = {}
    for line in dockerfile_text.splitlines():
        match = ARG.fullmatch(line)
        if match:
            name, value = match.groups()
            if name in args:
                found.append("duplicate image build argument " + name)
            else:
                args[name] = value
    stages = set(re.findall(r"^\s*FROM\s+\S+\s+AS\s+(\S+)", dockerfile_text, re.I | re.M))
    for ref in FROM.findall(dockerfile_text):
        if ref in stages:
            continue
        variable = ARG_REF.fullmatch(ref)
        if variable:
            name = variable[1]
            if name not in args:
                found.append("undefined image build argument " + name)
            elif not PINNED.fullmatch(args[name]):
                found.append("unpinned base " + ref)
        elif not PINNED.fullmatch(ref):
            found.append("unpinned base " + ref)
    for line in re.findall(r"^\s*RUN\s+.*$", dockerfile_text, re.M):
        if re.search(r"\bpip3?\s+install\b", line):
            for flag in ("--require-hashes", "--no-deps", "--only-binary=:all:", "-r "):
                if flag not in line:
                    found.append("pip install without " + flag.strip())
        if re.search(r"\b(apt-get|apk)\s+(install|add)\b", line):
            found.append("unpinned OS package install")
    return found


class ImagePinTests(unittest.TestCase):
    def test_research_images_are_pinned(self):
        for rel in IMAGES:
            with self.subTest(rel):
                self.assertEqual(violations((ROOT / rel).read_text()), [])

    def test_lock_is_fully_hashed_and_unique(self):
        lines = [l for l in (ROOT / LOCK).read_text().splitlines() if l and not l.startswith("#")]
        self.assertTrue(lines)
        names = [l.split("==")[0] for l in lines]
        self.assertEqual(len(names), len(set(names)))
        for line in lines:
            self.assertRegex(line, LOCK_LINE)
        self.assertIn("boto3", names)

    def test_guard_rejects_unsafe_mutations(self):
        digest = "@sha256:" + "a" * 64
        bad = {
            "FROM python:3.12-slim\n": "unpinned base",
            "FROM python:latest" + "\n": "unpinned base",
            "FROM python:3.12-slim" + digest + "\nRUN pip install boto3\n": "pip install without",
            "FROM python:3.12-slim" + digest + "\nRUN pip install --require-hashes -r x\n": "--no-deps",
            "FROM debian" + digest + "\nRUN apt-get install -y curl\n": "OS package",
            "ARG BASE=python:latest\nFROM ${BASE}\n": "unpinned base",
            "FROM ${UNDEFINED_IMAGE}\n": "undefined image build argument",
            "ARG BASE=python:3.12" + digest + "\nARG BASE=python:3.12" + digest + "\nFROM ${BASE}\n": "duplicate image build argument",
        }
        for text, expected in bad.items():
            with self.subTest(text):
                self.assertTrue(any(expected in v for v in violations(text)), violations(text))
        ok = "FROM a/b:1" + digest + " AS core\nFROM core\n"
        self.assertEqual(violations(ok), [])

    def test_digest_pinned_image_arguments_are_accepted(self):
        digest = "@sha256:" + "a" * 64
        text = (
            "ARG WORDPRESS_FPM_IMAGE=wordpress:php8.3-apache" + digest + "\n"
            "ARG WORDPRESS_CLI_IMAGE=wordpress:cli-php8.3" + digest + "\n"
            "FROM ${WORDPRESS_FPM_IMAGE} AS core\n"
            "FROM ${WORDPRESS_CLI_IMAGE}\n"
            "COPY --from=core /source /target\n"
        )
        self.assertEqual(violations(text), [])


if __name__ == "__main__":
    unittest.main()
