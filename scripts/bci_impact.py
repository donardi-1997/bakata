#!/usr/bin/env python3
"""Conservative affected-suite planner; never controls the required full-CI gate."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

SUITES = (
    "offline_contracts", "backup_restore", "intelligence_runtime", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce", "browser_product_account",
)
SHA = re.compile(r"[0-9a-f]{40}")
MAX_PATHS = 10000
BCI_SCRIPTS = {
    "scripts/bci_metrics.py", "scripts/test_bci_metrics.py",
    "scripts/bci_dependencies.py", "scripts/test_bci_dependencies.py",
    "scripts/bci_impact.py", "scripts/test_bci_impact.py",
    "scripts/bci_parallel.py", "scripts/test_bci_parallel.py",
    "scripts/bci_gate.py", "scripts/test_bci_gate.py",
}


def all_plan(reason, count=None):
    return {"mode": "full", "reason": reason, "changed_count": count,
            "modules": ["shared"], "suites": list(SUITES), "qa_dependencies": True}


def valid_path(path):
    return (isinstance(path, str) and bool(path) and not path.startswith("/")
            and "\\" not in path and not any(ord(c) < 32 or ord(c) == 127 for c in path)
            and all(part not in ("", ".", "..") for part in path.split("/")))


def select(paths):
    if not isinstance(paths, (tuple, list)) or not paths or len(paths) > MAX_PATHS:
        return all_plan("empty_or_oversize")
    if any(not valid_path(path) for path in paths):
        return all_plan("invalid_path")
    chosen = set()
    modules = set()
    for path in paths:
        if (path.startswith(".github/") or path.startswith("infra/")
                or path.startswith("scripts/") or path.startswith("services/")
                or path.startswith("wp-content/plugins/") or path.startswith("docs/ci/")
                or path in BCI_SCRIPTS
                or path in {"compose.yaml", "Dockerfile", "AGENTS.md"}):
            return all_plan("shared_ci_security_or_infrastructure", len(paths))
        if path == "README.md" or (path.startswith("docs/") and PurePosixPath(path).suffix == ".md"):
            modules.add("documentation")
            chosen.add("offline_contracts")
        elif path.startswith("wp-content/themes/bakata/"):
            modules.add("theme")
            chosen.update({"offline_contracts", "browser_catalog", "browser_commerce", "browser_product_account"})
        elif path in {"qa/package.json", "qa/package-lock.json"}:
            return all_plan("browser_dependency_change", len(paths))
        elif path.startswith("qa/"):
            modules.add("browser")
            if path == "qa/intelligence-admin.mjs":
                chosen.update({"offline_contracts", "browser_admin"})
            elif path in {"qa/homepage.mjs", "qa/performance-seo.mjs",
                          "qa/analytics-privacy.mjs", "qa/dropify-visible-export.mjs"}:
                chosen.update({"offline_contracts", "browser_catalog"})
            elif path in {"qa/shop.mjs", "qa/product.mjs", "qa/cart.mjs",
                          "qa/checkout.mjs", "qa/checkout-accessibility.mjs", "qa/account.mjs", "qa/funnel-e2e.mjs"}:
                chosen.update({"offline_contracts", "browser_commerce", "browser_product_account"})
            else:
                return all_plan("unknown_browser_dependency", len(paths))
        else:
            return all_plan("shared_or_unknown", len(paths))
    return {"mode": "affected", "reason": "classified_paths",
            "changed_count": len(paths), "modules": sorted(modules),
            "suites": [suite for suite in SUITES if suite in chosen],
            "qa_dependencies": False}


def git_paths(base, head, cwd):
    if not isinstance(base, str) or not isinstance(head, str) or not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("invalid commit reference")
    # Disable rename detection so a moved file contributes both old and new paths.
    result = subprocess.run(
        ["git", "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
         base + "..." + head, "--"], cwd=cwd, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
    )
    if len(result.stdout) > 4 * 1024 * 1024:
        raise ValueError("diff too large")
    raw = result.stdout.decode("utf-8", errors="strict")
    if raw and not raw.endswith("\0"):
        raise ValueError("malformed git diff")
    return raw[:-1].split("\0") if raw else []


def plan_event(event, payload, cwd):
    if event != "pull_request":
        return all_plan("non_pr_event")
    try:
        pr = payload["pull_request"]
        return select(git_paths(pr["base"]["sha"], pr["head"]["sha"], cwd))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return all_plan("diff_unavailable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch"))
    parser.add_argument("--event-file", type=Path)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--paths", nargs="*")
    args = parser.parse_args()
    if args.paths is not None:
        result = select(args.paths)
    else:
        try:
            event_file = args.event_file or Path(os.environ["GITHUB_EVENT_PATH"])
            payload = json.loads(event_file.read_text(encoding="utf-8"))
            result = plan_event(args.event, payload, args.repo)
        except (KeyError, OSError, ValueError, TypeError):
            result = all_plan("event_unavailable")
    rendered = json.dumps(result, indent=2, sort_keys=True)
    print(rendered)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write("qa_dependencies=" + str(result["qa_dependencies"]).lower() + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("### BCI affected-suite plan — advisory only\n\n```json\n" + rendered + "\n```\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
