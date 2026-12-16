#!/usr/bin/env python3
"""Reviewed window command: append one boot identity observation.

This is the operator entry point for ``boot_identity_observations.record``
during an approved window (daemon restart or commercial swap). It holds
no chain logic of its own: the observed identity is read from an
operator-supplied JSON file, validated by ``record()`` exactly as the
tests consume it (daemon: ``MainPID``/``InvocationID``/``ActiveState``
from ``systemctl show docker.service``; commerce: composite
``mode``/``release``/``wp``/``db`` with container ``id``/``name``/
``started_at`` from ``docker inspect``), and appended only through
``record()``. Raw ``docker inspect`` arrays are not converted here:
only the minimal projection above is admitted, anything else fails
validation closed. Run as root against the custodied receipt and
journal; the journal custody checks in ``record()`` enforce that even
if this wrapper is invoked otherwise.

``--archive`` is the receipt-transition runbook entry point over
``boot_identity_observations.archive_journal_for_receipt``: it
verifies the current journal chain against the previous receipt and
only then renames it next to the digest-derived archive name (never
overwriting), emitting only the public attestation. Archiving is
read-mostly -- it appends no entry and consumes no sequence number --
but it is never left without operator control: it demands the same
``--approval-ref``/``--full-ci`` admission validation as ``record``
before any rename is attempted. A missing journal is the library's
no-op case and yields a null attestation rather than a rename.

Admission metadata (``--approval-ref``, ``--full-ci``) travels in argv
like the other reviewed CLIs in this repository; no secret does. On
success stdout carries only the public receipt: ``seq``,
``entry_sha256`` and the anchored ``receipt_sha256`` (or, for
``--archive``, the attestation digests/counts). Invalid argument or
value validation is reported as one fixed sanitized stderr message
-- never a traceback, never payload bytes -- with exit 2, the same
code argparse uses for missing arguments.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

from intelligence import boot_identity_observations as observations

# Fixed rejection text: no operator-supplied value or payload byte is
# ever interpolated into it.
_INVALID_INPUT = ("error: invalid boot identity observation input; "
                  "nothing was recorded or archived")


def _load_json(path):
    """Strict operator JSON: a duplicate key is tampering, not input."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true",
                        help="Archive the current journal for the previous "
                             "receipt instead of recording an observation; "
                             "still requires --approval-ref/--full-ci, "
                             "appends/consumes no entry")
    parser.add_argument("--kind", choices=observations.KINDS,
                        help="Identity kind being observed (required unless --archive)")
    parser.add_argument("--daemon-json", type=Path,
                        help="Daemon identity projection JSON (required for --kind daemon)")
    parser.add_argument("--commerce-json", type=Path,
                        help="Commerce identity projection JSON (required for --kind commerce)")
    parser.add_argument("--receipt", type=Path, default=observations.ROOT/"accepted.json",
                        help="Boot install receipt the journal anchors to")
    parser.add_argument("--journal", type=Path, default=observations.JOURNAL,
                        help="Identity observations journal to append to")
    # Numeric arguments stay strings here on purpose: argparse's int
    # conversion would echo the rejected value into its error message.
    # main() converts them inside the sanitized-error wrapper instead.
    parser.add_argument("--observed-at",
                        help="Observation time, seconds since the epoch "
                             "(required unless --archive)")
    parser.add_argument("--approval-ref", required=True,
                        help="Approved window reference (validated by record() "
                             "and by --archive before any rename)")
    parser.add_argument("--full-ci", required=True,
                        help="Full CI run id binding this window (validated by "
                             "record() and by --archive before any rename)")
    return parser


def _parse_int(raw):
    """Decimal integer or ValueError (converted to exit 2 by main())."""
    if type(raw) is int:
        return raw
    if not isinstance(raw, str):
        raise ValueError("Invalid integer argument")
    return int(raw.strip(), 10)


def _require_boot_receipt(receipt):
    if (not isinstance(receipt, dict) or "docker" not in receipt
            or "commerce" not in receipt):
        raise ValueError("Unexpected boot receipt identity")
    return receipt


def main(argv=None, *, now=None):
    """Append one observation, or archive with ``--archive``.

    ``now`` is injectable for tests only. Argument/value validation
    failures raise ValueError/OSError inside the library or the JSON
    loaders; they are converted here to the fixed sanitized stderr
    message with exit 2 (never a traceback, never payload bytes).
    Unexpected exceptions are not caught.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and geteuid() != 0:
        raise SystemExit("Root required for boot identity observation")
    effective_now = int(time.time()) if now is None else now
    try:
        if args.archive:
            if (args.kind is not None or args.observed_at is not None
                    or args.daemon_json is not None
                    or args.commerce_json is not None):
                parser.error("--archive accepts no --kind, --observed-at "
                             "or identity JSON")
            receipt = _require_boot_receipt(_load_json(args.receipt))
            # The same admission validator record() applies, enforced
            # before archive_journal_for_receipt() can rename anything:
            # archiving consumes no entry/sequence, but never runs
            # without validated operator admission metadata.
            observations._valid_approval(args.approval_ref,
                                         _parse_int(args.full_ci))
            attestation = observations.archive_journal_for_receipt(
                receipt, journal_path=args.journal, now=effective_now)
            if attestation is None:
                attestation = {
                    "receipt_sha256": observations.receipt_digest(receipt),
                    "archived_journal": None, "entries": 0,
                    "last_entry_sha256": None, "journal_sha256": None}
            print(json.dumps(attestation, sort_keys=True))
            return attestation
        if args.kind is None:
            parser.error("--kind required unless --archive")
        if args.observed_at is None:
            parser.error("--observed-at required unless --archive")
        if args.kind == "daemon":
            if args.daemon_json is None or args.commerce_json is not None:
                parser.error("--kind daemon requires --daemon-json and no --commerce-json")
            observed = _load_json(args.daemon_json)
        else:
            if args.commerce_json is None or args.daemon_json is not None:
                parser.error("--kind commerce requires --commerce-json and no --daemon-json")
            observed = _load_json(args.commerce_json)
        receipt = _require_boot_receipt(_load_json(args.receipt))
        entry = observations.record(
            receipt, kind=args.kind, observed=observed,
            observed_at=_parse_int(args.observed_at),
            approval_ref=args.approval_ref,
            full_ci=_parse_int(args.full_ci), journal_path=args.journal,
            now=effective_now)
    except (ValueError, OSError):
        print(_INVALID_INPUT, file=sys.stderr)
        raise SystemExit(2) from None
    print(json.dumps({"seq": entry["seq"],
                      "entry_sha256": entry["entry_sha256"],
                      "receipt_sha256": entry["receipt_sha256"]},
                     sort_keys=True))
    return entry


if __name__ == "__main__":
    main()
