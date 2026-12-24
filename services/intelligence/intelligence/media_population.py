"""Dynamic signed-scope populations (C-8 design): derive, classify, seal.

The signed scope authorizes a *class* — the accessible catalog for a
store/provider — never an enumeration or a cardinality. Each run derives
the latest population from the accredited source supplied by the caller,
classifies it against the previously sealed population, and seals a new
append-only ledger entry *before* any send. All functions here are pure
offline seams: no I/O, no provider calls, no real population literals.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import re

from . import media_authorization as auth

POPULATION_SCHEMA = "bakata-media-population-v1"
POPULATION_LEDGER_SCHEMA = "bakata-media-population-ledger-v1"
ANCHOR_DOMAIN = "bakata-media-ledger-anchor-v1"
GENESIS_ANCHOR = "0" * 64
CLASS_NAMES = ("new", "modified", "unchanged_format", "unchanged",
               "reobserved_after_retirement", "retired_not_observed",
               "not_assessed_absent")
TIER_ORDER = ("pareto_layer_1", "apt_stage1", "rest")

_EXTERNAL = re.compile(r"[1-9][0-9]{0,29}")
_SHA256 = re.compile(r"[a-f0-9]{64}")

STOP_CONFLICT = "STOP-POPULATION-CONFLICT"
STOP_LEDGER = "STOP-POPULATION-LEDGER"
STOP_ANCHOR_AHEAD = "STOP-ANCHOR-AHEAD"
STOP_ANCHOR_MISMATCH = "STOP-ANCHOR-MISMATCH"
STOP_ANCHOR_UNAVAILABLE = "STOP-ANCHOR-UNAVAILABLE"


class PopulationConflict(ValueError):
    """Same (identity, observed_at) with differing digests (C-8 §5.3)."""


def _canonical(value) -> bytes:
    return auth.canonical_bytes(value)


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def population_artifact(store: str, provider: str, external_ids) -> dict:
    """Canonical population artifact; identities sorted by UTF-8 bytes."""
    ids = sorted({str(i) for i in external_ids}, key=lambda s: s.encode("utf-8"))
    if any(not _EXTERNAL.fullmatch(i) for i in ids):
        raise ValueError("population identity")
    artifact = {"count": len(ids), "identities": ids, "provider": provider,
                "schema": POPULATION_SCHEMA, "store": store}
    artifact["population_sha256"] = _digest(
        {k: v for k, v in artifact.items()})
    return artifact


def verify_population_artifact(artifact) -> bool:
    if not isinstance(artifact, dict):
        return False
    try:
        expected_keys = {"count", "identities", "provider", "schema",
                         "store", "population_sha256"}
        if set(artifact) != expected_keys:
            return False
        if artifact["schema"] != POPULATION_SCHEMA:
            return False
        if type(artifact["count"]) is not int \
                or artifact["count"] != len(artifact["identities"]):
            return False
        identities = artifact["identities"]
        if sorted(set(identities), key=lambda s: str(s).encode("utf-8")) \
                != list(identities):
            return False
        body = {k: v for k, v in artifact.items()
                if k != "population_sha256"}
        return hmac.compare_digest(_digest(body),
                                   str(artifact["population_sha256"]))
    except Exception:  # noqa: BLE001 - malformed artifact is simply invalid
        return False


def derive_latest(observations):
    """Collapse latest observations per external id.

    ``observations`` are ``{external_id, observed_at, digest}`` triples
    from the accredited source. Exact repeats collapse; the same
    ``(external_id, observed_at)`` with a different digest is a conflict
    (``PopulationConflict``) — never a silent winner. Returns
    ``{external_id: {"observed_at": int, "digest": str}}`` at the maximum
    ``observed_at`` per identity.
    """
    seen = {}
    latest = {}
    for obs in observations:
        if not isinstance(obs, dict):
            raise PopulationConflict("observation shape")
        external = obs.get("external_id")
        observed_at = obs.get("observed_at")
        digest = obs.get("digest")
        if not isinstance(external, str) or not _EXTERNAL.fullmatch(external) \
                or type(observed_at) is not int \
                or not isinstance(digest, str) \
                or not _SHA256.fullmatch(digest):
            raise PopulationConflict("observation fields")
        key = (external, observed_at)
        if key in seen and seen[key] != digest:
            raise PopulationConflict("conflicting observation")
        seen[key] = digest
        current = latest.get(external)
        if current is None or observed_at > current["observed_at"]:
            latest[external] = {"observed_at": observed_at, "digest": digest}
    return latest


def classify_population(previous, current, *, changed=(),
                        absence_assessed=False, previously_retired=()):
    """Classify current latest against the previous sealed population.

    ``previous``/``current`` map external_id -> observation digest.
    ``changed`` is the caller-computed set of identities whose accredited
    payload changed (``changed()`` non-empty); a digest difference with
    an empty ``changed()`` is ``unchanged_format``. Retired requires a
    complete sweep with assessed absence; otherwise the identity is
    ``not_assessed_absent`` — never deleted, never stock-zero.
    """
    previous = dict(previous)
    current = dict(current)
    changed = set(changed)
    retired_before = set(previously_retired)
    classes = {name: [] for name in CLASS_NAMES}
    for external in sorted(current, key=lambda s: s.encode("utf-8")):
        if external not in previous:
            classes["reobserved_after_retirement" if external in retired_before
                    else "new"].append(external)
        elif previous[external] == current[external]:
            classes["unchanged"].append(external)
        elif external in changed:
            classes["modified"].append(external)
        else:
            classes["unchanged_format"].append(external)
    for external in sorted(previous, key=lambda s: s.encode("utf-8")):
        if external not in current:
            classes["retired_not_observed" if absence_assessed
                    else "not_assessed_absent"].append(external)
    counts = {name: len(classes[name]) for name in CLASS_NAMES}
    if len(current) != (counts["new"] + counts["modified"]
                        + counts["unchanged_format"] + counts["unchanged"]
                        + counts["reobserved_after_retirement"]):
        raise PopulationConflict("classification equation (current)")
    if len(previous) != (counts["modified"] + counts["unchanged_format"]
                         + counts["unchanged"]
                         + counts["retired_not_observed"]
                         + counts["not_assessed_absent"]):
        raise PopulationConflict("classification equation (previous)")
    return {"classes": classes, "counts": counts,
            "classification_digest": _digest(classes)}


def order_by_priority(external_ids, tiers_by_external) -> list:
    """§4 order: pareto_layer_1, then apt_stage1, then rest (never excludes)."""
    unknown = [e for e in external_ids if tiers_by_external.get(e) not in TIER_ORDER]
    if unknown:
        raise ValueError("priority binding unverifiable")
    return sorted(external_ids,
                  key=lambda e: (TIER_ORDER.index(tiers_by_external[e]),
                                 e.encode("utf-8")))


class PopulationLedger:
    """Append-only hash-chained ledger of sealed populations (in-memory seam)."""

    def __init__(self):
        self._entries = []

    @property
    def head(self):
        return copy.deepcopy(self._entries[-1]) if self._entries else None

    def entries(self):
        return copy.deepcopy(self._entries)

    def seal(self, *, scope_digest_value, policy_version, authorization_id,
             sequence, artifact, previous_artifact_sha, classification,
             sweep_range, source_refs, observed_at) -> dict:
        if not verify_population_artifact(artifact):
            raise ValueError(STOP_LEDGER)
        if not _SHA256.fullmatch(str(scope_digest_value)):
            raise ValueError(STOP_LEDGER)
        if not isinstance(sweep_range, dict) or set(sweep_range) != {
                "sweep_ref", "started_at", "completed_at", "complete",
                "absence_assessed"}:
            raise ValueError(STOP_LEDGER)
        if sweep_range["absence_assessed"] and not sweep_range["complete"]:
            raise ValueError(STOP_LEDGER)
        if sweep_range["complete"] and type(sweep_range["completed_at"]) is not int:
            raise ValueError(STOP_LEDGER)
        if not sweep_range["complete"] \
                and sweep_range["completed_at"] is not None:
            raise ValueError(STOP_LEDGER)
        if classification["counts"]["retired_not_observed"] > 0 \
                and not sweep_range["absence_assessed"]:
            raise ValueError(STOP_LEDGER)
        prev = self._entries[-1] if self._entries else None
        expected_previous = prev["population_sha256"] if prev else None
        if previous_artifact_sha != expected_previous:
            raise ValueError(STOP_LEDGER)
        entry = {
            "schema": POPULATION_LEDGER_SCHEMA,
            "ledger_seq": len(self._entries) + 1,
            "prev_entry_sha256": prev["entry_sha256"] if prev else GENESIS_ANCHOR,
            "scope_digest": scope_digest_value,
            "policy_version": policy_version,
            "authorization_id": authorization_id,
            "sequence": sequence,
            "population_sha256": artifact["population_sha256"],
            "count": artifact["count"],
            "previous_population_sha256": previous_artifact_sha,
            "observed_at": observed_at,
            "sweep_range": copy.deepcopy(sweep_range),
            "source_refs": copy.deepcopy(source_refs),
            "classification_counts": dict(classification["counts"]),
            "classification_digest": classification["classification_digest"],
        }
        entry["entry_sha256"] = _digest(entry)
        self._entries.append(entry)
        return copy.deepcopy(entry)

    def verify_chain(self) -> bool:
        prev_hash = GENESIS_ANCHOR
        for index, entry in enumerate(self._entries):
            if entry.get("ledger_seq") != index + 1:
                return False
            if entry.get("prev_entry_sha256") != prev_hash:
                return False
            body = {k: v for k, v in entry.items() if k != "entry_sha256"}
            if not hmac.compare_digest(_digest(body),
                                       str(entry.get("entry_sha256", ""))):
                return False
            prev_hash = entry["entry_sha256"]
        return True


def anchor_message(entry, anchored_at: int, prev_anchor_sha256: str) -> bytes:
    return _canonical({
        "domain": ANCHOR_DOMAIN,
        "ledger_seq": entry["ledger_seq"],
        "entry_sha256": entry["entry_sha256"],
        "population_sha256": entry["population_sha256"],
        "scope_digest": entry["scope_digest"],
        "anchored_at": anchored_at,
        "prev_anchor_sha256": prev_anchor_sha256,
    })


def verify_anchor(local_head, anchor_record, *, anchor_public_keys, now: int,
                  max_anchor_age_seconds: int,
                  expected_prev_anchor_sha256=None):
    """(ok, code): external anchor is a precondition, never optional polish.

    ``anchor_public_keys`` must be a pinned
    :class:`~intelligence.media_authorization.PublicKeyRegistry`: a bare
    dict carries no pin/status/window and is rejected (anchor keys without
    a pin were residual #5 of the #799 review). ``prev_anchor_sha256`` is
    covered by the anchor signature; when ``expected_prev_anchor_sha256``
    is given (the host's chain head or the genesis anchor), the signed
    predecessor must match it exactly -- chain linkage across anchors is a
    host precondition this optional parameter lets the caller enforce.
    """
    unavailable = (False, STOP_ANCHOR_UNAVAILABLE)
    if not isinstance(local_head, dict) \
            or type(local_head.get("ledger_seq")) is not int \
            or local_head["ledger_seq"] < 1 \
            or not isinstance(anchor_record, dict):
        return unavailable
    for field in ("entry_sha256", "population_sha256", "scope_digest"):
        if not isinstance(local_head.get(field), str) \
                or not _SHA256.fullmatch(local_head[field]):
            return unavailable
    fields = {"ledger_seq", "entry_sha256", "population_sha256",
              "scope_digest", "anchored_at", "prev_anchor_sha256",
              "key_id", "value_b64"}
    if set(anchor_record) != fields:
        return unavailable
    if type(anchor_record["ledger_seq"]) is not int \
            or anchor_record["ledger_seq"] < 1 \
            or type(anchor_record["anchored_at"]) is not int \
            or type(now) is not int \
            or type(max_anchor_age_seconds) is not int \
            or max_anchor_age_seconds < 0 \
            or now - anchor_record["anchored_at"] > max_anchor_age_seconds \
            or anchor_record["anchored_at"] > now:
        return unavailable
    for field in ("entry_sha256", "population_sha256", "scope_digest",
                  "prev_anchor_sha256"):
        if not isinstance(anchor_record[field], str) \
                or not _SHA256.fullmatch(anchor_record[field]):
            return unavailable
    if expected_prev_anchor_sha256 is not None and not hmac.compare_digest(
            anchor_record["prev_anchor_sha256"],
            str(expected_prev_anchor_sha256)):
        return False, STOP_ANCHOR_MISMATCH
    key_id = anchor_record["key_id"]
    if not isinstance(key_id, str) \
            or not isinstance(anchor_public_keys,
                              auth.PublicKeyRegistry):
        return unavailable
    raw_key = auth.lookup_public_key(anchor_public_keys, key_id, now)
    if raw_key is None:
        return unavailable
    try:
        raw_signature = base64.b64decode(anchor_record["value_b64"],
                                         validate=True)
    except (ValueError, TypeError):
        return unavailable
    if len(raw_signature) != 64:
        return unavailable
    message = anchor_message(local_head if anchor_record["ledger_seq"]
                             == local_head["ledger_seq"] else anchor_record,
                             anchor_record["anchored_at"],
                             anchor_record["prev_anchor_sha256"])
    if not auth.verify_ed25519(raw_key, message, raw_signature):
        return False, STOP_ANCHOR_MISMATCH
    if anchor_record["ledger_seq"] > local_head["ledger_seq"]:
        return False, STOP_ANCHOR_AHEAD
    if anchor_record["ledger_seq"] < local_head["ledger_seq"]:
        return False, STOP_ANCHOR_UNAVAILABLE
    if not hmac.compare_digest(str(anchor_record["entry_sha256"]),
                               str(local_head["entry_sha256"])) \
            or not hmac.compare_digest(str(anchor_record["population_sha256"]),
                                        str(local_head["population_sha256"])) \
            or not hmac.compare_digest(str(anchor_record["scope_digest"]),
                                        str(local_head["scope_digest"])):
        return False, STOP_ANCHOR_MISMATCH
    return True, "OK"
