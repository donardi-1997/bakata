"""Local operator-provisioned identity policy; never provision automatically."""
import json
import re
import stat
import os
import subprocess
from pathlib import Path

import bbr_github
import bbr_fs


def verify_windows_acl(root):
    script = Path(__file__).resolve().with_name("bbr_acl_probe.ps1")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
         str(script), "-Root", str(root)],
        capture_output=True, timeout=30, check=False)
    if result.returncode != 0:
        raise ValueError("Windows identity ACL preflight blocked")
    report = json.loads(result.stdout.decode("utf-8-sig"))
    if (not isinstance(report, dict) or report.get("status") != "acl-preflight-pass"
            or report.get("findings") != [] or type(report.get("checked")) is not int
            or report["checked"] < 2):
        raise ValueError("invalid Windows ACL preflight evidence")


def is_wsl():
    return os.name == "posix" and "microsoft" in os.uname().release.lower()


def load_policy(root):
    if os.name == "nt":
        verify_windows_acl(root)
    elif is_wsl():
        # Remote operation from WSL is intentionally disabled until mount and
        # Windows ACL equivalence can be established for every supported root.
        raise ValueError("WSL identity operation unsupported; use native Windows")
    path = root / "bbr-policy.json"
    bbr_fs.check_path(path)
    info = path.lstat()
    if info.st_nlink != 1 or not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
        raise ValueError("unsafe identity policy")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("identity policy permissions")
    if info.st_size > 4096:
        raise ValueError("oversized identity policy")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError("identity policy changed during open")
        raw = stream.read(4097)
        after = os.fstat(stream.fileno())
        if len(raw) > 4096 or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("identity policy changed during read")
    bbr_fs.check_path(path)
    if not os.path.samestat(info, path.lstat()):
        raise ValueError("identity policy replaced")
    policy = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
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
