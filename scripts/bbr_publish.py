"""Explicitly reviewed reply publication; no automatic retries."""
import hashlib
import json
import subprocess
from pathlib import Path

import bab
import bbr_export
import bbr_github


def canonical(payload):
    return json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def preview(root, request_id, reply_id):
    payload = bbr_export.prepare_reply(root, request_id=request_id,
                                      reply_id=reply_id)["payload"]
    body = canonical(payload)
    return {"status": "review-required", "body": body, "sha256": hashlib.sha256(body.encode("ascii")).hexdigest()}


def _post(endpoint, body):
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "POST",
         endpoint, "--input", "-"],
        input=json.dumps({"body": body}).encode("utf-8"),
        capture_output=True, check=True, timeout=30)
    return json.loads(result.stdout)


def publish(root, *, repository, repository_id, issue_number, author_id,
            request_id, reply_id, approved_sha256, now, apply=False,
            get=bbr_github._get, post=_post):
    root = bab.validate_root(Path(root))
    remote = bbr_github.read_request(repository, issue_number,
                                     repository_id=repository_id,
                                     author_id=author_id, now=now, get=get, historical=True)
    if remote["message"]["id"] != request_id:
        raise ValueError("request identity mismatch")
    receipt = json.loads((root / "bbr-receipts" /
                          (request_id + ".json")).read_text(encoding="utf-8"))
    if receipt.get("transport") != {key: remote[key] for key in
                                    ("repository_id", "issue_number", "author_id")}:
        raise ValueError("transport custody mismatch")
    if receipt.get("digest") != remote["digest"]:
        raise ValueError("request digest mismatch")
    reviewed = preview(root, request_id, reply_id)
    if reviewed["sha256"] != approved_sha256:
        raise ValueError("review digest mismatch")
    if not apply:
        return {**reviewed, "status": "validated"}
    endpoint = f"repos/{repository}/issues/{issue_number}/comments"
    with bab.file_lock(root / ".bbr-export.lock"):
        intent = root / "bbr-exports" / (reply_id + ".json")
        record = {"repository_id": repository_id, "issue_number": issue_number,
                  "request_id": request_id, "reply_id": reply_id,
                  "sha256": approved_sha256}
        if intent.exists():
            if json.loads(intent.read_text(encoding="utf-8")) != record:
                raise ValueError("conflicting export intent")
            completed = intent.with_suffix(".receipt")
            if completed.exists():
                saved = json.loads(completed.read_text(encoding="utf-8"))
                if (type(saved.get("comment_id")) is not int or saved["comment_id"] <= 0 or
                        {k: v for k, v in saved.items() if k != "comment_id"} != record):
                    raise ValueError("invalid export receipt")
                return {"status": "already-published", **saved}
            # Never automatically retry an ambiguous POST.
            return {"status": "reconciliation-required", **record}
        bab.publish_json(intent, record)
        response = post(endpoint, reviewed["body"])
        if (not isinstance(response, dict) or type(response.get("id")) is not int
                or response["id"] <= 0 or response.get("body") != reviewed["body"]):
            raise ValueError("ambiguous remote response; reconcile manually")
        bab.publish_json(intent.with_suffix(".receipt"),
                         {**record, "comment_id": response["id"]})
        return {"status": "published", "comment_id": response["id"], **record}
