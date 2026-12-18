"""Owner signature verification for a fresh Host Agent claim.

The production trust source is root custody only: the key registry, a signed
head anchor (outside the restorable set), and a root-written trust floor
(registry digest, ``updated_at`` floor, anchor max age, host epoch and
per-key sequence watermark). Before *every* fresh claim the anchor is
verified against the registry just read, so a restored older registry, a
registry whose revocations were removed, or a stale/absent anchor refuses the
claim instead of silently using the registry the approval travelled with.
"""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import stat

import host_agent_catalog as catalog
import host_agent_ed25519 as ed25519
import host_agent_envelope as envelope

SCHEMA = "bakata-host-agent-signed-approval-v1"
PURPOSE = "owner-authorization"
CUSTODY_DIR = Path("/etc/bakata/host-agent")
REGISTRY_PATH = CUSTODY_DIR / "owner-keys.json"
ANCHOR_PATH = CUSTODY_DIR / "owner-anchor.json"
PREVIOUS_ANCHOR_PATH = CUSTODY_DIR / "owner-anchor-previous.json"
TRUST_PATH = CUSTODY_DIR / "owner-trust.json"
TRUST_SCHEMA = "bakata-host-agent-owner-trust-v1"
TRUST_FIELDS = frozenset(("schema", "registry_sha256",
                          "registry_updated_at_floor", "max_anchor_age",
                          "host_epoch", "watermark"))
MAX_ANCHOR_AGE = 7 * 24 * 3600
FIELDS = frozenset(("schema", "approval", "owner_act"))
OPERATION_PINS = ("operation_id", "type", "parameters_sha256", "host_id",
                  "host_epoch", "sequence", "nonce")


class RegistryUnavailable(RuntimeError):
    """The independently provisioned trust source cannot be read or trusted.

    Recoverable: the operation stays pending; it is never quarantined as an
    invalid approval because the custody, not the approval, is at fault.
    """


def _custody_file(path, *, optional=False):
    """One root-owned, non-writable custody file; ``None`` if optional+absent."""
    if os.name != "posix":
        raise RegistryUnavailable("owner-registry-unavailable")
    try:
        with ExitStack() as custody:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
            parent = None
            for part in path.parts[:-1]:
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                custody.callback(os.close, parent)
                info = os.fstat(parent)
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise RegistryUnavailable("unsafe-owner-registry")
            try:
                fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=parent)
            except FileNotFoundError:
                if optional:
                    return None
                raise
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                        or info.st_mode & 0o022
                        or not 0 < info.st_size <= envelope.MAX_BYTES):
                    raise RegistryUnavailable("unsafe-owner-registry")
                return envelope._bounded(stream.read(envelope.MAX_BYTES + 1))
    except (OSError, envelope.Invalid):
        raise RegistryUnavailable("owner-registry-unavailable") from None


def load_registry():
    """Read anew for each claim. The approval cannot select its key source."""
    return _custody_file(REGISTRY_PATH)


# The only loader reachable from production code paths. ``verify`` is strict
# (anchor, floor, digest, watermark) whenever this exact loader is used or an
# explicit trust loader is supplied; a caller that replaces the whole key
# source in-process (offline fixtures) must also say how it is trusted.
_PRODUCTION_LOADER = load_registry


def trust_document(registry_raw, *, updated_at_floor, max_anchor_age,
                   host_epoch, watermark=None):
    """Canonical bytes of the root-written trust floor for ``registry_raw``.

    A ceremony tool writes this root-owned file together with the new anchor;
    the digest pins the exact registry the host may use, so a different
    (older or edited) registry file is rejected even if it parses.
    """
    registry = ed25519.Registry.from_document(registry_raw)
    if registry.updated_at < updated_at_floor:
        raise ed25519.Invalid("registry-rollback")
    row = {"schema": TRUST_SCHEMA,
           "registry_sha256": hashlib.sha256(registry_raw).hexdigest(),
           "registry_updated_at_floor": updated_at_floor,
           "max_anchor_age": max_anchor_age, "host_epoch": host_epoch,
           "watermark": dict(watermark or {})}
    raw = ed25519.canonical(row)
    parse_trust(raw)
    return raw


def parse_trust(raw):
    row = envelope.json_object(envelope._bounded(raw))
    if set(row) != TRUST_FIELDS or row["schema"] != TRUST_SCHEMA:
        raise RegistryUnavailable("invalid-owner-trust")
    if envelope.canonical(row) != raw:
        raise RegistryUnavailable("invalid-owner-trust")
    try:
        ed25519._hex64(row["registry_sha256"], "registry-sha256")
        ed25519._int(row["registry_updated_at_floor"], "registry-updated-at-floor")
        ed25519._int(row["max_anchor_age"], "max-age", positive=True)
        ed25519._int(row["host_epoch"], "host-epoch", positive=True)
        watermark = row["watermark"]
        if type(watermark) is not dict:
            raise ed25519.Invalid("invalid-watermark")
        for key_id, sequence in watermark.items():
            if (type(key_id) is not str
                    or ed25519.KEY_ID.fullmatch(key_id) is None):
                raise ed25519.Invalid("invalid-watermark")
            ed25519._int(sequence, "watermark", positive=True)
    except ed25519.Invalid:
        raise RegistryUnavailable("invalid-owner-trust") from None
    if row["max_anchor_age"] > MAX_ANCHOR_AGE:
        raise RegistryUnavailable("invalid-owner-trust")
    return row


def load_custody_trust():
    """Root custody: trust floor, head anchor and (optional) previous anchor."""
    trust = parse_trust(_custody_file(TRUST_PATH))
    anchor = _custody_file(ANCHOR_PATH)
    previous = _custody_file(PREVIOUS_ANCHOR_PATH, optional=True)
    return dict(trust, anchor=anchor, previous_anchor=previous)


