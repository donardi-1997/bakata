#!/usr/bin/env python3
"""Host-side candidate generation and generation publication for the reader
PKI (design D4/A6.2 alternative (ii), piece 2). No AWS, no Dropi, no services:
nothing here enables profiles, starts units or calls any remote API.

Flow: generate_csr (fresh candidate key in a private staging dir) -> issuer
signs offline -> verify_candidate -> publish_generation (atomic whole-tree
swap with installer journal + rollback) -> reconcile/retire/check_expiry.
A lost staging is reconciled, never silently regenerated: the consumed
serial/op_id must be reconciled or revoked by the issuer before reissuing.
Destructive cleanup only ever removes exact operation trees
(``.candidate-<op_id>`` / ``.previous-<op_id>`` / ``.retired-<op_id>`` beside
the destination, or the destination of the publish in flight) after shape
validation through safe_temp_guard; the caller-supplied staging directory
itself is never deleted here.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import research_reader_pki as issuer
import safe_temp_guard

try:
    import fcntl
except ImportError:  # Windows test host
    fcntl = None

JOURNAL_SCHEMA = "bakata-reader-pki-install-journal-v1"
OP_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
APPROVAL_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
# Exact host destination and reader-material ownership (B5). The runtime
# reader is root: services/intelligence/intelligence/
# research_reader_identity.py:23 fixes PKI=/etc/bakata/research/
# reader-identity/client; :30-35 requires uid/gid 0 and nlink=1 files;
# :39-44 requires euid 0 with 0700 dirs and 0400 client.pem/client.key;
# :47-51 requires every ancestor uid 0 without group/other write. No
# template fixes a non-root file uid/gid for the reader material.
PROD_DEST = issuer.READER_DEST
READER_UID = 0
READER_GID = 0
DEST_FILE_MODES = {"ca.pem": 0o400, "crl.pem": 0o400,
                   "client/client.pem": 0o400, "client/client.key": 0o400,
                   "client/leaf-receipt.json": 0o400}


def require(ok, message="Rejected"):
    if not ok:
        raise ValueError(message)


def now_utc():
    return issuer.utcnow()


def _same_dest(dest, expected_dest):
    return Path(os.path.abspath(dest)) == Path(
        os.path.abspath(expected_dest))


def _lstat_require(path, what):
    try:
        return os.lstat(path)
    except OSError:
        raise ValueError("%s missing: %s" % (what, path))


def _assert_dir(path, mode=None, uid=None, gid=None, exact_mode=False):
    st = _lstat_require(path, "Host directory")
    require(stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode),
            "Host path is not a real directory: %s" % path)
    if uid is not None:
        require(st.st_uid == uid, "Host directory uid mismatch: %s" % path)
    if gid is not None:
        require(st.st_gid == gid, "Host directory gid mismatch: %s" % path)
    if exact_mode:
        require(stat.S_IMODE(st.st_mode) == mode,
                "Host directory mode mismatch: %s" % path)
    else:
        require(not st.st_mode & 0o022,
                "Host ancestor group/other writable: %s" % path)
    return st


def _research_root_mode_ok(path, mode):
    """CORTE-4 mode contract for the production research root.

    ``/etc/bakata/research`` itself must be exactly 0700 (installer and
    controller issuance agree with validator I3), even though other
    ancestors of the reader destination only require no group/other
    write. Every other path is unconstrained by this helper, so fixture
    destinations are unaffected.
    """
    if Path(path).as_posix() != "/etc/bakata/research":
        return True
    return mode == 0o700


def _assert_regular(path, mode=None, uid=None, gid=None):
    st = _lstat_require(path, "Host file")
    require(stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode),
            "Host path is not a regular file: %s" % path)
    require(st.st_nlink == 1, "Host file nlink != 1: %s" % path)
    if mode is not None:
        require(stat.S_IMODE(st.st_mode) == mode,
                "Host file mode mismatch: %s" % path)
    if uid is not None:
        require(st.st_uid == uid, "Host file uid mismatch: %s" % path)
    if gid is not None:
        require(st.st_gid == gid, "Host file gid mismatch: %s" % path)
    return st


def assert_host_preconditions(dest, expected_dest=PROD_DEST,
                              expected_uid=READER_UID,
                              expected_gid=READER_GID, ancestor_root=None,
                              require_tree=False):
    """Exact-destination, ancestor and tree assertions (B5).

    dest must equal the expected destination exactly (production default
    /etc/bakata/research/reader-identity). On POSIX every ancestor from
    ancestor_root (default: the filesystem root in production) down to the
    destination parent must be a real non-symlink directory owned by
    expected_uid/expected_gid with no group/other write, verified by
    stat. With require_tree, the destination and client/ must be exactly
    0700 and every allowlisted file a regular non-symlink nlink=1 0400
    file with the expected owners, with no unexpected tree entries.

    Fixture callers pass expected_dest/expected_uid/expected_gid/
    ancestor_root for their disposable tree through the Python API only;
    the CLI exposes no override (production pinning is the default).
    On non-POSIX hosts ownership/mode assertions are skipped (the test
    host cannot credibly assert them); type/symlink checks still apply
    via the exact-destination comparison.
    """
    dest = Path(dest)
    require(dest.is_absolute(), "Destination must be absolute")
    require(_same_dest(dest, expected_dest),
            "Destination outside allowlist (expected %s)" % expected_dest)
    if os.name != "posix":
        if os.path.lexists(dest):
            issuer.refuse_symlink(dest)
        return True
    root = Path(ancestor_root) if ancestor_root is not None else Path("/")
    start = dest if require_tree else dest.parent
    chain = []
    current = start
    while True:
        chain.append(current)
        if current == root:
            break
        if current.parent == current:
            break
        current = current.parent
    require(chain[-1] == root,
            "ancestor_root is not an ancestor of the destination")
    for anc in chain:
        is_dest = require_tree and anc == dest
        anc_st = _assert_dir(anc, mode=0o700 if is_dest else None,
                             uid=expected_uid, gid=expected_gid,
                             exact_mode=is_dest)
        require(_research_root_mode_ok(anc, stat.S_IMODE(anc_st.st_mode)),
                "Production research root must be exactly 0700: %s" % anc)
    if not require_tree and os.path.lexists(dest):
        st = _lstat_require(dest, "Host destination")
        require(stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode),
                "Destination is not a real directory")
    if require_tree:
        _assert_dir(dest / "client", mode=0o700, uid=expected_uid,
                    gid=expected_gid, exact_mode=True)
        require(set(os.listdir(dest)) == {"ca.pem", "crl.pem", "client"},
                "Unexpected entries in destination tree")
        require(set(os.listdir(dest / "client"))
                == {"client.pem", "client.key", "leaf-receipt.json"},
                "Unexpected entries in client tree")
        for rel, mode in DEST_FILE_MODES.items():
            _assert_regular(dest / rel, mode=mode, uid=expected_uid,
                            gid=expected_gid)
    return True


def stage_key(staging):
    return Path(staging) / "client.key"


def stage_csr(staging):
    return Path(staging) / "client.csr"


def stage_receipt(staging):
    return Path(staging) / "csr-receipt.json"


def generate_csr(staging, op_id, approval_ref=None, now=None):
    """Fresh candidate key + CSR; refuses an existing staging (reconcile first)."""
    require(OP_RE.match(op_id or ""), "op_id")
    staging = Path(staging)
    if os.path.lexists(staging):
        raise ValueError("Staging exists; reconcile before regenerating")
    issuer.ensure_private_dir(staging)
    key = ec.generate_private_key(ec.SECP256R1())
    issuer.write_new(stage_key(staging), issuer.key_pem(key), 0o400)
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(issuer.name(issuer.LEAF_CN))
           .sign(key, issuer.hashes.SHA256()))
    info = issuer.validate_csr(csr)
    issuer.write_new(stage_csr(staging), csr.public_bytes(
        serialization.Encoding.PEM), 0o600)
    receipt = {"schema": "bakata-reader-pki-csr-v1", "op_id": op_id,
               "approval_ref": approval_ref, "cn": issuer.LEAF_CN,
               "curve": "P-256", "csr_sha256": info["csr_sha256"],
               "leaf_spki_sha256": info["leaf_spki_sha256"],
               "created_at": issuer.trunc(now or now_utc()).isoformat(),
               "activation": False, "aws_calls": 0, "provider_calls": 0}
    issuer.write_new(stage_receipt(staging),
                     json.dumps(receipt, sort_keys=True).encode() + b"\n", 0o600)
    return receipt


def load_staged_key(staging):
    p = stage_key(staging)
    require(os.path.lexists(p), "Staging key missing; reconcile, do not regenerate")
    return serialization.load_pem_private_key(
        issuer.read_bounded(p), password=None)


def _validate_issued_receipt(issued_dir, info, expected_ca_pin,
                             expected_crl_number, expected_issue_op_id=None):
    """B4: the issuance receipt is required and fully validated pre-install."""
    issued_dir = Path(issued_dir)
    rp = issued_dir / "receipt.json"
    require(os.path.lexists(rp), "Issued receipt required before install")
    receipt = json.loads(issuer.read_bounded(rp).decode())
    require(receipt.get("schema") == "bakata-reader-pki-receipt-v1",
            "Issued receipt schema")
    require(receipt.get("state") == "READER_LEAF_ISSUED",
            "Issued receipt state")
    require(receipt.get("ca_sha256") == str(expected_ca_pin).lower()
            == info["ca_sha256"], "Issued receipt CA pin mismatch")
    require(receipt.get("leaf_sha256") == info["leaf_sha256"],
            "Issued receipt leaf fingerprint mismatch")
    require(receipt.get("leaf_serial") == info["leaf_serial"],
            "Issued receipt serial mismatch")
    require(receipt.get("leaf_spki_sha256") == info["leaf_spki_sha256"],
            "Issued receipt SPKI mismatch")
    require(isinstance(receipt.get("generation"), int)
            and receipt["generation"] >= 1, "Issued receipt generation")
    require(OP_RE.match(receipt.get("op_id") or ""),
            "Issued receipt op_id")
    if expected_issue_op_id is not None:
        require(receipt["op_id"] == expected_issue_op_id,
                "Issued receipt op_id mismatch")
    require(APPROVAL_RE.match(receipt.get("approval_ref") or ""),
            "Issued receipt approval_ref")
    # Exact CRL number bound by the receipt, and >= the pinned floor.
    require(receipt.get("crl_number") == info["crl_number"],
            "Issued receipt CRL number mismatch with CRL file")
    require(int(receipt["crl_number"]) >= int(expected_crl_number),
            "Issued receipt CRL number below pinned floor")
    return receipt


def verify_candidate(issued_dir, staging, now=None, key_override=None, *,
                     expected_ca_pin, expected_crl_number,
                     expected_issue_op_id=None, expected_uid=None,
                     expected_gid=None):
    """Pinned candidate verification (B4/B5); receipt and CRL are mandatory."""
    issuer.require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    issued_dir = Path(issued_dir)
    ca = x509.load_pem_x509_certificate(
        issuer.read_bounded(issued_dir / "ca.pem"))
    leaf = x509.load_pem_x509_certificate(
        issuer.read_bounded(issued_dir / "leaf.pem"))
    crl = x509.load_pem_x509_crl(issuer.read_bounded(issued_dir / "crl.pem"))
    info = issuer.validate_leaf(leaf, ca, now=now, crl=crl,
                                pin=expected_ca_pin,
                                expected_crl_number=expected_crl_number,
                                require_crl=True)
    issued_receipt = _validate_issued_receipt(
        issued_dir, info, expected_ca_pin, expected_crl_number,
        expected_issue_op_id=expected_issue_op_id)
    if key_override is not None:
        key = key_override
    else:
        if os.name == "posix":
            _assert_regular(stage_key(staging), mode=0o400,
                            uid=expected_uid, gid=expected_gid)
        key = load_staged_key(staging)
    require(issuer.spki_der(key.public_key())
            == issuer.spki_der(leaf.public_key()), "Candidate key pair mismatch")
    info["pair_ok"] = True
    info["issued_receipt"] = issued_receipt
    return info


def _tree_hashes(files):
    return {n: hashlib.sha256(raw).hexdigest() for n, raw in files.items()}


def _build_candidate_tree(dest_parent, op_id, bundle):
    cand = dest_parent / (".candidate-" + op_id)
    require(not os.path.lexists(cand), "Candidate tree exists")
    issuer.ensure_private_dir(cand)
    client_dir = cand / "client"
    issuer.ensure_private_dir(client_dir)
    for rel, raw in bundle.items():
        target = cand / rel
        issuer.refuse_symlink(target)
        issuer.write_new(target, raw, 0o400)
    issuer.syncdir(client_dir)
    issuer.syncdir(cand)
    return cand


def _ensure_dest_parent(parent, expected_uid=None, expected_gid=None):
    """Ensure the destination parent without demanding exactly 0700 (adj. 2).

    HOST-FACTS / runtime contract: ancestors of the reader destination
    may pre-exist at 0755 root:root; only the destination tree itself
    must be 0700 -- with one CORTE-4 exception: the production research
    root ``/etc/bakata/research`` itself must be exactly 0700 here too
    (created 0700 when missing, demanded 0700 when present), matching
    the controller issuer and validator I3. So: create the parent at
    0700 when missing; when it exists, accept it as a real non-symlink
    directory with the expected owners and no group/other write bits
    (``mode & 0o022 == 0``) -- 0755 and 0700 both pass, 0777 does not.
    When ``expected_uid``/``expected_gid`` are not threaded by the caller
    (reconcile/retire/sweep), the effective uid/gid of this process is
    the expected owner (root in production). The full ancestor chain
    incl. owners is re-asserted by ``assert_host_preconditions``.
    """
    parent = Path(parent)
    issuer.refuse_symlink(parent)
    if not os.path.lexists(parent):
        issuer.ensure_private_dir(parent)
        return parent
    st = os.lstat(parent)
    require(stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode),
            "Install destination parent is not a real directory: %s" % parent)
    if os.name == "posix":
        require(not st.st_mode & 0o022,
                "Install destination parent group/other writable: %s" % parent)
        want_uid = expected_uid
        if want_uid is None and hasattr(os, "geteuid"):
            want_uid = os.geteuid()
        if want_uid is not None:
            require(st.st_uid == want_uid,
                    "Install destination parent uid mismatch: %s" % parent)
        want_gid = expected_gid
        if want_gid is None and hasattr(os, "getegid"):
            want_gid = os.getegid()
        if want_gid is not None:
            require(st.st_gid == want_gid,
                    "Install destination parent gid mismatch: %s" % parent)
        require(_research_root_mode_ok(parent, stat.S_IMODE(st.st_mode)),
                "Production research root must be exactly 0700: %s" % parent)
    return parent


@contextmanager
def install_lock(dest, blocking=True, expected_uid=None, expected_gid=None):
    """Exclusive install lock; non-blocking callers fail closed (B6).

    publish uses the blocking form; reconcile/sweep use blocking=False so a
    concurrent install makes them reject immediately instead of racing or
    waiting on an opaque stale transaction. The lock file lives in the
    destination parent, ensured per :func:`_ensure_dest_parent` (0700 if
    created here; a pre-existing 0755-style ancestor is accepted).
    """
    dest = Path(dest)
    _ensure_dest_parent(dest.parent, expected_uid=expected_uid,
                        expected_gid=expected_gid)
    lockpath = dest.parent / ".reader-pki-install.lock"
    lock_flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lockpath, lock_flags, 0o600)
    try:
        if fcntl is not None:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            try:
                fcntl.flock(fd, flags)
            except OSError:
                raise ValueError(
                    "Install lock held by another operation; refusing to race")
        elif os.name == "nt":
            import msvcrt
            code = msvcrt.LK_LOCK if blocking else getattr(
                msvcrt, "LK_NBLCK", msvcrt.LK_LOCK)
            try:
                msvcrt.locking(fd, code, 1)
            except OSError:
                raise ValueError(
                    "Install lock held by another operation; refusing to race")
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


def journal_path(dest, journal=None):
    if journal is not None:
        return Path(journal)
    return Path(dest).parent / "reader-pki-journal.json"


def publish_generation(dest, issued_dir, staging, op_id, approval_ref=None,
                       journal=None, now=None, fault=lambda phase: None, *,
                       expected_ca_pin, expected_crl_number,
                       expected_issue_op_id=None, expected_dest=PROD_DEST,
                       expected_uid=READER_UID, expected_gid=READER_GID,
                       ancestor_root=None):
    """Pinned, precondition-asserted whole-tree publication (B4/B5).

    Requires the mandatory CA pin + CRL floor, a fully validated issuance
    receipt and candidate pair (verify_candidate runs first, in this call),
    the exact allowlisted destination, POSIX ancestor/destination
    preconditions, and a consistent journal: a pending `prepared` journal
    for any op blocks a new publication until reconcile resolves it.
    """
    require(OP_RE.match(op_id or ""), "op_id")
    issuer.require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    dest = Path(dest)
    require(dest.is_absolute() and _same_dest(dest, expected_dest),
            "Destination outside allowlist (expected %s)" % expected_dest)
    # SubQ-B2: repo-overlap guard runs before verify/journal/rename.
    assert_dest_not_repo_overlapping(dest)
    jpath = journal_path(dest, journal)
    info = verify_candidate(issued_dir, staging, now=now,
                            expected_ca_pin=expected_ca_pin,
                            expected_crl_number=expected_crl_number,
                            expected_issue_op_id=expected_issue_op_id,
                            expected_uid=expected_uid,
                            expected_gid=expected_gid)
    key = load_staged_key(staging)
    bundle = {
        "ca.pem": issuer.read_bounded(Path(issued_dir) / "ca.pem"),
        "crl.pem": issuer.read_bounded(Path(issued_dir) / "crl.pem"),
        "client/client.pem": issuer.read_bounded(Path(issued_dir) / "leaf.pem"),
        "client/client.key": issuer.key_pem(key),
    }
    receipt = {"schema": "bakata-reader-pki-leaf-receipt-v1", "op_id": op_id,
               "approval_ref": approval_ref, "dest": str(dest),
               "leaf_sha256": info["leaf_sha256"],
               "leaf_serial": info["leaf_serial"],
               "leaf_spki_sha256": info["leaf_spki_sha256"],
               "ca_sha256": info["ca_sha256"],
               "leaf_not_before": info["leaf_not_before"],
               "leaf_not_after": info["leaf_not_after"],
               "crl_number": info["crl_number"],
               "generation_installed_at": issuer.trunc(now or now_utc()).isoformat()}
    bundle["client/leaf-receipt.json"] = json.dumps(
        receipt, sort_keys=True).encode() + b"\n"
    hashes = _public_hashes(_tree_hashes(bundle))
    journal_doc = {"schema": JOURNAL_SCHEMA, "op_id": op_id,
                   "approval_ref": approval_ref, "phase": "prepared",
                   "dest": str(dest), "files_sha256": hashes,
                   "private_key_present": True,
                   "leaf_serial": info["leaf_serial"],
                   "ca_sha256": info["ca_sha256"], "activation": False}
    _ensure_dest_parent(dest.parent, expected_uid=expected_uid,
                        expected_gid=expected_gid)
    cand = prev = None
    published = False
    with install_lock(dest, expected_uid=expected_uid,
                      expected_gid=expected_gid):
        assert_host_preconditions(
            dest, expected_dest=expected_dest, expected_uid=expected_uid,
            expected_gid=expected_gid, ancestor_root=ancestor_root,
            require_tree=False)
        existing = read_journal(dest, journal)
        require(existing is None or existing.get("phase") != "prepared",
                "Pending install journal (prepared, op %s); reconcile "
                "before publishing" % (existing or {}).get("op_id"))
        # Re-assert immediately before the journal write / any rename.
        assert_dest_not_repo_overlapping(dest)
        issuer.write_atomic(
            jpath, json.dumps(journal_doc, sort_keys=True).encode() + b"\n", 0o600)
        fault("journal-prepared")
        try:
            cand = _build_candidate_tree(dest.parent, op_id, bundle)
            fault("candidate-built")
            if os.path.lexists(dest):
                prev = dest.parent / (".previous-" + op_id)
                require(not os.path.lexists(prev), "Previous tree exists")
                os.rename(dest, prev)
                issuer.syncdir(dest.parent)
                fault("previous-set-aside")
            os.rename(cand, dest)
            cand = None
            published = True
            issuer.syncdir(dest.parent)
            fault("dest-published")
            # Verify published tree byte-for-byte before declaring success.
            for rel, raw in bundle.items():
                got = issuer.read_bounded(dest / rel)
                require(got == raw, "Published tree mismatch: " + rel)
            assert_host_preconditions(
                dest, expected_dest=expected_dest,
                expected_uid=expected_uid, expected_gid=expected_gid,
                ancestor_root=ancestor_root, require_tree=True)
            fault("verified")
        except Exception:
            # Roll back the generation: if dest holds the candidate, drop it
            # and restore prev; if prev was set aside and dest missing, restore.
            try:
                if prev is not None and os.path.lexists(prev):
                    if published and os.path.lexists(dest):
                        _remove_dest_tree(dest)
                    os.rename(prev, dest)
                    prev = None
                elif published and os.path.lexists(dest):
                    _remove_dest_tree(dest)
                if cand is not None and os.path.lexists(cand):
                    _remove_tree(cand)
                issuer.syncdir(dest.parent)
            except Exception:
                pass
            raise
        journal_doc["phase"] = "published"
        issuer.write_atomic(
            jpath, json.dumps(journal_doc, sort_keys=True).encode() + b"\n", 0o600)
        fault("journal-published")
        if prev is not None and os.path.lexists(prev):
            _remove_tree(prev)
            issuer.syncdir(dest.parent)
    out = {"state": "READER_GENERATION_PUBLISHED", "op_id": op_id,
           "approval_ref": approval_ref, "dest": str(dest),
           "install_receipt": receipt,
           "leaf_serial": info["leaf_serial"],
           "leaf_sha256": info["leaf_sha256"], "ca_sha256": info["ca_sha256"],
           "pair_ok": True, "chain_ok": True, "activation": False,
           "private_key_present": True,
           "aws_calls": 0, "provider_calls": 0, "files_sha256": hashes}
    return out


_INSTALL_TREE_RE = re.compile(
    r"^\.(candidate|previous|retired)-([A-Za-z0-9._-]{1,64})$")


def _validated_install_tree(parent, kind, op_id):
    """Exact operation-tree shape beside dest: .<kind>-<op_id>, nothing else."""
    require(kind in ("candidate", "previous", "retired"), "Install tree kind")
    require(OP_RE.match(op_id or ""), "op_id")
    parent = Path(parent)
    expected_name = "." + kind + "-" + op_id
    candidate = parent / expected_name
    require(candidate.name == expected_name, "Install tree shape")
    resolved = candidate.resolve(strict=False)
    require(resolved.parent == parent.resolve(strict=False)
            and resolved.name == expected_name, "Install tree shape")
    safe_temp_guard.assert_not_repo_or_system_root(resolved)
    if os.path.lexists(resolved):
        mode = os.lstat(resolved).st_mode
        require(stat.S_ISDIR(mode) and not stat.S_ISLNK(mode),
                "Install tree is not a real directory")
    return resolved


def _remove_tree(path):
    """Remove only an exact install operation tree; reject any other path."""
    if path is None or not str(path).strip():
        raise ValueError("Refusing removal of an empty path")
    path = Path(path)
    match = _INSTALL_TREE_RE.match(path.name)
    require(match is not None, "Refusing removal of a non-install tree")
    validated = _validated_install_tree(path.parent, match.group(1),
                                        match.group(2))
    if os.path.lexists(validated):
        safe_temp_guard.remove_tree_no_follow(validated)


def _remove_dest_tree(dest):
    """Rollback-only removal of exactly the dest handed to this publish."""
    if dest is None or not str(dest).strip():
        raise ValueError("Refusing removal of an empty dest path")
    resolved = Path(dest).resolve(strict=False)
    require(resolved.name not in ("", ".", ".."), "dest")
    safe_temp_guard.assert_not_repo_or_system_root(resolved)
    if os.path.lexists(resolved):
        mode = os.lstat(resolved).st_mode
        require(stat.S_ISDIR(mode) and not stat.S_ISLNK(mode),
                "Dest tree is not a real directory")
        safe_temp_guard.remove_tree_no_follow(resolved)


def read_journal(dest, journal=None):
    p = journal_path(dest, journal)
    if not os.path.lexists(p):
        return None
    doc = json.loads(issuer.read_bounded(p).decode())
    require(doc.get("schema") == JOURNAL_SCHEMA, "Journal schema")
    return doc


def _installed_pair_ok(dest):
    """Public-SPKI pair check for the installed tree (adjustment 6).

    Compares the SPKI DER of ``client/client.key`` with that of
    ``client/client.pem``. Only public-key bytes are ever compared; no
    digest of the private key is computed for storage or export. Any
    missing/unreadable/non-matching material is simply not a valid pair.
    """
    try:
        leaf = x509.load_pem_x509_certificate(
            issuer.read_bounded(Path(dest) / "client/client.pem"))
        key = serialization.load_pem_private_key(
            issuer.read_bounded(Path(dest) / "client/client.key"),
            password=None)
        return issuer.spki_der(key.public_key()) == issuer.spki_der(
            leaf.public_key())
    except Exception:
        return False


def _prepared_dest_validation(dest, doc, expected_ca_pin,
                              expected_crl_number, now):
    """Full prepared-destination accreditation (CORTE-3).

    Returns ``(ok, reason, pair_ok)``. ``ok`` requires, in addition to the
    public-hash match against the prepared journal: the exact tree entry
    set (no stray files), a live SPKI key pair, leaf+CRL validation under
    the pinned CA and CRL floor, and journal/receipt/leaf binding by
    op_id, serial, CA pin and CRL number. Public hashes alone never
    accredit a prepared generation.
    """
    try:
        require(set(os.listdir(dest)) == {"ca.pem", "crl.pem", "client"},
                "destination tree entries drift")
        require(set(os.listdir(dest / "client"))
                == {"client.pem", "client.key", "leaf-receipt.json"},
                "client tree entries drift")
        require(_dest_matches(dest, doc),
                "destination public hashes != prepared journal")
        pair_ok = _installed_pair_ok(dest)
        require(pair_ok, "installed key pair mismatch (SPKI)")
        ca = x509.load_pem_x509_certificate(
            issuer.read_bounded(dest / "ca.pem"))
        leaf = x509.load_pem_x509_certificate(
            issuer.read_bounded(dest / "client/client.pem"))
        crl = x509.load_pem_x509_crl(issuer.read_bounded(dest / "crl.pem"))
        info = issuer.validate_leaf(
            leaf, ca, now=now, crl=crl, pin=expected_ca_pin,
            expected_crl_number=expected_crl_number, require_crl=True)
        require(doc.get("ca_sha256") == str(expected_ca_pin).lower(),
                "prepared journal CA pin mismatch")
        require(doc.get("leaf_serial") == info["leaf_serial"],
                "prepared journal serial mismatch")
        receipt = json.loads(issuer.read_bounded(
            dest / "client/leaf-receipt.json").decode())
        require(receipt.get("schema") == "bakata-reader-pki-leaf-receipt-v1"
                and receipt.get("op_id") == doc.get("op_id")
                and receipt.get("dest") == str(dest)
                and receipt.get("leaf_sha256") == info["leaf_sha256"]
                and receipt.get("leaf_serial") == info["leaf_serial"]
                and receipt.get("ca_sha256") == str(expected_ca_pin).lower()
                and receipt.get("crl_number") == info["crl_number"],
                "installed receipt mismatch with prepared journal")
        return True, "", True
    except Exception as exc:  # fail closed with a static reason class
        reason = str(exc) or exc.__class__.__name__
        return False, reason[:200], _installed_pair_ok(dest)


def reconcile(dest, staging=None, journal=None, now=None, *,
              expected_ca_pin, expected_crl_number,
              expected_dest=PROD_DEST, fault=lambda phase: None):
    """Reconcile under the same exclusive lock as install/publish (B6).

    The lock is taken non-blocking: if an install/publish holds it,
    reconcile rejects immediately instead of racing the swap or blocking
    on a stale transaction. When the journal says published and the
    destination matches it, the installed key pair is re-checked by
    public SPKI (adjustment 6) and the CA pin and CRL floor are also
    checked (a pin/CRL mismatch rejects; reconcile is not a way around
    pinned verify). A published journal whose public files match but
    whose key no longer pairs with the leaf is an explicit divergence,
    never ``PUBLISHED``. A journal in the terminal ``retired`` phase
    (written by :func:`retire`) reconciles as retired, not as a
    perpetual divergence. A ``prepared`` journal is resolved under the
    same lock to a durable terminal phase (CORTE-3): ``published`` only
    after full destination accreditation (SPKI pair, pin/CRL, receipt
    and journal binding), ``aborted`` with the reconciled serial when
    no destination exists, or an explicit blocking divergence when a
    destination is present but does not accredit. The runtime binding
    therefore only ever admits a generation whose journal reached a
    terminal published state under this lock.
    """
    issuer.require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    dest = Path(dest)
    require(dest.is_absolute() and _same_dest(dest, expected_dest),
            "Destination outside allowlist (expected %s)" % expected_dest)
    with install_lock(dest, blocking=False):
        doc = read_journal(dest, journal)
        staging_key = staging is not None and os.path.lexists(
            stage_key(staging))
        dest_ok = _dest_matches(dest, doc) if doc else False
        pair_ok = None
        prepared_resolution = None
        prepared_detail = None
        published_ok = False
        if doc and doc.get("phase") == "published":
            # Public-hash match alone never accredits the private key
            # (SubQ-B3 stores no key digest); the live SPKI pair check
            # is what ties client.key to client.pem (adjustment 6).
            pair_ok = _installed_pair_ok(dest) if dest_ok else False
            published_ok = bool(dest_ok and pair_ok)
        if published_ok:
            ca = x509.load_pem_x509_certificate(
                issuer.read_bounded(dest / "ca.pem"))
            require(issuer.fingerprint(ca)
                    == str(expected_ca_pin).lower(),
                    "Installed CA pin mismatch in reconcile")
            crl = x509.load_pem_x509_crl(
                issuer.read_bounded(dest / "crl.pem"))
            issuer.validate_crl(crl, ca, pin=expected_ca_pin, now=now,
                                expected_crl_number=expected_crl_number)
        if doc and doc["phase"] == "published" and published_ok:
            state = "READER_RECONCILED_PUBLISHED"
        elif doc and doc["phase"] == "published" and not published_ok:
            # Explicit blocking state (SubQ hardening): the journal says a
            # generation was published but the destination is missing or
            # diverges from it (public bytes or key pair). Never collapse
            # this into READER_NO_INSTALL.
            state = "READER_RECONCILED_PUBLISHED_BUT_DEST_DIVERGES"
        elif doc and doc["phase"] == "retired" and not os.path.lexists(dest):
            # Terminal phase written by retire (adjustment 9): a legitimately
            # retired generation is done, not a perpetual divergence. A
            # destination still present under a retired journal is the
            # crash window / external recreation and stays blocking below.
            state = "READER_RECONCILED_RETIRED"
        elif doc and doc["phase"] == "retired":
            state = "READER_RECONCILED_PUBLISHED_BUT_DEST_DIVERGES"
        elif doc and doc["phase"] == "prepared":
            # CORTE-3: never leave a prepared journal dangling and never
            # declare PUBLISHED from public hashes alone. The candidate
            # tree is always cleaned (guarded); the journal then reaches
            # a durable terminal phase -- published only after full
            # SPKI/pin/CRL/receipt accreditation of the destination, or
            # aborted (serial retained) when no destination was ever
            # published. A present-but-divergent destination stays an
            # explicit blocking divergence for retire/supervised repair.
            require(OP_RE.match(doc.get("op_id") or ""), "Journal op_id")
            cand = dest.parent / (".candidate-" + doc["op_id"])
            cleaned = False
            if os.path.lexists(cand):
                _remove_tree(cand)
                issuer.syncdir(dest.parent)
                cleaned = True
            fault("prepared-candidate-cleaned")
            evidence = {"prepared_op_id": doc["op_id"],
                        "candidate_cleaned": cleaned,
                        "dest_matched_prepared_journal": dest_ok,
                        "leaf_serial": doc.get("leaf_serial"),
                        "ca_sha256": doc.get("ca_sha256")}
            if not os.path.lexists(dest):
                pair_ok = False
                evidence["pair_ok"] = False
                doc = dict(doc)
                doc["phase"] = "aborted"
                doc["aborted_at"] = issuer.trunc(now or now_utc()).isoformat()
                doc["abort_reason"] = "prepared-destination-missing"
                doc["reconciled_prepared"] = evidence
                issuer.write_atomic(
                    journal_path(dest, journal),
                    json.dumps(doc, sort_keys=True).encode() + b"\n", 0o600)
                issuer.syncdir(dest.parent)
                fault("prepared-transition-written")
                prepared_resolution = "aborted"
                state = "READER_RECONCILED_PREPARED_ABORTED"
            else:
                ok, reason, pair_ok = _prepared_dest_validation(
                    dest, doc, expected_ca_pin, expected_crl_number, now)
                evidence["pair_ok"] = bool(pair_ok)
                if ok:
                    doc = dict(doc)
                    doc["phase"] = "published"
                    doc["reconciled_prepared"] = evidence
                    issuer.write_atomic(
                        journal_path(dest, journal),
                        json.dumps(doc, sort_keys=True).encode() + b"\n", 0o600)
                    issuer.syncdir(dest.parent)
                    fault("prepared-transition-written")
                    dest_ok = True
                    prepared_resolution = "published"
                    state = "READER_RECONCILED_PUBLISHED"
                else:
                    prepared_detail = reason
                    prepared_resolution = "diverges"
                    state = "READER_RECONCILED_PREPARED_DIVERGES"
        elif staging_key:
            state = "READER_STAGING_LOST_OR_PENDING"
        else:
            state = "READER_NO_INSTALL"
        if state == "READER_RECONCILED_PUBLISHED":
            action_required = "none"
        elif state == "READER_RECONCILED_RETIRED":
            action_required = ("reconcile-or-revoke-before-reissue"
                               if staging_key else "none")
        elif state.endswith("DIVERGES"):
            action_required = ("blocking: journal but destination "
                               "missing/divergent; investigate and "
                               "restore before any window")
        elif state == "READER_RECONCILED_PREPARED_ABORTED":
            action_required = ("reconcile-or-revoke-serial-before-reissue")
        elif staging_key:
            action_required = "reconcile-or-revoke-before-reissue"
        else:
            action_required = "reissue-fresh-csr"
        return {"state": state, "journal": doc, "dest": str(dest),
                "staging_key_present": bool(staging_key),
                "dest_matches_journal": dest_ok,
                "pair_ok": pair_ok,
                "prepared_resolution": prepared_resolution,
                "prepared_detail": prepared_detail,
                "action_required": action_required,
                "activation": False, "aws_calls": 0, "provider_calls": 0}


def assert_dest_not_repo_overlapping(dest):
    """SubQ-B2: reject a destination overlapping any repo/worktree root.

    Symmetric (ancestor or descendant of a root, incl. nested worktrees)
    via safe_temp_guard. Called before any journal write or rename in
    publish/retire, and again inside the lock before the journal write.
    """
    return safe_temp_guard.assert_not_repo_or_system_root(Path(dest))


def _public_hashes(hashes):
    """SubQ-B3: journal/receipts carry public-file hashes only, never the
    private key digest; key presence is recorded as a boolean instead."""
    return {rel: h for rel, h in hashes.items()
            if rel != "client/client.key"}


def _dest_matches(dest, doc):
    if not doc or not os.path.lexists(dest):
        return False
    try:
        # Only public files are compared (SubQ-B3); the key pair itself is
        # accredited by the live public-SPKI pair check (_installed_pair_ok
        # in reconcile, pair check in verify), never by a stored key digest.
        for rel, want in _public_hashes(doc["files_sha256"]).items():
            got = hashlib.sha256(issuer.read_bounded(Path(dest) / rel)).hexdigest()
            if got != want:
                return False
        return True
    except Exception:
        return False


def retire(dest, op_id, journal=None, now=None, expected_dest=PROD_DEST):
    """Retire the live generation and tombstone its journal (adjustment 9).

    After the tree is renamed aside, shredded and removed, the install
    journal (when one exists) is archived under the same lock to the
    terminal phase ``retired`` (recording the retire op/at, keeping the
    publish op and public evidence). A later :func:`reconcile` then
    reports ``READER_RECONCILED_RETIRED`` instead of being stuck forever
    in ``..._PUBLISHED_BUT_DEST_DIVERGES`` for a legitimate retirement.
    The journal is read before any rename, so a malformed journal
    rejects the retirement with the tree untouched.

    SubQ minor note (prepared journal): a ``prepared`` journal is never
    tombstoned blindly. Retirement first reconciles it under the same
    lock -- the exact ``.candidate-<journal_op>`` tree (if any) is
    removed through the guarded tree removal and whether the live
    destination still matches the prepared journal's public hashes is
    recorded -- and only then tombstones, preserving ``previous_phase``
    plus the reconciliation evidence. Any failure before the rename
    leaves the destination untouched. An unknown journal phase likewise
    rejects before any rename.
    """
    require(OP_RE.match(op_id or ""), "op_id")
    dest = Path(dest)
    require(dest.is_absolute() and _same_dest(dest, expected_dest),
            "Destination outside allowlist (expected %s)" % expected_dest)
    # SubQ-B2: guard before the lock/rename; a repo root as dest is refused
    # with the tree untouched at its original path.
    assert_dest_not_repo_overlapping(dest)
    require(os.path.lexists(dest), "Nothing installed to retire")
    retired_at = issuer.trunc(now or now_utc()).isoformat()
    journal_archived = False
    reconciled_prepared = None
    with install_lock(dest):
        assert_dest_not_repo_overlapping(dest)
        doc = read_journal(dest, journal)
        if doc is not None:
            require(doc.get("phase") in ("published", "prepared", "retired"),
                    "Journal phase unknown; reconcile before retiring")
            if doc.get("phase") == "prepared":
                require(OP_RE.match(doc.get("op_id") or ""), "Journal op_id")
                cand = dest.parent / (".candidate-" + doc["op_id"])
                cleaned = False
                if os.path.lexists(cand):
                    _remove_tree(cand)
                    issuer.syncdir(dest.parent)
                    cleaned = True
                reconciled_prepared = {
                    "prepared_op_id": doc["op_id"],
                    "candidate_cleaned": cleaned,
                    "dest_matched_prepared_journal": _dest_matches(dest, doc)}
        retired = dest.parent / (".retired-" + op_id)
        require(not os.path.lexists(retired), "Retired tree exists")
        os.rename(dest, retired)
        issuer.syncdir(dest.parent)
        validated = _validated_install_tree(dest.parent, "retired", op_id)
        keyp = validated / "client/client.key"
        if os.path.lexists(keyp):
            safe_temp_guard.shred_and_unlink_regular_file(
                keyp, expected_parent=validated / "client",
                expected_name="client.key")
            issuer.syncdir(keyp.parent)
        _remove_tree(retired)
        issuer.syncdir(dest.parent)
        if doc is not None:
            doc["previous_phase"] = doc.get("phase")
            if reconciled_prepared is not None:
                doc["reconciled_prepared"] = reconciled_prepared
            doc["phase"] = "retired"
            doc["retire_op_id"] = op_id
            doc["retired_at"] = retired_at
            issuer.write_atomic(
                journal_path(dest, journal),
                json.dumps(doc, sort_keys=True).encode() + b"\n", 0o600)
            issuer.syncdir(dest.parent)
            journal_archived = True
    return {"state": "READER_GENERATION_RETIRED", "op_id": op_id,
            "retired_at": retired_at,
            "reconciled_prepared": reconciled_prepared,
            "journal_archived": journal_archived,
            "journal_phase": "retired" if journal_archived else None,
            "activation": False, "aws_calls": 0, "provider_calls": 0}


def check_expiry(dest, now=None, warn_days=30):
    """Read-only REC-4 expiry report over the installed public tree.

    Reads only ``ca.pem``, ``client/client.pem`` and ``crl.pem`` -- never
    ``client/client.key`` and never the network -- so the daily local
    agenda runs with no unlock. The CRL row is always present (with
    crl_number/next_update_utc), even when no CRL alert fires; a CRL
    without a future nextUpdate (or a missing CRL file, reported with
    ``crl_number=None`` because the host carries no ledger) reports as
    expired instead of rejecting the check. Generation comes
    from the public CA CN suffix (``-gNN``), the only generation marker
    the installed tree carries. All pre-REC-4 fields keep their
    names/meaning; ``identities``/``alert_exit_recommended``/
    ``checked_at_utc``/summary fields are additive. CLI exit semantics:
    0 = completed, nothing actionable; 1 = completed with an actionable
    alert (bucket expired or at/below D-30; JSON still printed);
    2 = rejected. ``warn_days`` is a legacy widening window on top of
    the REC-4 constants in the issuer module.
    """
    dest = Path(dest)
    now = issuer.trunc(now or now_utc())
    ca = x509.load_pem_x509_certificate(issuer.read_bounded(dest / "ca.pem"))
    leaf = x509.load_pem_x509_certificate(
        issuer.read_bounded(dest / "client/client.pem"))
    # Only an absent crl.pem degrades to an expired row (crl_number and
    # next_update both None); a present-but-unreadable/corrupt CRL still
    # rejects exactly as before, as do missing ca.pem/client.pem above.
    crl_next = None
    crl_number = None
    crl_path = dest / "crl.pem"
    if os.path.lexists(crl_path):
        crl = x509.load_pem_x509_crl(issuer.read_bounded(crl_path))
        crl_next = issuer.crl_next_update(crl)
        crl_number = issuer.crl_number_of(crl)
    ca_fp = issuer.fingerprint(ca)
    _, ca_end = issuer.validity(ca)
    _, leaf_end = issuer.validity(leaf)
    try:
        generation = issuer.ca_generation_from_cn(issuer.subject_cn(ca))
    except Exception:
        generation = None
    identities = [
        issuer.expiry_identity(
            "ca", generation=generation, serial=None,
            ca_fingerprint=ca_fp, expires_at=ca_end, now=now),
        issuer.expiry_identity(
            "leaf", generation=generation,
            serial=issuer.serial_hex(leaf.serial_number),
            ca_fingerprint=ca_fp, expires_at=leaf_end, now=now),
        issuer.expiry_identity(
            "crl", generation=generation, serial=None,
            ca_fingerprint=ca_fp, expires_at=crl_next, now=now,
            crl_number=crl_number),
    ]
    identities, alerts, recommended = issuer.finalize_expiry_identities(
        identities, now, warn_days=warn_days)
    return {"state": "READER_HOST_EXPIRY_CHECK", "alert_count": len(alerts),
            "alert_exit_recommended": recommended,
            "alerts": alerts, "identities": identities,
            "checked_at_utc": issuer.iso_z(now),
            "ca_sha256": ca_fp,
            "ca_days_remaining": (ca_end - now).days,
            "leaf_serial": issuer.serial_hex(leaf.serial_number),
            "leaf_days_remaining": (leaf_end - now).days,
            "crl_number": crl_number,
            "crl_next_update_utc": issuer.iso_z(crl_next),
            "crl_days_remaining": ((crl_next - now).days
                                   if crl_next is not None else None),
            "activation": False, "aws_calls": 0, "provider_calls": 0}


def verify_installed(dest, journal=None, now=None, *, expected_ca_pin,
                     expected_crl_number, expected_dest=PROD_DEST,
                     expected_uid=READER_UID, expected_gid=READER_GID,
                     ancestor_root=None):
    """Pinned installed-tree verification (B4/B5).

    Asserts the exact destination, ancestors, modes/owners/nlink and tree
    allowlist, requires client.pem to carry the leaf alone (the CA public
    cert lives separately in ca.pem, never chained into client.pem),
    validates leaf+CRL under the mandatory pin and CRL floor, the key
    pair, and the in-tree install receipt against all of the above.
    """
    issuer.require_pin(expected_ca_pin)
    require(expected_crl_number is not None
            and int(expected_crl_number) >= 1,
            "expected_crl_number required (CRL floor)")
    dest = Path(dest)
    assert_host_preconditions(
        dest, expected_dest=expected_dest, expected_uid=expected_uid,
        expected_gid=expected_gid, ancestor_root=ancestor_root,
        require_tree=True)
    for rel in ("ca.pem", "client/client.pem"):
        raw = issuer.read_bounded(dest / rel)
        require(raw.count(b"BEGIN CERTIFICATE") == 1,
                "%s must contain exactly one certificate" % rel)
    ca = x509.load_pem_x509_certificate(issuer.read_bounded(dest / "ca.pem"))
    leaf = x509.load_pem_x509_certificate(
        issuer.read_bounded(dest / "client/client.pem"))
    require(issuer.fingerprint(leaf) != issuer.fingerprint(ca)
            and leaf.issuer == ca.subject,
            "client.pem must be the leaf under the separate CA, not a chain")
    crl = x509.load_pem_x509_crl(issuer.read_bounded(dest / "crl.pem"))
    info = issuer.validate_leaf(leaf, ca, now=now, crl=crl,
                                pin=expected_ca_pin,
                                expected_crl_number=expected_crl_number,
                                require_crl=True)
    keyp = dest / "client/client.key"
    key = serialization.load_pem_private_key(issuer.read_bounded(keyp),
                                             password=None)
    require(issuer.spki_der(key.public_key())
            == issuer.spki_der(leaf.public_key()), "Installed pair mismatch")
    receipt = json.loads(issuer.read_bounded(
        dest / "client/leaf-receipt.json").decode())
    require(receipt.get("schema") == "bakata-reader-pki-leaf-receipt-v1",
            "Install receipt schema")
    require(receipt.get("dest") == str(dest),
            "Install receipt dest mismatch")
    require(receipt.get("leaf_sha256") == info["leaf_sha256"]
            and receipt.get("leaf_serial") == info["leaf_serial"]
            and receipt.get("ca_sha256") == str(expected_ca_pin).lower()
            and receipt.get("crl_number") == info["crl_number"],
            "Install receipt mismatch with installed tree")
    require(OP_RE.match(receipt.get("op_id") or ""), "Install receipt op_id")
    doc = read_journal(dest, journal)
    if doc is not None:
        require(doc.get("op_id") == receipt["op_id"],
                "Journal op_id mismatch with install receipt")
    info["pair_ok"] = True
    info["dest"] = str(dest)
    info["install_op_id"] = receipt["op_id"]
    return {"state": "READER_INSTALLED_VERIFY_OK", **info,
            "activation": False, "aws_calls": 0, "provider_calls": 0}


def _tree_evidence(tree):
    """Public evidence (hashes/serials/fingerprints) captured pre-shred."""
    evidence = {"files_sha256": {}}
    tree = Path(tree)
    receipt_path = tree / "client/leaf-receipt.json"
    try:
        if os.path.lexists(receipt_path):
            doc = json.loads(issuer.read_bounded(receipt_path).decode())
            for field in ("op_id", "leaf_sha256", "leaf_serial",
                          "ca_sha256", "crl_number"):
                if doc.get(field) is not None:
                    evidence[field] = doc[field]
    except Exception:
        pass
    if "leaf_sha256" not in evidence:
        for rel in ("client/client.pem", "leaf.pem"):
            p = tree / rel
            try:
                if os.path.lexists(p):
                    cert = x509.load_pem_x509_certificate(
                        issuer.read_bounded(p))
                    evidence["leaf_sha256"] = issuer.fingerprint(cert)
                    evidence["leaf_serial"] = issuer.serial_hex(
                        cert.serial_number)
                    break
            except Exception:
                continue
    pending = [tree]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            mode = os.lstat(entry.path).st_mode
            if stat.S_ISDIR(mode) and not stat.S_ISLNK(mode):
                pending.append(Path(entry.path))
            elif stat.S_ISREG(mode):
                # POSIX-relative evidence keys on every platform
                # (adjustment 8): never `client\client.key` on Windows.
                rel = Path(entry.path).relative_to(tree).as_posix()
                try:
                    evidence["files_sha256"][rel] = hashlib.sha256(
                        issuer.read_bounded(Path(entry.path))).hexdigest()
                except Exception:
                    evidence["files_sha256"][rel] = "unreadable"
    return evidence


def _shred_tree(validated):
    """Shred every regular file (O_NOFOLLOW via the guard), unlink, rmdir."""
    dirs, files, links = [], [], []
    pending = [Path(validated)]
    while pending:
        current = pending.pop()
        dirs.append(current)
        with os.scandir(current) as entries:
            for entry in entries:
                mode = os.lstat(entry.path).st_mode
                if stat.S_ISDIR(mode) and not stat.S_ISLNK(mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(mode):
                    files.append(Path(entry.path))
                else:
                    links.append(Path(entry.path))
    for f in files:
        safe_temp_guard.shred_and_unlink_regular_file(
            f, expected_parent=f.parent)
        issuer.syncdir(f.parent)
    for link in links:
        os.unlink(link)  # the link itself; targets are never followed
    for d in reversed(dirs):
        os.rmdir(d)


def list_generations(dest, journal=None, expected_dest=PROD_DEST):
    """Classify sibling operation trees as kept vs orphan (B6, read-only).

    Kept: the live destination generation itself, and candidate/previous
    trees backed by an active (prepared) journal for their op_id.
    Orphan: every other .candidate-/.previous-/.retired-<op_id> tree --
    including a previous tree left by a completed publish and any tree
    whose journal is gone or belongs to another op. Retired trees are
    never kept: retire is a terminal removal, leftovers hold key material.
    """
    dest = Path(dest)
    require(dest.is_absolute() and _same_dest(dest, expected_dest),
            "Destination outside allowlist (expected %s)" % expected_dest)
    parent = dest.parent
    doc = read_journal(dest, journal)
    kept = [{"kind": "live", "op_id": (doc or {}).get("op_id"),
             "path": str(dest), "exists": os.path.lexists(dest),
             "matches_journal": _dest_matches(dest, doc) if doc else False,
             "reason": "live-generation"}]
    orphans = []
    if os.path.lexists(parent):
        for entry in sorted(os.scandir(parent), key=lambda e: e.name):
            match = _INSTALL_TREE_RE.match(entry.name)
            if not match:
                continue
            kind, tree_op = match.group(1), match.group(2)
            mode = os.lstat(entry.path).st_mode
            is_link_tree = stat.S_ISLNK(mode)
            active = (doc is not None and doc.get("phase") == "prepared"
                      and doc.get("op_id") == tree_op)
            item = {"kind": kind, "op_id": tree_op, "path": str(entry.path),
                    "is_symlink": bool(is_link_tree)}
            if active and kind in ("candidate", "previous") and not is_link_tree:
                item["reason"] = "active-journal"
                kept.append(item)
            else:
                item["reason"] = ("symlink-tree" if is_link_tree else
                                  "no-active-journal")
                item["evidence"] = ({} if is_link_tree else
                                    _tree_evidence(Path(entry.path)))
                orphans.append(item)
    return {"dest": str(dest), "journal": doc, "kept": kept,
            "orphans": orphans}


def sweep_orphans(dest, journal=None, now=None, dry_run=False,
                  expected_dest=PROD_DEST):
    """Shred orphan generation trees under the install lock (B6).

    Each orphan regular file (including any private key) is overwritten
    with random bytes and fsynced before unlink (safe_temp_guard), the
    tree is removed without following symlinks, and the parent is
    fsynced. Public evidence (file hashes, leaf/CA fingerprints, serial,
    CRL number) is captured before shredding and returned in the receipt,
    so the record survives the material. The live installed generation
    and candidates with an active journal are never touched.
    """
    dest = Path(dest)
    require(dest.is_absolute() and _same_dest(dest, expected_dest),
            "Destination outside allowlist (expected %s)" % expected_dest)
    with install_lock(dest, blocking=False):
        listing = list_generations(dest, journal=journal,
                                   expected_dest=expected_dest)
        swept = []
        if not dry_run:
            for item in listing["orphans"]:
                tree = Path(item["path"])
                require(not _same_dest(tree, dest),
                        "Refusing to sweep the live destination")
                if item.get("is_symlink"):
                    os.unlink(tree)
                else:
                    validated = _validated_install_tree(
                        dest.parent, item["kind"], item["op_id"])
                    if os.path.lexists(validated):
                        _shred_tree(validated)
                issuer.syncdir(dest.parent)
                swept.append(item)
        return {"state": ("READER_ORPHANS_LISTED" if dry_run else
                          "READER_ORPHANS_SWEPT"),
                "dest": str(dest), "dry_run": bool(dry_run),
                "kept": listing["kept"], "orphans": listing["orphans"],
                "swept": swept,
                "swept_at": issuer.trunc(now or now_utc()).isoformat(),
                "activation": False, "aws_calls": 0, "provider_calls": 0}


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("csr")
    sp.add_argument("--staging", type=Path, required=True)
    sp.add_argument("--operation", required=True)
    sp.add_argument("--approval-ref")
    sp = sub.add_parser("verify-candidate")
    sp.add_argument("--issued", type=Path, required=True)
    sp.add_argument("--staging", type=Path, required=True)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp.add_argument("--expected-issue-op-id")
    sp = sub.add_parser("install")
    sp.add_argument("--dest", type=Path, default=PROD_DEST)
    sp.add_argument("--issued", type=Path, required=True)
    sp.add_argument("--staging", type=Path, required=True)
    sp.add_argument("--operation", required=True)
    sp.add_argument("--approval-ref")
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp.add_argument("--expected-issue-op-id")
    sp.add_argument("--journal", type=Path)
    sp = sub.add_parser("verify")
    sp.add_argument("--dest", type=Path, default=PROD_DEST)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp.add_argument("--journal", type=Path)
    sp = sub.add_parser("reconcile")
    sp.add_argument("--dest", type=Path, default=PROD_DEST)
    sp.add_argument("--staging", type=Path); sp.add_argument("--journal", type=Path)
    sp.add_argument("--expected-ca-pin", required=True)
    sp.add_argument("--expected-crl-number", type=int, required=True)
    sp = sub.add_parser("sweep-orphans")
    sp.add_argument("--dest", type=Path, default=PROD_DEST)
    sp.add_argument("--journal", type=Path); sp.add_argument("--dry-run",
                                                              action="store_true")
    sp = sub.add_parser("retire")
    sp.add_argument("--dest", type=Path, default=PROD_DEST)
    sp.add_argument("--operation", required=True)
    sp = sub.add_parser("check-expiry")
    sp.add_argument("--dest", type=Path, default=PROD_DEST)
    sp.add_argument("--warn-days", type=int, default=30)
    sp.add_argument("--now", type=issuer.parse_now_arg, default=None,
                    help="read-only injected clock (ISO-8601 with offset, "
                         "e.g. 2027-01-01T00:00:00Z); default is real UTC "
                         "now. Actionable alerts exit 1, clean checks 0")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "csr":
            out = generate_csr(args.staging, args.operation,
                               approval_ref=args.approval_ref)
        elif args.cmd == "verify-candidate":
            info = verify_candidate(
                args.issued, args.staging,
                expected_ca_pin=args.expected_ca_pin,
                expected_crl_number=args.expected_crl_number,
                expected_issue_op_id=args.expected_issue_op_id)
            info.pop("issued_receipt", None)
            out = {"state": "READER_CANDIDATE_VERIFY_OK", **info,
                   "activation": False, "aws_calls": 0, "provider_calls": 0}
        elif args.cmd == "install":
            out = publish_generation(
                args.dest, args.issued, args.staging, args.operation,
                approval_ref=args.approval_ref,
                expected_ca_pin=args.expected_ca_pin,
                expected_crl_number=args.expected_crl_number,
                expected_issue_op_id=args.expected_issue_op_id,
                journal=args.journal)
        elif args.cmd == "verify":
            out = verify_installed(args.dest, journal=args.journal,
                                   expected_ca_pin=args.expected_ca_pin,
                                   expected_crl_number=args.expected_crl_number)
        elif args.cmd == "reconcile":
            out = reconcile(args.dest, staging=args.staging,
                            journal=args.journal,
                            expected_ca_pin=args.expected_ca_pin,
                            expected_crl_number=args.expected_crl_number)
        elif args.cmd == "sweep-orphans":
            out = sweep_orphans(args.dest, journal=args.journal,
                                dry_run=args.dry_run)
        elif args.cmd == "retire":
            out = retire(args.dest, args.operation)
        elif args.cmd == "check-expiry":
            out = check_expiry(args.dest, now=args.now,
                               warn_days=args.warn_days)
        else:
            raise ValueError("unknown command")
    except ValueError as e:
        print(json.dumps({"state": "READER_INSTALL_REJECTED",
                          "error": str(e)}, sort_keys=True))
        return 2
    except OSError:
        print(json.dumps({"state": "READER_INSTALL_REJECTED",
                          "error": "operation failed (os error)"},
                         sort_keys=True))
        return 2
    print(json.dumps(out, sort_keys=True))
    if args.cmd == "check-expiry" and out.get("alert_exit_recommended"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
