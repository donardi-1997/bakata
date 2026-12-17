"""Local operator-provisioned identity policy; never provision automatically."""
import json
import re
import stat
import os

import bbr_github


def load_policy(root):
    path = root / "bbr-policy.json"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
        raise ValueError("unsafe identity policy")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("identity policy permissions")
    if info.st_size > 4096:
        raise ValueError("oversized identity policy")
    policy = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if not isinstance(policy, dict) or set(policy) != {
            "repository", "repository_id", "author_id", "publisher_id"}:
        raise ValueError("invalid identity policy")
    repo = policy["repository"]
    if not isinstance(repo, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("invalid repository")
    if any(type(policy[k]) is not int or policy[k] <= 0 for k in
           ("repository_id", "author_id", "publisher_id")):
        raise ValueError("invalid identity policy IDs")
    return policy


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate policy key")
        result[key] = value
    return result


def authenticate(policy, get=bbr_github._get):
    user = get("user")
    if (not isinstance(user, dict) or type(user.get("id")) is not int
            or user["id"] != policy["publisher_id"] or user.get("type") != "User"):
        raise ValueError("authenticated account mismatch")
    return user["id"]
