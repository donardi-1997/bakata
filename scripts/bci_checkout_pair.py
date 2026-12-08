"""Run both unmodified checkout variants concurrently on the isolated CI store."""
import os
import sys
import time
from uuid import uuid4

from bci_parallel_setup import run_pair


def commands(run_id):
    # Unique per-run report root, with independent positive/negative subdirs.
    # Force the known local fixture, never an inherited external target.
    common = ["env", "BAKATA_QA_BASE_URL=http://localhost:8080/",
              f"BAKATA_QA_RUN_ID={run_id}"]
    return [common + [f"BAKATA_QA_NEGATIVE={mode}", "node", "qa/checkout.mjs"]
            for mode in ("0", "1")]


def run():
    if (os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("BAKATA_CI_FIXTURES") != "1"
            or not os.environ.get("GITHUB_RUN_ID")
            or os.environ.get("GITHUB_JOB") not in ("browser_commerce", "serial_browser_commerce")
            or os.environ.get("COMPOSE_PROJECT_NAME") !=
            f"bci-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_JOB']}"):
        raise ValueError("Checkout pair requires the prepared isolated commerce fixture")
    started = time.monotonic()
    positive, negative = run_pair(commands(uuid4().hex))
    timing = (f"BCI_TIMING checkout_pair_seconds={time.monotonic()-started:.2f} "
              f"positive_seconds={positive[1]} negative_seconds={negative[1]} "
              f"positive_exit={positive[0]} negative_exit={negative[0]}")
    print(timing, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(timing + "\n")
    return int(bool(positive[0] or negative[0]))


if __name__ == "__main__":
    sys.exit(run())
