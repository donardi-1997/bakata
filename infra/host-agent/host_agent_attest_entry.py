#!/usr/bin/env python3
"""Closed one-shot entry for the attestor verifier/observer units.

The unit templates pass exactly two arguments: the service name and the
correlation id (``%i``). Every other value is a fixed path or a file whose
content is validated here; no environment variable, instance name or inbox
file can add a flag, a path or an identity.

Fixed layout (``--root`` exists only for the offline tests):

  /etc/bakata-attest/<service>/custody/        signer custody (service uid)
  /etc/bakata-attest/<service>/registry.json   owner Ed25519 registry
  /etc/bakata-attest/<service>/pin-sha256      pinned public-key SHA-256
  /etc/bakata-attest/<service>/identity        svc-<name> identity token
  /etc/bakata-attest/<service>/roster.json     identity roster
  /var/lib/bakata/attest-inbox/<service>/<cid>/{receipt,evidence,request}.json
  /var/lib/bakata/attest-outbox/<service>/<cid>.json

Only a signed act is written to the outbox (one JSON line, create-only,
fsynced). A rejection is printed on stdout/journal and consumes no outbox
slot, so the owner may retry the same act after fixing an input; an existing
outbox file is never replaced.
"""
import argparse
import io
import json
import os
import re
import sys
from pathlib import Path

import host_agent_observer
import host_agent_verifier

SERVICES = {"observer": host_agent_observer, "verifier": host_agent_verifier}
IDENTITY_FLAG = {"observer": "--observer-identity",
                 "verifier": "--verifier-identity"}
RESULT_SCHEMA = {
    "observer": "bakata-host-agent-observer-result-v1",
    "verifier": "bakata-host-agent-verifier-result-v1",
}
RESULT_FIELDS = frozenset(("schema", "ok", "reason", "detail",
                          "execution_authorized", "attestation"))
TOKEN = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
HEX64 = re.compile(r"\A[a-f0-9]{64}\Z")
INPUTS = ("receipt", "evidence", "request")
EXIT_EXISTS = 3


class Refused(Exception):
    """Fail-closed refusal with a stable reason token."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _read_token(path, pattern):
    try:
        raw = path.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        raise Refused("input-unavailable") from None
    value = raw.strip()
    if pattern.fullmatch(value) is None:
        raise Refused("input-invalid")
    return value


def _layout(root, service, correlation_id):
    root = Path(root)
    config = root / "etc/bakata-attest" / service
    inbox = root / "var/lib/bakata/attest-inbox" / service / correlation_id
    outbox = (root / "var/lib/bakata/attest-outbox" / service
              / (correlation_id + ".json"))
    return config, inbox, outbox


def _arguments(service, config, inbox):
    pin = _read_token(config / "pin-sha256", HEX64)
    identity = _read_token(config / "identity", TOKEN)
    argv = [
        "--custody", str(config / "custody"),
        "--registry", str(config / "registry.json"),
        "--pin-sha256", pin,
        IDENTITY_FLAG[service], identity,
        "--roster", str(config / "roster.json"),
    ]
    for name in INPUTS:
        argv.extend(("--" + name, str(inbox / (name + ".json"))))
    return argv


def _result(service, buffer):
    raw = buffer.getvalue().strip()
    try:
        row = json.loads(raw)
    except ValueError:
        raise Refused("result-invalid") from None
    if (type(row) is not dict or set(row) != RESULT_FIELDS
            or row.get("schema") != RESULT_SCHEMA[service]
            or row.get("execution_authorized") is not False
            or type(row.get("ok")) is not bool):
        raise Refused("result-invalid")
    return row, raw


def _check_request_binding(inbox, correlation_id):
    try:
        row = json.loads((inbox / "request.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refused("input-unavailable") from None
    if type(row) is not dict or row.get("correlation_id") != correlation_id:
        raise Refused("correlation-id-mismatch")


def _reserve(path):
    """Create the outbox file exclusively (empty reservation) and keep it."""
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0))
    try:
        return os.open(str(path), flags, 0o600)
    except FileExistsError:
        raise Refused("result-exists") from None
    except OSError:
        raise Refused("outbox-unavailable") from None


def _fill(descriptor, line):
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            descriptor = -1
            stream.write(line + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise Refused("outbox-unavailable") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _release(path):
    try:
        os.unlink(str(path))
    except OSError:
        pass


def run(service, correlation_id, root="/", *, modules=None):
    modules = SERVICES if modules is None else modules
    if service not in modules:
        raise Refused("service-invalid")
    if (correlation_id in {".", ".."}
            or TOKEN.fullmatch(correlation_id) is None):
        raise Refused("correlation-id-invalid")
    config, inbox, outbox = _layout(root, service, correlation_id)
    argv = _arguments(service, config, inbox)
    _check_request_binding(inbox, correlation_id)
    # Reserve the create-only outbox slot BEFORE signing: signing commits the
    # replay key in custody, so an unwritable or taken slot must refuse first.
    reservation = _reserve(outbox)
    try:
        buffer = io.StringIO()
        code = modules[service].main(argv, out=buffer)
        row, raw = _result(service, buffer)
        if row["ok"] is True:
            _fill(reservation, raw)
            reservation = None
        else:
            os.close(reservation)
            reservation = None
            _release(outbox)
    except BaseException:
        if reservation is not None:
            try:
                os.close(reservation)
            except OSError:
                pass
        _release(outbox)
        raise
    sys.stdout.write(raw + "\n")
    return code if type(code) is int and code in (0, 2) else 2


def main(argv=None):
    parser = argparse.ArgumentParser(prog="host_agent_attest_entry")
    parser.add_argument("service", choices=sorted(SERVICES))
    parser.add_argument("correlation_id")
    parser.add_argument("--root", default="/", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        return run(args.service, args.correlation_id, args.root)
    except Refused as exc:
        sys.stderr.write("refused: %s\n" % exc.reason)
        return EXIT_EXISTS if exc.reason == "result-exists" else 2


if __name__ == "__main__":
    raise SystemExit(main())
