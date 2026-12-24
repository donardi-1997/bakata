#!/usr/bin/env python3
"""Prepare the unsigned sandbox first-install payload offline."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "infra/ops-control"), str(ROOT / "infra/host-agent")]

from host_agent_envelope import json_object  # noqa: E402
import release_sandbox_grant as grant  # noqa: E402


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"refused: {message}\n")


def _selected_pull(path):
    # The Control operation validator binds its host ID at import. Select the
    # explicit file first so an ambient target cannot redirect this CLI.
    name = "BAKATA_HOST_AGENT_SANDBOX_TARGET"
    previous = os.environ.get(name)
    selected = str(path.absolute())
    os.environ[name] = selected
    try:
        import release_host_pull as pull
        target = pull.resolve_target({pull.TARGET_ENV: selected})
        if not target.sandbox or target != pull.TARGET:
            raise ValueError("sandbox-target-required")
    except ValueError:
        raise ValueError("sandbox-target-required") from None
    finally:
        if previous is None:
            os.environ.pop(name)
        else:
            os.environ[name] = previous
    return pull, target


def _prepare(args):
    pull, target = _selected_pull(args.target)
    operation = pull.validate_operation(json_object(args.operation.read_bytes()))
    latch = json_object(args.latch.read_bytes())
    if set(latch) != {"row", "etag", "version_id"}:
        raise ValueError("install-latch-required")
    row = pull.dispatch_latch._validate(latch["row"])
    version = pull._opaque(args.intake_version_id)
    payload = grant.build_payload(target=target, operation=operation, latch=latch,
                                  intake_version_id=version)
    # There is no independent install-approval input. Use the pins from the
    # supplied reservation only to reuse the snapshot admissibility check.
    pull._install_reservation(latch, {
        "latch_generation": payload["generation"],
        "latch_nonce": payload["latch_nonce"],
        "reserve_pins": [payload["request_sha256"]],
    }, operation["parameters"]["correlation_id"])
    raw = pull.requests._canonical(payload)
    instructions = [
        json.dumps([
            "owner_sign_approval.py", "--payload", str(args.output), "--role", role,
            "--purpose", purpose, "--signer-id",
            grant.key_signer_id(grant.REVIEWED_FINGERPRINTS[role]),
        ])
        for role, purpose in grant.PURPOSES.items()
    ]
    try:
        with args.output.open("xb") as stream:
            stream.write(raw)
    except FileExistsError:
        raise ValueError("output-already-exists") from None
    print("\n".join(instructions))


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    payload = commands.add_parser(
        "payload", help="write one unsigned payload and print two signer instructions",
        allow_abbrev=False,
        description="Write one canonical payload for both reviewed sandbox grant roles.",
        epilog="Stdout contains two JSON argument lists for owner_sign_approval.py. "
               "Supply custody, public bundle and a separate signed output when signing. "
               "This command does not sign or contact AWS.",
    )
    fields = (
        ("target", Path, "sandbox target JSON"),
        ("operation", Path, "release.install operation JSON"),
        ("latch", Path, "reserved latch snapshot JSON (row, etag, version_id)"),
        ("intake-version-id", str, "intake object VersionId"),
        ("output", Path, "new file for the shared unsigned payload"),
    )
    for name, converter, help_text in fields:
        payload.add_argument("--" + name, required=True, action="append", type=converter,
                             help=help_text)
    args = parser.parse_args(argv)
    for name, _, _ in fields:
        attr = name.replace("-", "_")
        values = getattr(args, attr)
        if len(values) != 1:
            payload.error("duplicate-input: --" + name)
        setattr(args, attr, values[0])
    try:
        _prepare(args)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
