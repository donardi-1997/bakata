"""Offline JSON CLI over the commercial-experiment contracts.

Reads one JSON document from stdin (at most 1 MiB) and dispatches it to the
existing pure validators: pre-registration, authorization, observation,
checkpoint labeling, closing disposition, learning record and learning
profile. The result is written as canonical JSON to stdout.

There is no network, clock, environment or file access: the reference date
comes only from the required ``--today`` argument. Invalid input is reported
as ``{"error":"invalid","command":<cmd>}`` on stderr, never echoing the
document or the exception message.
"""
import argparse
import json
import sys

from . import (
    commercial_experiment_preregistration,
    experiment_authorization,
    experiment_checkpoint,
    experiment_learning_record,
    experiment_observation,
)

MAX_INPUT_BYTES = 1024 * 1024
COMMANDS = ("preregistration", "authorization", "observation", "checkpoint",
            "disposition", "learning", "profile")
CHECKPOINT_KINDS = ("safety", "interim", "final")


class _UsageError(Exception):
    """Command line rejected; converted to the JSON error contract."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _UsageError(message)


def _boolean(value):
    if value == "true":
        return True
    if value == "false":
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _command(tokens):
    for token in tokens:
        if token in COMMANDS:
            return token
    return "unknown"


def _parser():
    parser = _Parser(description=__doc__)
    parser.add_argument("--today", metavar="YYYY-MM-DD",
                        help="caller-supplied reference date")
    subcommands = parser.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        child = subcommands.add_parser(name, help=help_text)
        # SUPPRESS keeps a global --today given before the subcommand.
        child.add_argument("--today", metavar="YYYY-MM-DD",
                           default=argparse.SUPPRESS)
        return child

    command("preregistration", "validate a commercial experiment pre-registration")
    command("authorization", "validate an operator experiment authorization")
    command("observation", "validate a reconciled experiment observation")
    checkpoint = command("checkpoint", "label a decision at one checkpoint")
    checkpoint.add_argument("--kind", required=True, choices=CHECKPOINT_KINDS)
    disposition = command("disposition", "classify the closing disposition")
    disposition.add_argument("--kind", required=True, choices=CHECKPOINT_KINDS)
    disposition.add_argument("--matured", required=True, type=_boolean)
    disposition.add_argument("--reconciled", required=True, type=_boolean)
    disposition.add_argument("--evidence-valid", dest="evidence_valid",
                             required=True, type=_boolean)
    disposition.add_argument("--operator-closed", dest="operator_closed",
                             type=_boolean, default=False)
    command("learning", "validate a learning record")
    command("profile", "derive the learning profile of a record")
    return parser


def _read_input():
    stream = sys.stdin
    binary = getattr(stream, "buffer", None)
    if binary is not None:
        raw = binary.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("Input exceeds the size limit")
        return json.loads(raw.decode("utf-8"))
    text = stream.read(MAX_INPUT_BYTES + 1)
    if len(text) > MAX_INPUT_BYTES or len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("Input exceeds the size limit")
    return json.loads(text)


def _dispatch(args, data):
    if args.command == "preregistration":
        return commercial_experiment_preregistration.report(data, today=args.today)
    if args.command == "authorization":
        return experiment_authorization.report(data, today=args.today)
    if args.command == "observation":
        return experiment_observation.report(data, today=args.today)
    if args.command == "checkpoint":
        return experiment_checkpoint.label(data, checkpoint_kind=args.kind)
    if args.command == "disposition":
        return experiment_checkpoint.disposition(
            data, checkpoint_kind=args.kind, matured=args.matured,
            reconciled=args.reconciled, evidence_valid=args.evidence_valid,
            operator_closed=args.operator_closed)
    if args.command == "learning":
        return experiment_learning_record.report(data, today=args.today)
    if args.command == "profile":
        return experiment_learning_record.to_profile(data, today=args.today)
    raise ValueError("Unknown command")


def _write_output(value):
    text = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False)
    sys.stdout.write(text + "\n")


def _write_error(command):
    sys.stderr.write(json.dumps({"error": "invalid", "command": command},
                                separators=(",", ":"), ensure_ascii=True) + "\n")


def main(argv=None) -> int:
    tokens = list(sys.argv[1:] if argv is None else argv)
    try:
        args = _parser().parse_args(tokens)
    except _UsageError:
        _write_error(_command(tokens))
        return 2
    except SystemExit as exit_request:
        return int(exit_request.code or 0)
    if args.today is None:
        _write_error(args.command)
        return 2
    try:
        data = _read_input()
        result = _dispatch(args, data)
        _write_output(result)
    except (ValueError, TypeError, RecursionError):
        _write_error(args.command)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
