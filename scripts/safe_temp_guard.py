#!/usr/bin/env python3
"""Guarded exclusive temp directories and destructive cleanup.

Regression context: an ``rm -rf`` with an empty variable once wiped a local
worktree during a disposable verification. Cleanup of owned temp trees must
therefore be impossible by design for degenerate, escaping or foreign paths:
``safe_rmtree`` validates first and deletes nothing when validation fails.

A directory created by :func:`make_exclusive_temp_dir` carries a sentinel
file (``.bakata-exclusive-temp``) binding a random token to the directory
name. Only such a directory, strictly below the system temp root, with no
symlink component below the temp root and no overlap with the filesystem
root, the home directory or a repository/worktree root, may be removed.

Repository overlap is symmetric: a path is rejected when it is inside a
repository/worktree root, is such a root, or is an ancestor of one. The
ancestor direction is detected via ``.git`` markers on the path's
ancestors plus the git toplevel of the nearest existing ancestor; the
descendant direction (a worktree nested inside the candidate path) is
detected by a bounded no-follow scan for ``.git`` markers up to
``_NESTED_GIT_MAX_DEPTH`` levels and ``_NESTED_GIT_MAX_ENTRIES`` entries.
If the scan cannot finish within those bounds (a subdirectory below the
depth cap, the entry cap exceeded, or an unreadable directory), it is
incomplete and the guard rejects the path (fail closed): "no marker
found in the scanned prefix" is never reported as "no marker". That
bound is the honest limit of the guarantee: production install trees
are a few levels deep, so their scan is always complete.
"""
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

SENTINEL_NAME = ".bakata-exclusive-temp"
_SENTINEL_HEADER = "bakata-exclusive-temp-v1"
_TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
_PREFIX_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_MAX_SENTINEL = 1024
_NESTED_GIT_MAX_DEPTH = 6
_NESTED_GIT_MAX_ENTRIES = 20000

# In-process token registry: strengthens stolen-sentinel detection when the
# deleter runs in the creating process. Cross-process safety rests on the
# sentinel binding the token to the directory name (see _read_sentinel).
_issued_by_token = {}
_issued_by_path = {}
_git_toplevel_cache = {}


class UnsafeCleanupPath(ValueError):
    """Cleanup target rejected by the guard; nothing was deleted."""


def _reject(message):
    raise UnsafeCleanupPath(message)


def _is_within(path, root):
    """True when path equals root or lies below it (both already resolved)."""
    if path == root:
        return True
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _system_temp_root():
    return Path(tempfile.gettempdir()).resolve(strict=False)


def _git_toplevel(start):
    key = str(start)
    if key in _git_toplevel_cache:
        return _git_toplevel_cache[key]
    result = None
    if shutil.which("git"):
        try:
            proc = subprocess.run(
                ["git", "-C", key, "rev-parse", "--show-toplevel"],
                capture_output=True, text=True, timeout=5)
            if proc.returncode == 0 and proc.stdout.strip():
                result = Path(proc.stdout.strip()).resolve(strict=False)
        except Exception:
            result = None
    _git_toplevel_cache[key] = result
    return result


def _repo_roots(resolved):
    roots = set()
    for ancestor in [resolved, *resolved.parents]:
        if os.path.lexists(ancestor / ".git"):
            roots.add(ancestor)
    starts = {Path.cwd()}
    for ancestor in [resolved, *resolved.parents]:
        if ancestor.exists():
            starts.add(ancestor)
            break
    for start in starts:
        top = _git_toplevel(start)
        if top is not None:
            roots.add(top)
    return roots


