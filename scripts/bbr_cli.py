"""One-shot BBR CLI. No daemon, no automatic agent execution."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import bab
import bbr_fs
import bbr
import bbr_github
import bbr_publish
import bbr_reconcile
import bbr_identity


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    preview = sub.add_parser("preview")
    for command in ("receive", "publish"):
        p = sub.add_parser(command)
        p.add_argument("--repository", required=True)
        p.add_argument("--repository-id", type=int, required=True)
        p.add_argument("--author-id", type=int, required=True)
        p.add_argument("--issue", type=int, required=True)
        p.add_argument("--apply", action="store_true")
        if command == "publish":
            p.add_argument("--request-id", required=True)
            p.add_argument("--full-text", action="store_true")
            p.add_argument("--reply-id", required=True)
            p.add_argument("--approved-sha256", required=True)
    reconcile = sub.add_parser("reconcile")
    reconcile.add_argument("--repository", required=True)
    reconcile.add_argument("--repository-id", type=int, required=True)
    reconcile.add_argument("--publisher-id", type=int, required=True)
    reconcile.add_argument("--reply-id", required=True)
    reconcile.add_argument("--apply", action="store_true")
    preview.add_argument("--full-text", action="store_true")
    preview.add_argument("--request-id", required=True)
    preview.add_argument("--reply-id", required=True)
    args = parser.parse_args(argv)
    try:
        root = bab.validate_root(bbr_fs.check_tree(args.root))
        if not root.is_dir():
            raise ValueError("existing BAB root required")
        for agent in ("A0", "A2"):
            bab.validate_agent(agent, root)
        policy = bbr_identity.load_policy(root)
        for key in ("repository", "repository_id", "author_id", "publisher_id"):
            if hasattr(args, key) and getattr(args, key) != policy[key]:
                raise ValueError("CLI identity differs from provisioned policy")
        if args.command in ("receive", "publish", "reconcile"):
            bbr_identity.authenticate(policy)
        now = datetime.now(timezone.utc)
        if args.command == "doctor":
            result = {"status": "local-registry-valid",
                      "agents": ["A0", "A2"], "remote_verified": False}
        elif args.command == "preview":
            result = bbr_publish.preview(root, args.request_id, args.reply_id, full_text=args.full_text)
        elif args.command == "receive":
            remote = bbr_github.read_request(
                args.repository, args.issue, repository_id=args.repository_id,
                author_id=args.author_id, now=now)
            result = bbr.import_envelope(remote["raw"], root=root,
                                         now=datetime.now(timezone.utc),
                                         apply=args.apply, transport={key: remote[key] for key in
                                             ("repository_id", "issue_number", "author_id")})
        elif args.command == "reconcile":
            result = bbr_reconcile.reconcile(
                root, repository=args.repository, repository_id=args.repository_id,
                reply_id=args.reply_id, publisher_id=args.publisher_id, apply=args.apply)
        else:
            result = bbr_publish.publish(
                root, repository=args.repository, repository_id=args.repository_id,
                issue_number=args.issue, author_id=args.author_id,
                request_id=args.request_id, reply_id=args.reply_id,
                approved_sha256=args.approved_sha256, now=now, apply=args.apply,
                publisher_id=policy["publisher_id"], full_text=args.full_text)
        status = result["status"]
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 2 if status in ("reconciliation-required", "pre-send-failed") else 0
    except (ValueError, OSError, subprocess.SubprocessError, bab.BabError,
            TypeError, KeyError, AttributeError, RecursionError):
        # Do not echo remote content, local paths or credential diagnostics.
        print(json.dumps({"status": "blocked", "reason": "validation-or-io-failure"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
