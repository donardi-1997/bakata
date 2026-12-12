"""Durable fence for the reviewed loopback proxy, not a deploy entrypoint.

Caller holds the shared release operations lock and has independently
verified this is the only externally reachable WordPress path. The latch
must precede stopping units, and may be removed only after exact terminal
runtime validation. No supplier, AWS or database operations here.
"""
import errno
import os
from pathlib import Path
import subprocess

import bakata_c1_swap_journal as j
from bakata_prod_release_executor import c1_marker_bytes
from bakata_c1_descriptor import require_boot_clear

SOCKET = "bakata-wordpress-upstream.socket"
PROXY = "bakata-wordpress-upstream.service"
PREPARE = "bakata-wordpress-upstream-prepare.service"
UNITS = (SOCKET, PROXY, PREPARE)
LATCH = Path("/var/lib/bakata-c1-swap/access-fence")


class AccessFence:
    def __init__(self, ledger):
        self.ledger = ledger
        self.path = ledger.path.parent / "access-fence"

    def command(self, *args):
        p = subprocess.run(args, capture_output=True, timeout=100,
                           env={"PATH":"/usr/bin:/bin", "LANG":"C"})
        j.require(p.returncode == 0, "c1-fence-command-failed")
        return p.stdout.decode("utf-8").strip()

    def sync(self):
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def bound(self, transaction):
        from bakata_prod_release_executor import read_installation_marker
        self.ledger.custody()
        try:
            raw = read_installation_marker(self.path)
        except FileNotFoundError:
            return False
        j.require(raw == c1_marker_bytes(transaction), "c1-fence-transaction-drift")
        return True

    def seal(self, transaction):
        self.ledger.custody()
        if not self.bound(transaction):
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd,"wb") as stream:
                stream.write(c1_marker_bytes(transaction))
                stream.flush()
                os.fsync(stream.fileno())
            self.sync()
        j.require(self.bound(transaction), "c1-fence-latch-unverified")

    def verify_closed(self, transaction):
        j.require(self.bound(transaction), "c1-fence-latch-missing")
        for unit in UNITS:
            state = self.command("/usr/bin/systemctl","show","--property=ActiveState","--value",unit)
            job = self.command("/usr/bin/systemctl","show","--property=Job","--value",unit)
            j.require(state in ("inactive","failed") and job in ("","0"),
                      "c1-fence-unit-not-quiescent")
        listeners = self.command("/usr/bin/ss","-H","-ltn","sport = :8080")
        j.require(not listeners, "c1-fence-listener-present")

    def close(self, transaction):
        self.seal(transaction)
        self.command("/usr/bin/systemctl","stop",*UNITS)
        self.verify_closed(transaction)

    def reopen(self, transaction, *, validate_terminal):
        # Only the caller's exact terminal evidence may authorize reopening.
        # If validation or stop fails, the latch remains. If starting fails,
        # restore the latch and stop the partially reopened units.
        self.verify_closed(transaction)
        validate_terminal()
        self.path.unlink()
        self.sync()
        try:
            self.command("/usr/bin/systemctl","start",SOCKET)
            state = self.command("/usr/bin/systemctl","show","--property=ActiveState","--value",SOCKET)
            j.require(state == "active", "c1-fence-socket-not-active")
            listeners = self.command("/usr/bin/ss","-H","-ltn","sport = :8080")
            j.require(len(listeners.splitlines()) == 1 and "127.0.0.1:8080" in listeners.split(),
                      "c1-fence-loopback-listener-unverified")
        except Exception:
            self.close(transaction)
            raise
