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


def require(ok, message="Rejected"):
    if not ok:
        raise ValueError(message)


def now_utc():
    return issuer.utcnow()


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


def verify_candidate(issued_dir, staging, expected_ca_pin=None, now=None,
                     key_override=None):
    issued_dir = Path(issued_dir)
    ca = x509.load_pem_x509_certificate(
        issuer.read_bounded(issued_dir / "ca.pem"))
    leaf = x509.load_pem_x509_certificate(
        issuer.read_bounded(issued_dir / "leaf.pem"))
    crl = x509.load_pem_x509_crl(issuer.read_bounded(issued_dir / "crl.pem"))
    info = issuer.validate_leaf(leaf, ca, now=now, crl=crl, pin=expected_ca_pin)
    issued_receipt = None
    rp = issued_dir / "receipt.json"
    if os.path.lexists(rp):
        issued_receipt = json.loads(issuer.read_bounded(rp).decode())
        require(issued_receipt.get("leaf_sha256") == info["leaf_sha256"]
                and issued_receipt.get("ca_sha256") == info["ca_sha256"],
                "Issued receipt mismatch")
    key = key_override or load_staged_key(staging)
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


@contextmanager
def install_lock(dest):
    dest = Path(dest)
    issuer.ensure_private_dir(dest.parent)
    lockpath = dest.parent / ".reader-pki-install.lock"
    fd = os.open(lockpath, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        elif os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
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
                       expected_ca_pin=None, journal=None, now=None,
                       fault=lambda phase: None):
    require(OP_RE.match(op_id or ""), "op_id")
    dest = Path(dest)
    jpath = journal_path(dest, journal)
    info = verify_candidate(issued_dir, staging, expected_ca_pin=expected_ca_pin,
                            now=now)
    key = load_staged_key(staging)
    bundle = {
        "ca.pem": issuer.read_bounded(Path(issued_dir) / "ca.pem"),
        "crl.pem": issuer.read_bounded(Path(issued_dir) / "crl.pem"),
        "client/client.pem": issuer.read_bounded(Path(issued_dir) / "leaf.pem"),
        "client/client.key": issuer.key_pem(key),
    }
    receipt = {"schema": "bakata-reader-pki-leaf-receipt-v1", "op_id": op_id,
               "approval_ref": approval_ref,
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
    hashes = _tree_hashes(bundle)
    journal_doc = {"schema": JOURNAL_SCHEMA, "op_id": op_id,
                   "approval_ref": approval_ref, "phase": "prepared",
                   "dest": str(dest), "files_sha256": hashes,
                   "leaf_serial": info["leaf_serial"],
                   "ca_sha256": info["ca_sha256"], "activation": False}
    issuer.ensure_private_dir(dest.parent)
    cand = prev = None
    published = False
    with install_lock(dest):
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
           "approval_ref": approval_ref, "leaf_serial": info["leaf_serial"],
           "leaf_sha256": info["leaf_sha256"], "ca_sha256": info["ca_sha256"],
           "pair_ok": True, "chain_ok": True, "activation": False,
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


def reconcile(dest, staging=None, journal=None, expected_ca_pin=None, now=None):
    dest = Path(dest)
    doc = read_journal(dest, journal)
    staging_key = staging is not None and os.path.lexists(stage_key(staging))
    dest_ok = _dest_matches(dest, doc) if doc else False
    if doc and doc["phase"] == "published" and dest_ok:
        state = "READER_RECONCILED_PUBLISHED"
    elif doc and doc["phase"] == "prepared":
        require(OP_RE.match(doc.get("op_id") or ""), "Journal op_id")
        cand = dest.parent / (".candidate-" + doc["op_id"])
        if os.path.lexists(cand):
            _remove_tree(cand)
        state = "READER_RECONCILED_PREPARED_CLEANUP" if not dest_ok else \
            "READER_RECONCILED_PUBLISHED"
        if dest_ok:
            state = "READER_RECONCILED_PUBLISHED"
    elif staging_key:
        state = "READER_STAGING_LOST_OR_PENDING"
    else:
        state = "READER_NO_INSTALL"
    return {"state": state, "journal": doc,
            "staging_key_present": bool(staging_key),
            "dest_matches_journal": dest_ok,
            "action_required": ("none" if state.endswith("PUBLISHED")
                                else "reconcile-or-revoke-before-reissue"
                                if staging_key else "reissue-fresh-csr"),
            "activation": False, "aws_calls": 0, "provider_calls": 0}


def _dest_matches(dest, doc):
    if not doc or not os.path.lexists(dest):
        return False
    try:
        for rel, want in doc["files_sha256"].items():
            got = hashlib.sha256(issuer.read_bounded(Path(dest) / rel)).hexdigest()
            if got != want:
                return False
        return True
    except Exception:
        return False


def retire(dest, op_id, journal=None, now=None):
    require(OP_RE.match(op_id or ""), "op_id")
    dest = Path(dest)
    require(os.path.lexists(dest), "Nothing installed to retire")
    with install_lock(dest):
        retired = dest.parent / (".retired-" + op_id)
        require(not os.path.lexists(retired), "Retired tree exists")
        os.rename(dest, retired)
        issuer.syncdir(dest.parent)
        validated = _validated_install_tree(dest.parent, "retired", op_id)
        keyp = validated / "client/client.key"
        if os.path.lexists(keyp):
            safe_temp_guard.assert_safe_regular_file(
                keyp, expected_parent=validated / "client",
                expected_name="client.key")
            if os.name == "posix":
                os.chmod(keyp, 0o600)
            with open(keyp, "r+b") as s:
                s.seek(0)
                s.write(os.urandom(os.path.getsize(keyp)))
                s.flush()
                os.fsync(s.fileno())
            safe_temp_guard.safe_unlink_regular_file(
                keyp, expected_parent=validated / "client",
                expected_name="client.key")
            issuer.syncdir(keyp.parent)
        _remove_tree(retired)
        issuer.syncdir(dest.parent)
    return {"state": "READER_GENERATION_RETIRED", "op_id": op_id,
            "retired_at": issuer.trunc(now or now_utc()).isoformat(),
            "activation": False, "aws_calls": 0, "provider_calls": 0}


def check_expiry(dest, now=None, warn_days=30):
    dest = Path(dest)
    now = issuer.trunc(now or now_utc())
    ca = x509.load_pem_x509_certificate(issuer.read_bounded(dest / "ca.pem"))
    leaf = x509.load_pem_x509_certificate(
        issuer.read_bounded(dest / "client/client.pem"))
    crl = x509.load_pem_x509_crl(issuer.read_bounded(dest / "crl.pem"))
    _, ca_end = issuer.validity(ca)
    _, leaf_end = issuer.validity(leaf)
    _, crl_next = issuer.crl_validity(crl)
    alerts = []
    for subject, end in (("ca", ca_end), ("leaf", leaf_end), ("crl", crl_next)):
        if end - now <= issuer.timedelta(days=int(warn_days)):
            alerts.append({"subject": subject, "not_after": end.isoformat(),
                           "days_remaining": (end - now).days})
    return {"state": "READER_HOST_EXPIRY_CHECK", "alert_count": len(alerts),
            "alerts": alerts, "ca_sha256": issuer.fingerprint(ca),
            "leaf_serial": issuer.serial_hex(leaf.serial_number),
            "activation": False, "aws_calls": 0, "provider_calls": 0}


def verify_installed(dest, expected_ca_pin=None, now=None):
    dest = Path(dest)
    ca = x509.load_pem_x509_certificate(issuer.read_bounded(dest / "ca.pem"))
    leaf = x509.load_pem_x509_certificate(
        issuer.read_bounded(dest / "client/client.pem"))
    crl = x509.load_pem_x509_crl(issuer.read_bounded(dest / "crl.pem"))
    info = issuer.validate_leaf(leaf, ca, now=now, crl=crl, pin=expected_ca_pin)
    keyp = dest / "client/client.key"
    key = serialization.load_pem_private_key(issuer.read_bounded(keyp),
                                             password=None)
    require(issuer.spki_der(key.public_key())
            == issuer.spki_der(leaf.public_key()), "Installed pair mismatch")
    info["pair_ok"] = True
    return {"state": "READER_INSTALLED_VERIFY_OK", **info,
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
    sp.add_argument("--expected-ca-pin")
    sp = sub.add_parser("install")
    sp.add_argument("--dest", type=Path, required=True)
    sp.add_argument("--issued", type=Path, required=True)
    sp.add_argument("--staging", type=Path, required=True)
    sp.add_argument("--operation", required=True)
    sp.add_argument("--approval-ref"); sp.add_argument("--expected-ca-pin")
    sp.add_argument("--journal", type=Path)
    sp = sub.add_parser("verify")
    sp.add_argument("--dest", type=Path, required=True)
    sp.add_argument("--expected-ca-pin")
    sp = sub.add_parser("reconcile")
    sp.add_argument("--dest", type=Path, required=True)
    sp.add_argument("--staging", type=Path); sp.add_argument("--journal", type=Path)
    sp = sub.add_parser("retire")
    sp.add_argument("--dest", type=Path, required=True)
    sp.add_argument("--operation", required=True)
    sp = sub.add_parser("check-expiry")
    sp.add_argument("--dest", type=Path, required=True)
    sp.add_argument("--warn-days", type=int, default=30)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "csr":
            out = generate_csr(args.staging, args.operation,
                               approval_ref=args.approval_ref)
        elif args.cmd == "verify-candidate":
            info = verify_candidate(args.issued, args.staging,
                                    expected_ca_pin=args.expected_ca_pin)
            info.pop("issued_receipt", None)
            out = {"state": "READER_CANDIDATE_VERIFY_OK", **info,
                   "activation": False, "aws_calls": 0, "provider_calls": 0}
        elif args.cmd == "install":
            out = publish_generation(args.dest, args.issued, args.staging,
                                     args.operation,
                                     approval_ref=args.approval_ref,
                                     expected_ca_pin=args.expected_ca_pin,
                                     journal=args.journal)
        elif args.cmd == "verify":
            out = verify_installed(args.dest,
                                   expected_ca_pin=args.expected_ca_pin)
        elif args.cmd == "reconcile":
            out = reconcile(args.dest, staging=args.staging, journal=args.journal)
        elif args.cmd == "retire":
            out = retire(args.dest, args.operation)
        elif args.cmd == "check-expiry":
            out = check_expiry(args.dest, warn_days=args.warn_days)
        else:
            raise ValueError("unknown command")
    except ValueError as e:
        print(json.dumps({"state": "READER_INSTALL_REJECTED",
                          "error": str(e)}, sort_keys=True))
        return 2
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
