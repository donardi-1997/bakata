"""Bounded public-image prefetch for disposable hosted CI only."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"(?:mariadb|wordpress|php)@sha256:[0-9a-f]{64}")
TRANSIENT = (
    "client.timeout exceeded", "context deadline exceeded",
    "i/o timeout", "tls handshake timeout", "connection reset by peer",
    "temporary failure in name resolution", "500 internal server error",
    "502 bad gateway", "503 service unavailable", "504 gateway timeout",
)
DENIAL = ("unauthorized", "denied", "403 forbidden", "401 unauthorized",
          "429 too many requests", "manifest unknown", "digest mismatch",
          "no matching manifest", "not found")


def store_images(text):
    refs = re.findall(r"^\s+image:\s+(\S+)\s*$", text, re.M)
    if (len(refs) != 3 or len(set(refs)) != 3
            or sorted(x.split("@")[0] for x in refs) != ["mariadb", "wordpress", "wordpress"]
            or any(not PIN.fullmatch(x) for x in refs)):
        raise ValueError("store image pins changed; review prefetch contract")
    return refs


def hosted(env):
    return (env.get("GITHUB_ACTIONS") == "true"
            and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("RUNNER_OS") == "Linux"
            and env.get("RUNNER_ARCH") == "X64")


def retryable(message):
    value = message.lower()
    return not any(x in value for x in DENIAL) and any(x in value for x in TRANSIENT)


def inspect(ref, run):
    result = run(["docker", "image", "inspect", "--format",
                  "{{.Os}}/{{.Architecture}}", ref],
                 capture_output=True, text=True, timeout=15)
    if result.returncode == 0:
        if result.stdout.strip() != "linux/amd64":
            raise RuntimeError("pinned image platform mismatch")
        return True
    return False


def prefetch(ref, run=subprocess.run, sleep=time.sleep):
    if not PIN.fullmatch(ref):
        raise ValueError("image must be an approved public digest pin")
    if inspect(ref, run):
        print("BCI_IMAGE local " + ref, flush=True)
        return
    for attempt in range(1, 4):
        try:
            result = run(["docker", "pull", "--platform", "linux/amd64", ref],
                         capture_output=True, text=True, timeout=90)
            if result.returncode == 0:
                if not inspect(ref, run):
                    raise RuntimeError("digest not available after successful pull")
                print("BCI_IMAGE verified " + ref, flush=True)
                return
            transient = retryable(result.stderr + "\n" + result.stdout)
        except subprocess.TimeoutExpired:
            transient = True
        if not transient or attempt == 3:
            raise RuntimeError("pinned image pull failed: " + ref +
                               (" (transient attempts exhausted)" if transient else " (non-retryable)"))
        print(f"BCI_IMAGE transient attempt={attempt} {ref}", flush=True)
        sleep((2, 5)[attempt - 1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", action="store_true")
    parser.add_argument("image", nargs="?")
    args = parser.parse_args()
    if args.store == bool(args.image) or not hosted(os.environ):
        parser.error("exactly one scope on GitHub-hosted Linux/X64 required")
    try:
        refs = store_images((ROOT / "compose.yaml").read_text()) if args.store else [args.image]
        for ref in refs:
            prefetch(ref)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print("BCI_IMAGE refused: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