def assert_not_repo_or_system_root(path):
    """Reject filesystem/home/temp roots and any repo-overlapping path.

    Returns the resolved path. A path overlaps a repository root when it is
    the root, an ancestor of it, or inside it. Home/filesystem/temp roots
    only reject equality or ancestry, so legitimate temp directories below
    the home directory (the norm on Windows) stay usable.
    """
    resolved = Path(path).resolve(strict=False)
    anchor = Path(resolved.anchor)
    if resolved == anchor or _is_within(anchor, resolved):
        _reject("Refusing cleanup of the filesystem root")
    try:
        home = Path.home().resolve(strict=False)
    except Exception:
        home = None
    if home is not None and (resolved == home or _is_within(home, resolved)):
        _reject("Refusing cleanup of the home directory or its ancestor")
    temp_root = _system_temp_root()
    if resolved == temp_root or _is_within(temp_root, resolved):
        _reject("Refusing cleanup of the system temp root or its ancestor")
    for root in _repo_roots(resolved):
        if (resolved == root or _is_within(resolved, root)
                or _is_within(root, resolved)):
            _reject("Refusing cleanup overlapping a repository/worktree root")
    if _has_nested_git_marker(resolved):
        _reject("Refusing cleanup overlapping a nested repository/worktree")
    return resolved


def _has_nested_git_marker(resolved):
    """Bounded no-follow scan for a `.git` marker at/below resolved.

    Returns True whenever a marker is found OR the scan cannot complete
    within the depth/entry bounds (fail closed, adjustment 3): a
    subdirectory at the depth cap that would need descending into, an
    exceeded entry cap, or an unreadable directory all mean the unscanned
    remainder could hide a worktree, so the candidate is rejected rather
    than reported clean. Symlinked directories are never descended into
    (and do not by themselves make the scan incomplete: the link target
    is outside this tree by construction of the no-follow rule).
    """
    resolved = Path(resolved)
    if not os.path.lexists(resolved):
        return False
    try:
        if not stat.S_ISDIR(os.lstat(resolved).st_mode):
            return False
    except OSError:
        return True
    seen = 0
    truncated = False
    pending = [(resolved, 0)]
    while pending:
        current, depth = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            return True
        for entry in entries:
            seen += 1
            if seen > _NESTED_GIT_MAX_ENTRIES:
                return True
            if entry.name == ".git":
                return True
            try:
                mode = os.lstat(entry.path).st_mode
            except OSError:
                truncated = True
                continue
            if stat.S_ISDIR(mode) and not stat.S_ISLNK(mode):
                if depth < _NESTED_GIT_MAX_DEPTH:
                    pending.append((Path(entry.path), depth + 1))
                else:
                    # Below the cap: completeness is impossible.
                    truncated = True
    return truncated


def _reject_symlink_components(resolved, temp_root, lexical):
    chains = []
    try:
        rel = resolved.relative_to(temp_root)
        current = temp_root
        chain = []
        for part in rel.parts:
            current = current / part
            chain.append(current)
        chains.append(chain)
    except ValueError:
        pass
    lexical_root = Path(os.path.abspath(tempfile.gettempdir()))
    try:
        rel = lexical.relative_to(lexical_root)
        current = lexical_root
        chain = []
        for part in rel.parts:
            current = current / part
            chain.append(current)
        chains.append(chain)
    except ValueError:
        pass
    for chain in chains:
        for component in chain:
            try:
                mode = os.lstat(component).st_mode
            except OSError:
                continue
            if stat.S_ISLNK(mode):
                _reject("Refusing cleanup through a symlink component")


