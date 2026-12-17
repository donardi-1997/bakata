"""Read-only GitHub transport for BBR; no mailbox writes."""
import json
import re
import subprocess

import bbr


def _get(endpoint):
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint],
        capture_output=True, timeout=30, check=True,
    )
    try:
        value = json.loads(result.stdout)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid GitHub JSON") from exc
    if not isinstance(value, (dict, list)):
        raise ValueError("invalid GitHub response type")
    return value


def read_request(repository, issue_number, *, repository_id, author_id, now, get=_get, historical=False):
    """Fetch one explicitly selected issue using the locally authenticated gh CLI.

    The caller supplies trusted numeric IDs from local configuration.
    An author account is not proof of assistant identity or operator approval.
    """
    if not isinstance(repository, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid repository")
    if repository.split("/")[1] in (".", ".."):
        raise ValueError("invalid repository segment")
    if any(type(n) is not int or n <= 0 for n in
           (issue_number, repository_id, author_id)):
        raise ValueError("invalid numeric identity")
    endpoint = "repos/" + repository
    repo = get(endpoint)
    if (type(repo) is not dict or type(repo.get("id")) is not int
            or repo.get("id") != repository_id or repo.get("private") is not True
            or repo.get("full_name", "").lower() != repository.lower()):
        raise ValueError("repository identity or privacy mismatch")
    issue = get(endpoint + "/issues/" + str(issue_number))
    if type(issue) is not dict:
        raise ValueError("invalid issue response")
    user = issue.get("user") or {}
    if (type(issue.get("number")) is not int or issue.get("number") != issue_number or "pull_request" in issue
            or issue.get("state") != "open"
            or type(user) is not dict or type(user.get("id")) is not int
            or user.get("id") != author_id or user.get("type") != "User"
            or issue.get("repository_url") != "https://api.github.com/" + endpoint):
        raise ValueError("issue identity mismatch")
    # Conservative: reject any observable update, even unrelated metadata.
    if not issue.get("created_at") or issue.get("created_at") != issue.get("updated_at"):
        raise ValueError("issue was updated")
    body = issue.get("body")
    if not isinstance(body, str):
        raise ValueError("missing issue body")
    raw = body.encode("utf-8")
    validation_time = bbr.bab.parse_timestamp(issue["created_at"]) if historical else now
    if validation_time > now:
        raise ValueError("future issue")
    message, digest = bbr.validate_envelope(raw, now=validation_time)
    if message["timestamp"] != issue["created_at"]:
        # Creation time is assigned by GitHub, so exact equality is not practical.
        # Permit a bounded pre-publication window instead.
        created = bbr.bab.parse_timestamp(issue["created_at"])
        delta = (created - bbr.bab.parse_timestamp(message["timestamp"])).total_seconds()
        if not 0 <= delta <= 300:
            raise ValueError("issue/envelope creation mismatch")
    return {"repository_id": repository_id, "issue_number": issue_number,
            "author_id": author_id, "digest": digest, "message": message,
            "raw": raw}
