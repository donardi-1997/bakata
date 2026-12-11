"""Private, immutable terminal evidence; all calls under outer operations lock."""
import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

import bakata_c1_swap_journal as j

SCHEMA = "bakata-c1-terminal-v1"


def digest(receipt):
    return hashlib.sha256(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class TerminalArchive:
    def __init__(self, ledger, prepared):
        self.ledger = ledger
        self.prepared = j.validate(prepared)
        self.path = ledger.path.parent / ("terminal-" + prepared["transaction"] + ".json")

    def validate(self, value):
        j.require(type(value) is dict and set(value) == {
            "schema", "prepared", "record", "outer_sha256", "state", "wordpress_id"
        } and value["schema"] == SCHEMA and value["prepared"] == self.prepared,
                  "c1-terminal-evidence-invalid")
        row = value["record"]
        if row is not None:
            j.validate(row)
            j.require(all(row[k] == v for k,v in self.prepared.items()
                          if k not in ("phase", "candidate_id")), "c1-terminal-record-drift")
        j.require(j.is_id(value["outer_sha256"]), "c1-terminal-receipt-digest-invalid")
        if value["state"] == "committed":
            j.require(row is not None and row["phase"] == "committed"
                      and value["wordpress_id"] == row["candidate_id"], "c1-terminal-commit-invalid")
        else:
            j.require(value["state"] == "rolled-back" and (row is None or row["phase"] != "committed")
                      and value["wordpress_id"] == self.prepared["old_policy"]["wordpress_id"],
                      "c1-terminal-rollback-invalid")
        return value

    def read(self):
        self.ledger.custody()
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return None
        j.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                  and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600
                  and 0 < info.st_size <= j.MAX_BYTES, "unsafe-c1-terminal-archive")
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            actual = os.fstat(stream.fileno())
            j.require((actual.st_dev, actual.st_ino, actual.st_size) ==
                      (info.st_dev, info.st_ino, info.st_size), "c1-terminal-archive-changed")
            raw = stream.read(j.MAX_BYTES + 1)
        j.require(len(raw) <= j.MAX_BYTES, "c1-terminal-archive-too-large")
        return self.validate(json.loads(raw, object_pairs_hook=j.unique))

    def sync(self):
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def seal(self, row, receipt, result):
        j.require(receipt.get("c1_transaction") == self.prepared["transaction"]
                  and result.get("transaction") == self.prepared["transaction"]
                  and receipt.get("state") in ("succeeded", "rolled-back")
                  and result.get("state") == ("committed" if receipt["state"] == "succeeded" else "rolled-back"),
                  "c1-terminal-result-unverified")
        evidence = self.validate({"schema": SCHEMA, "prepared": self.prepared,
                                  "record": row, "outer_sha256": digest(receipt),
                                  "state": result["state"], "wordpress_id": result["wordpress_id"]})
        existing = self.read()
        if existing is not None:
            j.require(existing == evidence, "c1-terminal-archive-conflict")
            return existing
        j.require(self.ledger.read() == row, "c1-terminal-active-journal-drift")
        raw = (json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n").encode()
        j.require(len(raw) <= j.MAX_BYTES, "c1-terminal-archive-too-large")
        fd, name = tempfile.mkstemp(prefix=".c1-terminal-", dir=self.path.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            j.require(self.read() is None, "c1-terminal-archive-conflict")
            os.replace(temp, self.path)
            self.sync()
        finally:
            temp.unlink(missing_ok=True)
        j.require(self.read() == evidence, "c1-terminal-archive-unverified")
        return evidence

    def clear_active(self, evidence):
        j.require(self.read() == evidence, "c1-terminal-archive-unverified")
        current = self.ledger.read()
        if current is not None:
            j.require(current == evidence["record"], "c1-terminal-active-journal-drift")
            self.ledger.path.unlink()
        self.sync()
        j.require(self.ledger.read() is None, "c1-terminal-clear-unverified")
