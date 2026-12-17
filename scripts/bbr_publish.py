"""Explicitly reviewed reply publication; no automatic retries."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import subprocess
from pathlib import Path

import bab
import bbr_fs
import bbr_export
import bbr_github


def canonical(payload):
    return json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def preview(root, request_id, reply_id, *, full_text=False, structured=False):
    payload = bbr_export.prepare_reply(root, request_id=request_id,
                                      reply_id=reply_id, full_text=full_text, structured=structured)["payload"]
    body = canonical(payload)
    return {"status": "review-required", "body": body, "sha256": hashlib.sha256(body.encode("ascii")).hexdigest()}


class PreSendFailure(RuntimeError):
    """Process creation failed before any HTTP request could be sent."""


def _post(endpoint, body):
    try:
        result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "POST",
         endpoint, "--input", "-"],
        input=json.dumps({"body": body}).encode("utf-8"),
            capture_output=True, check=True, timeout=30)
    except (FileNotFoundError, PermissionError) as exc:
        raise PreSendFailure("gh process could not be started") from exc
    return json.loads(result.stdout)


def validate_comment(response, *, body, publisher_id, repository, issue_number, not_before, now):
    if not isinstance(response, dict):
        raise ValueError("invalid comment response")
    user = response.get("user")
    if (type(response.get("id")) is not int or response["id"] <= 0
            or response.get("body") != body or not isinstance(user, dict)
            or type(user.get("id")) is not int or user["id"] != publisher_id
            or user.get("type") != "User"
            or response.get("issue_url") != f"https://api.github.com/repos/{repository}/issues/{issue_number}"
            or not isinstance(response.get("created_at"), str)
            or response["created_at"] != response.get("updated_at")):
        raise ValueError("untrusted comment response")
    created = bab.parse_timestamp(response["created_at"])
    if not not_before <= created <= now + timedelta(seconds=60):
        raise ValueError("comment outside intent validity window")
    return response["id"]


def publish(root, *, repository, repository_id, issue_number, author_id,
            request_id, reply_id, approved_sha256, now, apply=False,
            get=bbr_github._get, post=_post, publisher_id=None, full_text=False, structured=False):
    if publisher_id is None:
        publisher_id = author_id
    if type(publisher_id) is not int or publisher_id <= 0:
        raise ValueError("invalid publisher identity")
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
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
    reviewed = preview(root, request_id, reply_id, full_text=full_text, structured=structured)
    if reviewed["sha256"] != approved_sha256:
        raise ValueError("review digest mismatch")
    if not apply:
        return {**reviewed, "status": "validated"}
    endpoint = f"repos/{repository}/issues/{issue_number}/comments"
    with bab.file_lock(root / ".bbr-export.lock"):
        bbr_fs.check_tree(root)
        current = preview(root, request_id, reply_id, full_text=full_text, structured=structured)
        if current != reviewed:
            raise ValueError("review changed under lock")
        intent = root / "bbr-exports" / (reply_id + ".json")
        record = {"repository_id": repository_id, "issue_number": issue_number,
                  "request_id": request_id, "reply_id": reply_id,
                  "publisher_id": publisher_id,
                  "sha256": approved_sha256}
        if structured is True:
            record["structured"] = True
        if full_text is True:
            record["full_text"] = True
        if intent.exists():
            previous = json.loads(intent.read_text(encoding="utf-8"))
            if not isinstance(previous, dict) or not isinstance(previous.get("started_at"), str):
                raise ValueError("legacy or invalid export intent; manual custody review required")
            started = bab.parse_timestamp(previous["started_at"])
            if started > now + timedelta(seconds=60):
                raise ValueError("future export intent")
            record["started_at"] = previous["started_at"]
            if previous != record:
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
        bbr_fs.check_path(intent)
        bbr_fs.check_path(intent.with_suffix(".receipt"))
        record["started_at"] = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        bab.publish_json(intent, record)
        try:
            bbr_fs.check_path(intent)
            response = post(endpoint, reviewed["body"])
        except PreSendFailure:
            # Only a proven process creation failure permits a fresh explicit attempt.
            # Preserve the failed attempt as separate evidence before releasing intent.
            import uuid
            evidence = intent.with_name(intent.stem + "." + uuid.uuid4().hex + ".pre-send")
            bab.publish_json(evidence, {**record, "status": "pre-send-failed"})
            intent.unlink()
            return {"status": "pre-send-failed", **record}
        validate_comment(response, body=reviewed["body"], publisher_id=publisher_id,
                         repository=repository, issue_number=issue_number,
                         not_before=bab.parse_timestamp(record["started_at"]),
                         now=max(now, datetime.now(timezone.utc)))
        bbr_fs.check_path(intent.with_suffix(".receipt"))
        bab.publish_json(intent.with_suffix(".receipt"),
                         {**record, "comment_id": response["id"]})
        return {"status": "published", "comment_id": response["id"], **record}
