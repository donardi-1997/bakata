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

Admission metadata (``--approval-ref``, ``--full-ci``) travels in argv
like the other reviewed CLIs in this repository; no secret does. On
success stdout carries only the public receipt: ``seq``,
``entry_sha256`` and the anchored ``receipt_sha256``.
"""
import argparse
import json
import os
from pathlib import Path
import time

from intelligence import boot_identity_observations as observations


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
    parser.add_argument("--kind", required=True, choices=observations.KINDS,
                        help="Identity kind being observed")
    parser.add_argument("--daemon-json", type=Path,
                        help="Daemon identity projection JSON (required for --kind daemon)")
    parser.add_argument("--commerce-json", type=Path,
                        help="Commerce identity projection JSON (required for --kind commerce)")
    parser.add_argument("--receipt", type=Path, default=observations.ROOT/"accepted.json",
                        help="Boot install receipt the journal anchors to")
    parser.add_argument("--journal", type=Path, default=observations.JOURNAL,
                        help="Identity observations journal to append to")
    parser.add_argument("--observed-at", required=True, type=int,
                        help="Observation time, seconds since the epoch")
    parser.add_argument("--approval-ref", required=True,
                        help="Approved window reference (validated by record())")
    parser.add_argument("--full-ci", required=True, type=int,
                        help="Full CI run id binding this window (validated by record())")
    return parser


def main(argv=None, *, now=None):
    """Append one observation; ``now`` is injectable for tests only."""
    parser = build_parser()
    args = parser.parse_args(argv)
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and geteuid() != 0:
        raise SystemExit("Root required for boot identity observation")
    if args.kind == "daemon":
        if args.daemon_json is None or args.commerce_json is not None:
            parser.error("--kind daemon requires --daemon-json and no --commerce-json")
        observed = _load_json(args.daemon_json)
    else:
        if args.commerce_json is None or args.daemon_json is not None:
            parser.error("--kind commerce requires --commerce-json and no --daemon-json")
        observed = _load_json(args.commerce_json)
    receipt = _load_json(args.receipt)
    if (not isinstance(receipt, dict) or "docker" not in receipt
            or "commerce" not in receipt):
        raise ValueError("Unexpected boot receipt identity")
    effective_now = int(time.time()) if now is None else now
    entry = observations.record(
        receipt, kind=args.kind, observed=observed,
        observed_at=args.observed_at, approval_ref=args.approval_ref,
        full_ci=args.full_ci, journal_path=args.journal, now=effective_now)
    print(json.dumps({"seq": entry["seq"],
                      "entry_sha256": entry["entry_sha256"],
                      "receipt_sha256": entry["receipt_sha256"]},
                     sort_keys=True))
    return entry


if __name__ == "__main__":
    main()
