"""Owner signature verification for a fresh Host Agent claim."""
from contextlib import ExitStack
import os
from pathlib import Path
import stat

import host_agent_catalog as catalog
import host_agent_ed25519 as ed25519
import host_agent_envelope as envelope

SCHEMA = "bakata-host-agent-signed-approval-v1"
PURPOSE = "owner-authorization"
REGISTRY_PATH = Path("/etc/bakata/host-agent/owner-keys.json")
FIELDS = frozenset(("schema", "approval", "owner_act"))
OPERATION_PINS = ("operation_id", "type", "parameters_sha256", "host_id",
                  "host_epoch", "sequence", "nonce")


class RegistryUnavailable(RuntimeError):
    """The independently provisioned trust source cannot be read."""


def load_registry():
    """Read anew for each claim. The approval cannot select its key source."""
    if os.name != "posix":
        raise RegistryUnavailable("owner-registry-unavailable")
    try:
        with ExitStack() as custody:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
            parent = None
            for part in REGISTRY_PATH.parts[:-1]:
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                custody.callback(os.close, parent)
                info = os.fstat(parent)
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise RegistryUnavailable("unsafe-owner-registry")
            fd = os.open(REGISTRY_PATH.name, flags | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                        or info.st_mode & 0o022
                        or not 0 < info.st_size <= envelope.MAX_BYTES):
                    raise RegistryUnavailable("unsafe-owner-registry")
                return envelope._bounded(stream.read(envelope.MAX_BYTES + 1))
    except (OSError, envelope.Invalid):
        raise RegistryUnavailable("owner-registry-unavailable") from None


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


def verify(raw, operation, *, destination, load_keys, now):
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
    # The runtime's persistent host epoch/sequence high-water, entry mark
    # and create-only claim guard replay after verification. No mutable
    # in-memory replay state is consumed here before the claim succeeds.
    ed25519.verify_act(envelope.canonical(act), registry,
                       now=int(wall.timestamp()), live=True)
    if operation["type"] == catalog.RELEASE_INSTALL:
        # The installer must match these authenticated pins to the same
        # latch snapshot it will later use for CAS.
        return dict(approval, install=install_pins)
    return approval
