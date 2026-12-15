"""Closed production receipt builder; no AWS calls and no deployment authority.

The caller must supply an authenticated request context and host facts. This
module only assembles the exact contract consumed by
``release_ledger.match_production_receipt`` and rejects incomplete or
optimistic evidence. Publishing and admission stay separate.
"""
import json
import re

import release_ledger as ledger

GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
SHA = re.compile(r"[a-f0-9]{40}")
CID = re.compile(r"[a-f0-9]{64}")
COMMAND = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ZERO = "0" * 64


def _hex(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _digest(value, reason):
    if not _hex(value, CID) or value == ZERO:
        raise ValueError(reason)
    return value


def build(*, sha, correlation_id, ci_run, ci_attempt, artifact_id, github_digest,
          runtime_digest, previous_runtime_digest, run_id, run_attempt, command_id,
          managed_node, document, document_version, observed_at,
          observed_runtime_digest, backup_receipt_sha256, restore_receipt_sha256,
          checks):
    """Return the exact 24-field receipt or raise; never fills a gap.

    ``restore_receipt_sha256`` must identify real restore evidence, not a
    placeholder: an all-zero digest is rejected.
    """
    if (not _hex(sha, SHA) or not _hex(correlation_id, CID)
            or not _hex(command_id, COMMAND) or not _hex(github_digest, GITHUB_DIGEST)):
        raise ValueError("invalid-receipt-reference")
    for name, value in (("ci_run", ci_run), ("ci_attempt", ci_attempt),
                        ("artifact_id", artifact_id), ("run_id", run_id),
                        ("run_attempt", run_attempt)):
        if type(value) is not int or value <= 0:
            raise ValueError("invalid-receipt-" + name)
    for name, value in (("runtime_digest", runtime_digest),
                        ("previous_runtime_digest", previous_runtime_digest),
                        ("observed_runtime_digest", observed_runtime_digest),
                        ("backup_receipt_sha256", backup_receipt_sha256),
                        ("restore_receipt_sha256", restore_receipt_sha256)):
        _digest(value, "invalid-receipt-" + name)
    if observed_runtime_digest != runtime_digest:
        raise ValueError("receipt-runtime-mismatch")
    if not _hex(managed_node, re.compile(r"mi-[0-9a-f]{17}")) or document != "Bakata-Prod-Deploy":
        raise ValueError("invalid-receipt-target")
    if document_version not in ("1", "2"):
        raise ValueError("invalid-receipt-document-version")
    try:
        stamp = observed_at.isoformat() if hasattr(observed_at, "isoformat") else str(observed_at)
        parsed = json.loads(json.dumps(stamp))
        if not isinstance(parsed, str) or "T" not in parsed:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("invalid-receipt-time") from None
    if type(checks) is not dict or set(checks) != set(ledger.PROD_CHECKS) or any(
            value != "pass" for value in checks.values()):
        raise ValueError("receipt-checks-not-passed")
    receipt = {
        "schema": ledger.PROD_RECEIPT_SCHEMA, "state": "succeeded",
        "sha": sha, "correlation_id": correlation_id, "target": "production",
        "ci_run": ci_run, "ci_attempt": ci_attempt, "artifact_id": artifact_id,
        "github_digest": github_digest, "runtime_digest": runtime_digest,
        "previous_runtime_digest": previous_runtime_digest,
        "run_id": run_id, "run_attempt": run_attempt, "command_id": command_id,
        "managed_node": managed_node, "document": document,
        "document_version": document_version, "observed_at": stamp,
        "observed_runtime_digest": observed_runtime_digest,
        "backup_receipt_sha256": backup_receipt_sha256,
        "restore_receipt_sha256": restore_receipt_sha256,
        "checks": {key: checks[key] for key in sorted(checks)},
        "commercial_recovery_verified": False,
    }
    if set(receipt) != ledger.PROD_FIELDS:
        raise ValueError("invalid-receipt-fields")
    return receipt


def expected(receipt):
    """The independently authenticated binding the matcher must receive."""
    if type(receipt) is not dict or set(receipt) != ledger.PROD_FIELDS:
        raise ValueError("invalid-receipt")
    return {key: receipt[key] for key in ledger.PROD_BINDING}
