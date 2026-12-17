"""Descriptor custody for the operator's Linux bucket-policy expediente."""
import contextlib
import os
import stat
import unicodedata


class CustodyError(ValueError):
    pass


def path_parts(path):
    if (type(path) is not str or not path.startswith("/") or "\\" in path
            or any(unicodedata.category(char).startswith("C") for char in path)):
        raise CustodyError("invalid-absolute-path")
    parts = path[1:].split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise CustodyError("invalid-absolute-path")
    return parts


def identity(info):
    return info.st_dev, info.st_ino


def mount_id(fd):
    # st_dev does not distinguish bind mounts. Linux fdinfo identifies the
    # mount of the descriptor, including bind mounts on the same filesystem.
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        for line in stream:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise CustodyError("mount-id-unavailable")


class Directory:
    def __init__(self, resources, name, parent=None):
        self.resources = resources
        self.name = name
        self.parent = parent
        self.fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                          dir_fd=parent.fd if parent else None)
        resources.callback(os.close, self.fd)
        self.identity = identity(os.fstat(self.fd))
        self.mount = mount_id(self.fd)
        self.check()

    def stat(self, name):
        return os.stat(name, dir_fd=self.fd, follow_symlinks=False)

    def check(self, *, private=False, outside_git=True):
        info = os.fstat(self.fd)
        mode = stat.S_IMODE(info.st_mode)
        uid = os.geteuid()
        if (not stat.S_ISDIR(info.st_mode) or identity(info) != self.identity
                or info.st_uid not in (0, uid)
                or (mode & 0o022 and not (info.st_uid == 0 and mode & stat.S_ISVTX))
                or (private and (info.st_uid != uid or mode != 0o700))):
            raise CustodyError("unsafe-directory")
        if self.parent and (self.mount != self.parent.mount
                            or identity(self.parent.stat(self.name)) != self.identity):
            raise CustodyError("changed-directory-or-mount")
        if outside_git:
            # .git covers linked and ordinary worktrees; HEAD + objects
            # covers a bare gitdir (including one with packed refs).
            for marker in (".git", "HEAD"):
                try:
                    self.stat(marker)
                except FileNotFoundError:
                    continue
                if marker == ".git":
                    raise CustodyError("git-custody")
                try:
                    self.stat("objects")
                except FileNotFoundError:
                    continue
                raise CustodyError("git-custody")

    def sync(self):
        os.fsync(self.fd)


def anchor(resources, path):
    directories = [Directory(resources, "/")]
    for part in path_parts(path):
        directories.append(Directory(resources, part, directories[-1]))
    directories[-1].check(private=True)
    return directories


class File:
    def __init__(self, parent, name, *, reserve=False, readonly=False):
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
        flags |= os.O_RDONLY if readonly else os.O_RDWR
        if reserve:
            flags |= os.O_CREAT | os.O_EXCL
        self.parent = parent
        self.name = name
        self.readonly = readonly
        self.fd = os.open(name, flags, 0o600, dir_fd=parent.fd)
        parent.resources.callback(os.close, self.fd)
        self.identity = identity(os.fstat(self.fd))
        self.check()

    def check(self):
        info = os.fstat(self.fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (
                    (0o400, 0o600) if self.readonly else (0o600,))
                or mount_id(self.fd) != self.parent.mount
                or identity(info) != self.identity
                or identity(self.parent.stat(self.name)) != self.identity):
            raise CustodyError("changed-or-unsafe-file")
        return info

    def read(self, limit):
        before = self.check()
        if before.st_size > limit:
            raise CustodyError("file-too-large")
        raw = bytearray()
        while len(raw) <= limit:
            chunk = os.pread(self.fd, limit + 1 - len(raw), len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        after = self.check()
        if (len(raw) != before.st_size or len(raw) != after.st_size
                or (before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_mtime_ns, after.st_ctime_ns)):
            raise CustodyError("incomplete-or-changed-file")
        return bytes(raw)

    def write_once(self, raw):
        if not raw or self.check().st_size:
            raise CustodyError("nonempty-reservation")
        offset = 0
        while offset < len(raw):
            written = os.pwrite(self.fd, raw[offset:], offset)
            if not written:
                raise CustodyError("incomplete-write")
            offset += written
        self.sync()
        self.parent.sync()
        self.check()

    def sync(self):
        os.fsync(self.fd)


def exclusive(parent, name):
    import fcntl

    lock = File(parent, name)
    fcntl.flock(lock.fd, fcntl.LOCK_EX)
    if lock.check().st_size:
        raise CustodyError("invalid-policy-lock")
    return lock


@contextlib.contextmanager
def resources():
    with contextlib.ExitStack() as stack:
        yield stack
