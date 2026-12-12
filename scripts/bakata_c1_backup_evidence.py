"""Read-only admission of an independently pinned isolated restore receipt.

A receipt proves recovery of these exact bytes, not WordPress bootstrap,
commercial recovery or deployment authorization. No restore is invoked here.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path
import stat

import bakata_c1_host_containment as host
import bakata_c1_swap_journal as j
import bakata_prod_release_executor as outer

SCHEMA = "bakata-prod-checksum-restore-v1"
RECEIPT = "checksum-restore-drill-receipt.json"
FILES = ("database.sql.gz", "wordpress.tar.gz")


def verify(name, manifest_sha, receipt_sha, *, now, fresh):
    j.require(isinstance(name, str) and outer._stamp(name) is not None
              and j.is_id(manifest_sha) and j.is_id(receipt_sha)
              and type(fresh) is bool and isinstance(now, dt.datetime)
              and now.utcoffset() == dt.timedelta(0), "c1-backup-pin-invalid")
    base = outer.BACKUP_ROOT / name
    for parent in (base, *base.parents):
        st = parent.lstat()
        j.require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                  "c1-backup-directory-custody")
    for filename in FILES:
        st = (base / filename).lstat()
        j.require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
                  and stat.S_IMODE(st.st_mode) in (0o400,0o600) and st.st_size > 0,
                  "c1-backup-file-custody")
    if fresh:
        names = sorted(p.name for p in outer.BACKUP_ROOT.iterdir() if outer._stamp(p.name) is not None)
        j.require(bool(names) and names[-1] == name, "c1-backup-not-latest")
    raw = host.read_private(base / "SHA256SUMS", private=True)
    j.require(hashlib.sha256(raw).hexdigest() == manifest_sha, "c1-backup-manifest-drift")
    raw = host.read_private(base / RECEIPT, private=True)
    j.require(hashlib.sha256(raw).hexdigest() == receipt_sha, "c1-backup-receipt-drift")
    receipt = json.loads(raw, object_pairs_hook=j.unique)
    j.require(type(receipt) is dict and set(receipt) == {
        "schema","status","backup","manifest_sha256","captured","database_sha256",
        "wordpress_sha256","restored_file_count","restored_table_count","verified_at",
        "network","wordpress_bootstrapped","production_activated","deployment_authorized"
    } and receipt["schema"] == SCHEMA and receipt["status"] == "verified-disposable-restore"
        and receipt["backup"] == name and receipt["manifest_sha256"] == manifest_sha
        and receipt["network"] == "none" and receipt["wordpress_bootstrapped"] is False
        and receipt["production_activated"] is False and receipt["deployment_authorized"] is False
        and type(receipt["restored_file_count"]) is int and receipt["restored_file_count"] >= 100
        and type(receipt["restored_table_count"]) is int and receipt["restored_table_count"] >= 72,
        "c1-backup-receipt-invalid")
    actual = outer.verify_backup(base, now if fresh else None)
    j.require(all(receipt[k] == actual[k] for k in
                  ("captured","database_sha256","wordpress_sha256")), "c1-backup-receipt-bytes-drift")
    captured = dt.datetime.fromisoformat(actual["captured"])
    verified = dt.datetime.fromisoformat(receipt["verified_at"])
    j.require(captured.utcoffset() == dt.timedelta(0) and verified.utcoffset() == dt.timedelta(0)
              and captured <= verified <= now, "c1-backup-receipt-time-invalid")
    return base
