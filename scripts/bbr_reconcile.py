"""Recover export receipts from exact remote comment evidence."""
import json
import re
from pathlib import Path

import bab
import bbr_github
import bbr_publish


def reconcile(root, *, repository, repository_id, reply_id, publisher_id,
              apply=False, get=bbr_github._get):
    root = bab.validate_root(Path(root))
    if not isinstance(reply_id, str) or not bab.MESSAGE_ID.fullmatch(reply_id):
        raise ValueError("invalid reply identifier")
    if not isinstance(repository, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid repository")
    if repository.split("/")[1] in (".", ".."):
        raise ValueError("invalid repository segment")
    if any(type(n) is not int or n <= 0 for n in (repository_id, publisher_id)):
        raise ValueError("invalid identity")
    intent = root / "bbr-exports" / (reply_id + ".json")
    record = json.loads(intent.read_text(encoding="utf-8"))
    if record.get("repository_id") != repository_id or record.get("reply_id") != reply_id:
        raise ValueError("export identity mismatch")
    issue = record["issue_number"]
    if type(issue) is not int or issue <= 0:
        raise ValueError("invalid issue")
    reviewed = bbr_publish.preview(root, record["request_id"], reply_id)
    if reviewed["sha256"] != record["sha256"]:
        raise ValueError("review digest mismatch")
    endpoint = "repos/" + repository
    repo = get(endpoint)
    if (repo.get("id") != repository_id or repo.get("private") is not True
            or repo.get("full_name", "").lower() != repository.lower()):
        raise ValueError("repository identity mismatch")
    matches = []
    seen = set()
    for page in range(1, 101):
        comments = get(f"{endpoint}/issues/{issue}/comments?per_page=100&page={page}")
        if not isinstance(comments, list):
            raise ValueError("invalid comment listing")
        for comment in comments:
            if not isinstance(comment, dict):
                raise ValueError("invalid comment object")
            cid = comment.get("id")
            if type(cid) is not int or cid <= 0 or cid in seen:
                raise ValueError("unstable comment listing")
            seen.add(cid)
            if comment.get("body") != reviewed["body"]:
                continue
            user = comment.get("user") or {}
            if (user.get("id") != publisher_id or user.get("type") != "User"
                    or not comment.get("created_at")
                    or comment["created_at"] != comment.get("updated_at")
                    or comment.get("issue_url") !=
                    f"https://api.github.com/{endpoint}/issues/{issue}"):
                raise ValueError("untrusted matching comment")
            matches.append(cid)
        if len(comments) < 100:
            break
    else:
        raise ValueError("comment listing limit exceeded")
    if len(matches) != 1:
        return {"status": "reconciliation-required", "matches": len(matches)}
    saved = {**record, "comment_id": matches[0]}
    if not apply:
        return {"status": "reconcilable", **saved}
    with bab.file_lock(root / ".bbr-export.lock"):
        if json.loads(intent.read_text(encoding="utf-8")) != record:
            raise ValueError("export intent changed")
        receipt = intent.with_suffix(".receipt")
        if receipt.exists():
            if json.loads(receipt.read_text(encoding="utf-8")) != saved:
                raise ValueError("conflicting export receipt")
        else:
            bab.publish_json(receipt, saved)
    return {"status": "reconciled", **saved}
