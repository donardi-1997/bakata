"""Recover export receipts from exact remote comment evidence."""
from datetime import datetime, timezone
import json
import re
from pathlib import Path

import bab
import bbr_fs
import bbr_github
import bbr_publish


def reconcile(root, *, repository, repository_id, reply_id, publisher_id,
              apply=False, get=bbr_github._get, now=None):
    now = now or datetime.now(timezone.utc)
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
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
    if not isinstance(record, dict) or not isinstance(record.get("started_at"), str):
        raise ValueError("legacy or invalid export intent; manual custody review required")
    if record.get("repository_id") != repository_id or record.get("reply_id") != reply_id:
        raise ValueError("export identity mismatch")
    if type(record.get("publisher_id")) is not int or record["publisher_id"] != publisher_id:
        raise ValueError("publisher custody mismatch")
    started = bab.parse_timestamp(record["started_at"])
    issue = record["issue_number"]
    if type(issue) is not int or issue <= 0:
        raise ValueError("invalid issue")
    full_text = record.get("full_text", False)
    structured = record.get("structured", False)
    if type(full_text) is not bool or type(structured) is not bool or (full_text and structured):
        raise ValueError("invalid export mode")
    reviewed = bbr_publish.preview(root, record["request_id"], reply_id, full_text=full_text, structured=structured)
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
            bbr_publish.validate_comment(comment, body=reviewed["body"],
                                         publisher_id=publisher_id, repository=repository,
                                         issue_number=issue, not_before=started, now=now)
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
        bbr_fs.check_tree(root)
        current = bbr_publish.preview(root, record["request_id"], reply_id, full_text=full_text, structured=structured)
        if current != reviewed:
            raise ValueError("review changed under lock")
        if json.loads(intent.read_text(encoding="utf-8")) != record:
            raise ValueError("export intent changed")
        receipt = intent.with_suffix(".receipt")
        bbr_fs.check_path(receipt)
        if receipt.exists():
            if json.loads(receipt.read_text(encoding="utf-8")) != saved:
                raise ValueError("conflicting export receipt")
        else:
            bab.publish_json(receipt, saved)
    return {"status": "reconciled", **saved}
