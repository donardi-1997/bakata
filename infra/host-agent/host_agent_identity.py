"""Provisioned Host Agent identity: host id and admission epoch.

The S3 prefix, host id and epoch come only from this root-owned registry.
Nothing in an operation payload can select a host, bucket, path or epoch
(``sol-host-agent-design.md`` §2). The registry is installed by the operator;
this increment only reads it.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import stat

import host_agent_envelope as envelope

SCHEMA = "bakata-host-agent-registry-v1"
MAX_BYTES = 4096
FIELDS = frozenset(("schema", "host_id", "epoch"))


@dataclass(frozen=True)
class HostIdentity:
    host_id: str
    epoch: int

    def __post_init__(self):
        if not envelope._matches(self.host_id, envelope.HOST_ID):
            raise ValueError("invalid-host-id")
        envelope.positive(self.epoch, "host-epoch")

    @classmethod
    def from_document(cls, raw):
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("invalid-registry")
        row = envelope.json_object(raw)
        if set(row) != FIELDS or row.get("schema") != SCHEMA:
            raise ValueError("invalid-registry")
        if envelope.canonical(row) != raw:
            raise ValueError("noncanonical-registry")
        return cls(host_id=row["host_id"], epoch=row["epoch"])

    @classmethod
    def load(cls, path, *, expected_uid=0):
        # expected_uid is injectable only so offline tests can name the
        # fixture owner; production callers keep the root-only default and
        # no CLI flag can downgrade it.
        path = Path(path)
        if os.name == "posix":
            try:
                pre = os.lstat(path)
            except OSError:
                raise ValueError("unsafe-registry") from None
            if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
                raise ValueError("unsafe-registry")
        try:
            fd = os.open(
                path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_CLOEXEC", 0))
        except OSError:
            raise ValueError("unsafe-registry") from None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode)
                    or not 0 < info.st_size <= MAX_BYTES
                    or (os.name == "posix" and info.st_mode & 0o022)
                    or (os.name == "posix" and info.st_uid != expected_uid)):
                raise ValueError("unsafe-registry")
            raw = stream.read(MAX_BYTES + 1)
        return cls.from_document(raw)