def _read_sentinel(resolved):
    sentinel = resolved / SENTINEL_NAME
    try:
        st = os.lstat(sentinel)
    except OSError:
        _reject("Refusing cleanup without an exclusive-temp sentinel")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        _reject("Refusing cleanup with a non-regular sentinel")
    if st.st_size > _MAX_SENTINEL:
        _reject("Refusing cleanup with an oversized sentinel")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(sentinel, flags)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(_MAX_SENTINEL + 1)
    except OSError:
        _reject("Refusing cleanup with an unreadable sentinel")
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeDecodeError:
        _reject("Refusing cleanup with a malformed sentinel")
    fields = {}
    for line in lines[1:]:
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key] = value
    name = fields.get("name", "")
    token = fields.get("token", "")
    if (not lines or lines[0] != _SENTINEL_HEADER
            or not _TOKEN_RE.match(token)
            or name != resolved.name or not name
            or "/" in name or "\\" in name):
        _reject("Refusing cleanup with an invalid or foreign sentinel")
    owner = _issued_by_token.get(token)
    if owner is not None and owner != str(resolved):
        _reject("Refusing cleanup with a sentinel issued for another directory")
    held = _issued_by_path.get(str(resolved))
    if held is not None and held != token:
        _reject("Refusing cleanup with a sentinel not issued for this directory")
    return token


def assert_safe_cleanup_path(path):
    """Validate a temp-tree cleanup target; return its resolved path.

    Raises UnsafeCleanupPath (a ValueError, message free of secrets) for
    empty/None/relative/non-string paths, paths outside the system temp
    root, the temp root itself, filesystem/home/repository roots or their
    ancestors, symlink escapes, and directories without a valid sentinel.
    """
    if path is None or isinstance(path, bytes) or not isinstance(
            path, (str, os.PathLike)):
        _reject("Refusing cleanup of an empty or invalid path")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        _reject("Refusing cleanup of an empty path")
    if not os.path.isabs(raw):
        _reject("Refusing cleanup of a relative path")
    lexical = Path(os.path.abspath(raw))
    resolved = lexical.resolve(strict=False)
    temp_root = _system_temp_root()
    if resolved == temp_root or not _is_within(resolved, temp_root):
        _reject("Refusing cleanup outside the system temp root")
    if len(resolved.relative_to(temp_root).parts) < 1:
        _reject("Refusing cleanup of the system temp root")
    assert_not_repo_or_system_root(resolved)
    _reject_symlink_components(resolved, temp_root, lexical)
    try:
        mode = os.lstat(resolved).st_mode
    except OSError:
        _reject("Refusing cleanup of a missing path")
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        _reject("Refusing cleanup of a non-directory or symlink path")
    _read_sentinel(resolved)
    return resolved


def remove_tree_no_follow(path):
    """Remove a validated tree without ever following symlinks.

    Symlink entries are unlinked themselves; their targets are untouched.
    The root must be a real directory, not a symlink.
    """
    root = Path(path)
    try:
        mode = os.lstat(root).st_mode
    except OSError:
        return
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        _reject("Refusing tree removal of a non-directory or symlink path")
    pending = [root]
    ordered = []
    while pending:
        current = pending.pop()
        ordered.append(current)
        with os.scandir(current) as entries:
            for entry in entries:
                entry_mode = os.lstat(entry.path).st_mode
                if stat.S_ISDIR(entry_mode) and not stat.S_ISLNK(entry_mode):
                    pending.append(Path(entry.path))
                else:
                    os.unlink(entry.path)
    for directory in reversed(ordered):
        os.rmdir(directory)


def safe_rmtree(path):
    """Validate with assert_safe_cleanup_path, then only delete that tree."""
    resolved = assert_safe_cleanup_path(path)
    remove_tree_no_follow(resolved)
    token = _issued_by_path.pop(str(resolved), None)
    if token is not None:
        _issued_by_token.pop(token, None)


