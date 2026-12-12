"""Pure contracts for the isolated backup restore drill.

Kept separate from bakata_candidate_backup_restore_drill.py, which needs
fcntl and Docker, so receipt selection and metadata guards can be tested on
every platform. Nothing here reads files, executes commands or opens sockets.

The destination never reuses the origin's historical restore receipt name:
an existing origin PASS must not be mistaken for a new destination PASS.
"""
import stat
from pathlib import Path

import bakata_candidate_identity as identity

ORIGIN_RECEIPT = "restore-drill-receipt.json"
DESTINATION_RECEIPT = "restore-drill-receipt.destination.json"
RECEIPTS = (ORIGIN_RECEIPT, DESTINATION_RECEIPT)
RESTORE_SCHEMA_V1 = "bakata-candidate-backup-restore-v1"
RESTORE_SCHEMA_V2 = "bakata-candidate-backup-restore-v2"


def receipt_host(name):
    """A receipt name belongs to exactly one host; there is no shared name."""
    if name == ORIGIN_RECEIPT:
        return identity.ORIGIN
    if name == DESTINATION_RECEIPT:
        return identity.DESTINATION
    raise ValueError("unreviewed-restore-receipt")


def receipt_name(running):
    """Origin keeps its historical name; destination uses a distinct one."""
    running = identity.host(running) if isinstance(running, str) else running
    if running is identity.ORIGIN:
        return ORIGIN_RECEIPT
    if running is identity.DESTINATION:
        return DESTINATION_RECEIPT
    raise ValueError("unreviewed-host-identity")


def receipt_path(base, running):
    return Path(base) / receipt_name(running)


def require_new_receipt(path):
    """Never overwrite or follow an existing receipt, including a symlink."""
    path = Path(path)
    if path.exists() or path.is_symlink():
        raise ValueError("restore-drill-already-recorded")


def require_root(euid):
    """Exact integer zero; booleans and missing euid fail closed."""
    if type(euid) is not int or euid != 0:
        raise ValueError("wrong-candidate-or-backup-name")


def lock_metadata(info):
    """Existing operations lock: root, regular, one link, exact 0600."""
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError("unsafe-operations-lock")


def backup_root_metadata(info):
    """Backup root matches the producer: root-owned directory, exact 0700."""
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("unsafe-backup-directory")


def private_entry(info):
    """Root-owned file or directory without group/other access.

    Regular files must have one link. A directory's link count includes its
    subdirectories, so it is not a hardlink signal there.
    """
    if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("unsafe-backup-entry")
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink != 1:
            raise ValueError("unsafe-backup-entry")
        return "file"
    raise ValueError("unsafe-backup-entry")


def receipt_metadata(info):
    if private_entry(info) != "file" or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("unsafe-backup-receipt")


def backup_file_metadata(info):
    if private_entry(info) != "file":
        raise ValueError("backup-bytes-mismatch")


def require_scheduler_disabled(value):
    """DISABLED cannot be re-enabled at runtime; OFF could be.

    A dump that tries SET GLOBAL event_scheduler=ON must never pass the
    post-import gate, even inside the disposable container.
    """
    if not isinstance(value, bytes) or value.strip() != b"DISABLED":
        raise ValueError("event-scheduler-not-disabled")


def receipt_binding(backup_candidate, name, restore):
    """Bind one restore receipt to its backup producer and receipt name.

    The restore source must be the backup candidate. The receipt name fixes
    the only host that may have written it. v1 has no host field, so it is
    valid only as the historical origin PASS. Old and new PASS never mix.
    """
    source = identity.candidate(backup_candidate)
    expected = receipt_host(name)
    if not isinstance(restore, dict):
        raise ValueError("invalid-restore-receipt")
    schema = restore.get("schema")
    if schema == RESTORE_SCHEMA_V1:
        identity.legacy_restore(restore.get("candidate"))
        if source is not identity.ORIGIN or expected is not identity.ORIGIN:
            raise ValueError("restore-receipt-source-mismatch")
        return identity.ORIGIN, identity.ORIGIN
    if schema != RESTORE_SCHEMA_V2:
        raise ValueError("invalid-restore-receipt")
    if restore.get("source_candidate") != source.candidate:
        raise ValueError("restore-receipt-source-mismatch")
    pair_source, running = identity.receipt_pair(
        restore.get("source_candidate"), restore.get("restore_candidate"),
        restore.get("restore_hostname"))
    if running is not expected:
        raise ValueError("restore-receipt-host-mismatch")
    return pair_source, running
