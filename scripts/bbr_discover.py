"""Bounded BBR discovery and import. No model invocation or daemon."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import bab
import bbr
import bbr_fs
import bbr_github
import bbr_identity


def stopped(root):
    return (root / "bbr.stop").exists()


def discover(root, *, apply=False, get=bbr_github._get):
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    policy = bbr_identity.load_policy(root)
    bbr_identity.authenticate(policy, get=get)
    endpoint = "repos/" + policy["repository"]
    repo = get(endpoint)
    if (not isinstance(repo, dict) or repo.get("id") != policy["repository_id"]
            or repo.get("private") is not True
            or repo.get("full_name") != policy["repository"]):
        raise ValueError("repository mismatch")
    results = []
    if stopped(root):
        return {"status": "stopped", "results": results}
    # Bounded scan: fail closed on overflow instead of silently starving older issues.
    issues = get(endpoint + "/issues?state=open&sort=created&direction=asc&per_page=100")
    if not isinstance(issues, list) or len(issues) >= 100:
        raise ValueError("issue scan overflow or invalid response")
    seen = set()
    for issue in issues:
        if stopped(root):
            return {"status": "stopped", "results": results}
        if not isinstance(issue, dict):
            raise ValueError("invalid issue")
        number = issue.get("number")
        if type(number) is not int or number <= 0 or number in seen:
            raise ValueError("invalid or duplicate issue number")
        seen.add(number)
        if "pull_request" in issue:
            continue
        try:
            remote = bbr_github.read_request(
                policy["repository"], number, repository_id=policy["repository_id"],
                author_id=policy["author_id"], now=datetime.now(timezone.utc), get=get)
            if remote["message"]["type"] != "request":
                continue
            if stopped(root):
                return {"status": "stopped", "results": results}
            result = bbr.import_envelope(
                remote["raw"], root=root, now=datetime.now(timezone.utc), apply=apply,
                transport={k: remote[k] for k in ("repository_id", "issue_number", "author_id")})
            results.append({"issue": number, "id": result["id"], "agent": remote["message"]["recipient"], "status": result["status"]})
        except ValueError:
            results.append({"issue": number, "status": "rejected"})
    return {"status": "scan-complete", "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        if args.apply and sys.platform != "win32":
            raise ValueError("native Windows required for MVP writes")
        result = discover(args.root, apply=args.apply)
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, bab.BabError,
            TypeError, KeyError, AttributeError, RecursionError):
        print(json.dumps({"status": "blocked"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
