"""Concurrent, joined preparation of isolated Store and locked npm/Chromium."""
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor


def run_pair(commands):
    """Wait for both commands, preserving nonzero results and timing each."""
    def run(command):
        started = time.monotonic()
        result = subprocess.run(command, check=False)
        return result.returncode, round(time.monotonic() - started, 2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, command) for command in commands]
        return [future.result() for future in futures]


def main():
    if (len(sys.argv) != 2 or sys.argv[1] not in ("", "true", "false")
            or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or not os.environ.get("GITHUB_RUN_ID")
            or not os.environ.get("GITHUB_JOB")
            or os.environ.get("COMPOSE_PROJECT_NAME") !=
            f"bci-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_JOB']}"):
        raise SystemExit("Parallel setup requires a prepared isolated CI store")
    started = time.monotonic()
    chromium, store = run_pair([
        ["bash", "scripts/bci-browser-runtime.sh", sys.argv[1]],
        ["bash", "scripts/bootstrap.sh", "--ci-isolated-browser"],
    ])
    timing = (f"BCI_TIMING parallel_setup_seconds={time.monotonic()-started:.2f} "
              f"browser_runtime_seconds={chromium[1]} bootstrap_seconds={store[1]} "
              f"chromium_exit={chromium[0]} bootstrap_exit={store[0]}")
    print(timing, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(timing + "\n")
    if chromium[0] or store[0]:
        raise SystemExit(1)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("store_ready=true\n")


if __name__ == "__main__":
    main()