def _write_sentinel(directory, token):
    sentinel = Path(directory) / SENTINEL_NAME
    content = (f"{_SENTINEL_HEADER}\nname={Path(directory).name}\n"
               f"token={token}\n").encode("ascii")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(sentinel, flags, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def make_exclusive_temp_dir(prefix="bakata-exclusive-"):
    """Create a sentinel-marked exclusive directory under the system temp."""
    if not isinstance(prefix, str) or not _PREFIX_RE.match(prefix or ""):
        _reject("Invalid exclusive temp prefix")
    temp_root = _system_temp_root()
    created = tempfile.mkdtemp(prefix=prefix, dir=tempfile.gettempdir())
    resolved = Path(created).resolve(strict=False)
    if resolved == temp_root or not _is_within(resolved, temp_root):
        remove_tree_no_follow(Path(created))
        _reject("Created temp directory escapes the system temp root")
    if os.name == "posix":
        try:
            os.chmod(resolved, 0o700)
        except OSError:
            pass
    token = secrets.token_hex(32)
    _write_sentinel(resolved, token)
    if os.name == "posix":
        try:
            os.chmod(resolved / SENTINEL_NAME, 0o600)
        except OSError:
            pass
    _issued_by_token[token] = str(resolved)
    _issued_by_path[str(resolved)] = token
    return resolved


@contextmanager
def exclusive_temp_dir(prefix="bakata-exclusive-"):
    owned = make_exclusive_temp_dir(prefix)
    try:
        yield owned
    finally:
        safe_rmtree(owned)


def assert_safe_regular_file(path, expected_parent=None, expected_name=None,
                             name_prefix=None):
    """Validate a single owned temp file before unlinking it."""
    if path is None or isinstance(path, bytes) or not isinstance(
            path, (str, os.PathLike)):
        _reject("Refusing unlink of an empty or invalid path")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        _reject("Refusing unlink of an empty path")
    candidate = Path(os.path.abspath(raw))
    if expected_name is not None and candidate.name != expected_name:
        _reject("Refusing unlink of an unexpected file name")
    if name_prefix is not None and not candidate.name.startswith(name_prefix):
        _reject("Refusing unlink of a file outside the owned temp pattern")
    if expected_parent is not None:
        parent = Path(expected_parent)
        if parent.resolve(strict=False) != candidate.parent.resolve(strict=False):
            _reject("Refusing unlink outside the expected parent directory")
    try:
        mode = os.lstat(candidate).st_mode
    except OSError:
        _reject("Refusing unlink of a missing file")
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        _reject("Refusing unlink of a non-regular file or symlink")
    return candidate


def safe_unlink_regular_file(path, expected_parent=None, expected_name=None,
                             name_prefix=None):
    """Unlink one regular file after assert_safe_regular_file passes."""
    candidate = assert_safe_regular_file(
        path, expected_parent=expected_parent, expected_name=expected_name,
        name_prefix=name_prefix)
    os.unlink(candidate)


def shred_and_unlink_regular_file(path, expected_parent=None,
                                  expected_name=None, name_prefix=None):
    """Overwrite a validated regular file with random bytes, fsync, unlink.

    The file is opened O_NOFOLLOW after assert_safe_regular_file passes, so
    a symlink swap between validation and open cannot redirect the shred.
    Used for orphan candidate/previous trees that may hold private key
    material: unlink alone would leave the bytes recoverable on some
    filesystems, so destruction is overwrite-then-unlink with fsync.
    """
    candidate = assert_safe_regular_file(
        path, expected_parent=expected_parent, expected_name=expected_name,
        name_prefix=name_prefix)
    size = os.lstat(candidate).st_size
    if os.name == "posix":
        # Material files are often 0400; the owner-write bit is added on
        # the validated path only (the O_NOFOLLOW open below still refuses
        # a symlink swap), mirroring the retire path's prior chmod.
        try:
            os.chmod(candidate, 0o600)
        except OSError:
            pass
        assert_safe_regular_file(
            path, expected_parent=expected_parent,
            expected_name=expected_name, name_prefix=name_prefix)
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(candidate, flags)
    try:
        remaining = size
        while remaining > 0:
            chunk = os.urandom(min(remaining, 65536))
            written = os.write(fd, chunk)
            if written <= 0:
                _reject("Refusing shred after a short write")
            remaining -= written
        os.fsync(fd)
    finally:
        os.close(fd)
    os.unlink(candidate)
    return candidate
