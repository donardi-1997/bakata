"""Private local economic HMAC key custody. No provisioning on import."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import stat

HEX = re.compile(rb"[a-f0-9]{64}\n?")
KEY_NAME = "economic-return.key"


@contextmanager
def _directory(path, *, exclusive):
    # Linux operator boundary. Import remains safe for offline/non-POSIX callers.
    import fcntl
    p = Path(path)
    if not p.is_absolute() or p.name != KEY_NAME or ".." in p.parts:
        raise ValueError("Dedicated key unavailable")
    fd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        s = os.fstat(fd)
        if s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o700:
            raise ValueError("Dedicated key unavailable")
        # Directory inode is stable during atomic file replacement. Cooperating
        # file-backed executions and rotation cannot overlap.
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _read(fd):
    file_fd = os.open(KEY_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        s = os.fstat(file_fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid()
                or stat.S_IMODE(s.st_mode) != 0o600 or s.st_nlink != 1
                or s.st_size not in (64, 65)):
            raise ValueError("Dedicated key unavailable")
        with os.fdopen(os.dup(file_fd), "rb") as f:
            raw = f.read(66)
        if not HEX.fullmatch(raw):
            raise ValueError("Dedicated key unavailable")
        return bytes.fromhex(raw.decode("ascii").strip())
    finally:
        os.close(file_fd)


@contextmanager
def open_key(path):
    with _directory(path, exclusive=False) as fd:
        yield _read(fd)


def change_key(path, *, rotate):
    with _directory(path, exclusive=True) as fd:
        if rotate:
            _read(fd)  # Refuse missing, linked or insecure predecessor.
        else:
            try:
                os.stat(KEY_NAME, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError("Dedicated key unavailable")
        tmp = ".economic-return-" + secrets.token_hex(16)
        tmp_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=fd)
        try:
            with os.fdopen(tmp_fd, "wb") as f:
                f.write(secrets.token_hex(32).encode("ascii") + b"\n")
                f.flush()
                os.fsync(f.fileno())
            if rotate:
                os.replace(tmp, KEY_NAME, src_dir_fd=fd, dst_dir_fd=fd)
            else:
                # No overwrite even if another non-cooperating writer raced.
                os.link(tmp, KEY_NAME, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                os.unlink(tmp, dir_fd=fd)
            os.fsync(fd)
        finally:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("initialize", "rotate"))
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--apply", action="store_true", required=True)
    args = parser.parse_args()
    try:
        change_key(args.key_file, rotate=args.operation == "rotate")
    except (OSError, ValueError, ImportError):
        parser.exit(1, "Economic key operation refused or unconfirmed; inspect privately.\n")
    print("Economic key operation completed; no commercial authorization.")


if __name__ == "__main__":
    main()