def payload_for(approval, operation, destination, *, install_pins=None):
    """Derive the complete signed payload from the approval and its delivery."""
    payload = {name: operation[name] for name in OPERATION_PINS}
    payload.update(
        not_before=int(envelope._stamp(operation["not_before"]).timestamp()),
        claim_before=int(envelope._stamp(operation["claim_before"]).timestamp()),
        destination=destination,
        approval_sha256=envelope.digest(envelope.canonical(approval)),
    )
    if install_pins is not None:
        payload["install"] = install_pins
    return payload


def verified_trust(registry, trust, *, operation, now):
    """Anchor/floor/digest/watermark gate; returns the watermark to enforce.

    Any failure is a custody failure (``RegistryUnavailable``), never an
    approval verdict: the claim is refused and stays recoverable.
    """
    if type(trust) is not dict or not {"anchor", "previous_anchor"} <= set(trust):
        raise RegistryUnavailable("owner-trust-unavailable")
    try:
        ed25519.verify_anchor(
            trust["anchor"], registry, previous_raw=trust["previous_anchor"],
            updated_at_floor=trust["registry_updated_at_floor"],
            expected_registry_sha256=trust["registry_sha256"],
            max_age=trust["max_anchor_age"], now=now)
    except (ed25519.Invalid, envelope.Invalid) as exc:
        raise RegistryUnavailable("owner-anchor-" + str(exc)) from None
    epoch = operation["host_epoch"]
    if epoch < trust["host_epoch"]:
        # A delivery from an older epoch than the custody set was written for.
        raise RegistryUnavailable("owner-watermark-epoch-regression")
    if epoch > trust["host_epoch"]:
        # The owner-signed approval (fresh, from Control) names an epoch the
        # custody set was not installed for. A full restore of registry, trust
        # and anchor is self-consistent, so only this externally supplied
        # epoch can expose it: every rotation/revocation advances the epoch
        # and installs a new set (``check_trust_succession``).
        raise RegistryUnavailable("owner-trust-stale-epoch")
    return dict(trust["watermark"])


def check_trust_succession(previous_raw, new_raw):
    """Offline ceremony check that a new trust file really succeeds the old.

    A changed registry digest or a lowered floor can never keep the epoch: that
    is what makes a restored older custody set detectable. Within one epoch
    the watermark may only grow. Raises ``ed25519.Invalid``.
    """
    try:
        previous, new = parse_trust(previous_raw), parse_trust(new_raw)
    except RegistryUnavailable:
        raise ed25519.Invalid("invalid-owner-trust") from None
    if (new["host_epoch"] < previous["host_epoch"]
            or new["registry_updated_at_floor"]
            < previous["registry_updated_at_floor"]):
        raise ed25519.Invalid("trust-regression")
    changed = (new["registry_sha256"] != previous["registry_sha256"]
               or new["registry_updated_at_floor"]
               != previous["registry_updated_at_floor"]
               or new["max_anchor_age"] != previous["max_anchor_age"])
    if changed and new["host_epoch"] <= previous["host_epoch"]:
        raise ed25519.Invalid("trust-epoch-not-advanced")
    if new["host_epoch"] == previous["host_epoch"]:
        for key_id, sequence in previous["watermark"].items():
            if new["watermark"].get(key_id, 0) < sequence:
                raise ed25519.Invalid("trust-watermark-regression")


def verify(raw, operation, *, destination, load_keys, now, load_trust=None):
    row = envelope.json_object(envelope._bounded(raw))
    if set(row) != FIELDS or row["schema"] != SCHEMA:
        raise envelope.Invalid("invalid-signed-approval-fields")
    if envelope.canonical(row) != raw:
        raise envelope.Invalid("noncanonical-signed-approval")
    approval = envelope.parse_approval(envelope.canonical(row["approval"]), operation)
    act = row["owner_act"]
    if type(act) is not dict or act.get("purpose") != PURPOSE:
        raise envelope.Invalid("owner-approval-binding-mismatch")
    signed_payload = act.get("payload")
    if type(signed_payload) is not dict:
        raise envelope.Invalid("owner-approval-binding-mismatch")
    install_pins = (signed_payload.get("install")
                    if operation["type"] == catalog.RELEASE_INSTALL else None)
    if signed_payload != payload_for(approval, operation, destination,
                                     install_pins=install_pins):
        raise envelope.Invalid("owner-approval-binding-mismatch")
    approved_at = envelope._stamp(approval["approved_at"], "approved-at")
    if act.get("signed_at") != int(approved_at.timestamp()):
        raise envelope.Invalid("owner-approval-time-mismatch")
    registry = load_keys()
    wall = now()
    envelope.valid_at(operation, wall, envelope.MAX_CLOCK_SKEW)
    stamp = int(wall.timestamp())
    watermark = None
    if load_trust is not None or load_keys is _PRODUCTION_LOADER:
        watermark = verified_trust(
            registry, (load_trust or load_custody_trust)(),
            operation=operation, now=stamp)
    # The runtime's persistent host epoch/sequence high-water, entry mark
    # and create-only claim guard replay after verification. The custody
    # watermark is a floor written by the ceremony, not mutable state here.
    ed25519.verify_act(envelope.canonical(act), registry, watermark=watermark,
                       now=stamp, live=True)
    if operation["type"] == catalog.RELEASE_INSTALL:
        # The installer must match these authenticated pins to the same
        # latch snapshot it will later use for CAS.
        return dict(approval, install=install_pins)
    return approval
