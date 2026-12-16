"""Learning record for one decided commercial experiment.

Pure validation and normalization of the closing record (pre-registration
and observation digests, checkpoint disposition, decision reasons and the
operator who decided). No I/O, clock, network or randomness: ``report``
takes its reference date from the caller as ``today``.

``commercial_experiment.decide()`` emits its reason literals inline and
exports no vocabulary constant to import, so ``REASONS`` below is a
deliberate mirror of exactly that vocabulary; its order is this record's
canonical ordering for reasons and profile signals. Only the vocabulary
is mirrored, no decision logic is duplicated here.

The record never changes weights or policies and never authorizes
commerce. ``to_profile()`` returns the exact shape already accepted by
``commercial_experiment._learning()``, with every no-change flag false.
"""
import hashlib
import json
import re
import unicodedata

from .commercial_experiment import REF as EXPERIMENT_REF
from .experiment_checkpoint import DISPOSITIONS
from .experiment_learning import day
from .references import ref

SCHEMA = "bakata-experiment-learning-record-v1"
PROFILE_SCHEMA = "bakata-learning-profile-v1"
DIGEST_FIELD = "learning_sha256"
RECORD_FIELDS = (
    "schema", "experiment_ref", "pre_registration_sha256", "observation_sha256",
    "disposition", "decided_on", "operator_ref", "reasons", "note",
    "commercial_authorized",
)
OUTPUT_FIELDS = RECORD_FIELDS + (DIGEST_FIELD,)
# Mirror of the reason literals emitted by commercial_experiment.decide();
# see the module docstring for why this vocabulary is defined here.
REASONS = (
    "loss-cap-exceeded", "spend-cap-exceeded", "window-exceeded",
    "samples-below-minimum", "success-metric-reached", "no-stop-condition",
    "learning-loss-breach", "learning-advertising-overrun", "learning-net-error",
)
# Disposition => reasons it requires and reasons it forbids. A record may not
# claim a successful close while carrying a stop/learning reason.
COHERENCE = {
    "success-review": (("success-metric-reached",),
                       ("loss-cap-exceeded", "spend-cap-exceeded", "window-exceeded",
                        "learning-loss-breach", "learning-advertising-overrun",
                        "learning-net-error", "samples-below-minimum",
                        "no-stop-condition")),
    "stopped-loss": (("loss-cap-exceeded", "learning-loss-breach"), ()),
    # decide() gives stop-loss precedence over spend and window.
    "stopped-spend": (("spend-cap-exceeded",), ("loss-cap-exceeded", "learning-loss-breach")),
    "stopped-window": (("window-exceeded",),
                       ("loss-cap-exceeded", "learning-loss-breach", "spend-cap-exceeded")),
}
# Input signal vocabulary consumed by commercial_experiment._learning(); it is
# deliberately different from decide()'s output reasons. The mapping below is
# the only bridge, so a profile never silently means something else.
PROFILE_SIGNALS = ("stress-plan-breached", "loss-cap-breached",
                   "advertising-overrun", "net-error-outside-tolerance")
REASON_TO_SIGNAL = {
    "loss-cap-exceeded": "loss-cap-breached",
    "learning-loss-breach": "loss-cap-breached",
    "spend-cap-exceeded": "advertising-overrun",
    "learning-advertising-overrun": "advertising-overrun",
    "learning-net-error": "net-error-outside-tolerance",
}
DENIED_KEYS = frozenset((
    "campaign", "account", "credential", "secret", "token", "url", "pixel",
    "checkout", "order_id", "customer", "email", "phone", "address",
))
MAX_DOCUMENT_BYTES = 65536
MAX_REASONS = 20
MAX_NOTE_CHARS = 1000
_HASH64 = re.compile(r"[0-9a-f]{64}")


def _scan(value):
    """Recursively reject denylisted keys and any URL-looking string."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            if key.casefold() in DENIED_KEYS:
                raise ValueError("Denied commercial, provider or personal field")
            _scan(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _scan(item)
    elif isinstance(value, str):
        lowered = value.casefold()
        if "http://" in lowered or "https://" in lowered:
            raise ValueError("URLs are not allowed in a learning record")


def _hash64(value):
    if not isinstance(value, str) or _HASH64.fullmatch(value) is None:
        raise ValueError("Expected lowercase SHA-256")
    return value


def _reasons(value):
    if (not isinstance(value, list) or not 1 <= len(value) <= MAX_REASONS
            or any(not isinstance(reason, str) or reason not in REASONS
                   for reason in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid decision reasons")
    # Canonical vocabulary order, independent of the caller's ordering.
    return [reason for reason in REASONS if reason in set(value)]


def _note(value):
    if not isinstance(value, str) or len(value) > MAX_NOTE_CHARS:
        raise ValueError("Invalid learning record note")
    for char in value:
        if ord(char) < 32 or 127 <= ord(char) <= 159 or unicodedata.category(char) == "Cf":
            raise ValueError("Invalid learning record note")
    # Free text is the only PII channel left in the record: keep it to
    # non-identifying prose (no e-mail, site or phone-like digit runs).
    lowered = value.casefold()
    # Separator-insensitive digit runs catch "300 123 4567" style numbers.
    compact = re.sub(r"[\s.\-()]", "", value)
    if ("@" in lowered or "www." in lowered or "://" in lowered
            or re.search(r"\d{7,}", compact)):
        raise ValueError("Learning record note must not carry personal data")
    return value


def _validated_document(data, *, reference):
    if not isinstance(data, dict):
        raise ValueError("Unexpected learning record")
    try:
        _scan(data)
    except RecursionError:
        raise ValueError("Learning record input is too deeply nested") from None
    if set(data) != set(RECORD_FIELDS):
        raise ValueError("Unexpected learning record")
    if data["schema"] != SCHEMA:
        raise ValueError("Unsupported learning record schema")
    # Same reference policy as the experiment plan/outcome (colon allowed).
    experiment_ref = data["experiment_ref"]
    if not isinstance(experiment_ref, str) or EXPERIMENT_REF.fullmatch(experiment_ref) is None:
        raise ValueError("Invalid experiment reference")
    operator_ref = ref(data["operator_ref"])
    pre_registration_sha256 = _hash64(data["pre_registration_sha256"])
    observation_sha256 = _hash64(data["observation_sha256"])
    disposition = data["disposition"]
    if not isinstance(disposition, str) or disposition not in DISPOSITIONS:
        raise ValueError("Unknown experiment disposition")
    decided_on = day(data["decided_on"])
    if reference is not None and decided_on > reference:
        raise ValueError("Decision date cannot be in the future")
    reasons = _reasons(data["reasons"])
    if disposition in COHERENCE:
        required, forbidden = COHERENCE[disposition]
        if not any(reason in reasons for reason in required):
            raise ValueError("Disposition and reasons are incoherent")
        if any(reason in reasons for reason in forbidden):
            raise ValueError("Disposition and reasons are incoherent")
    note = _note(data["note"])
    if data["commercial_authorized"] is not False:
        raise ValueError("A learning record never authorizes commerce")
    return {
        "schema": SCHEMA,
        "experiment_ref": experiment_ref,
        "pre_registration_sha256": pre_registration_sha256,
        "observation_sha256": observation_sha256,
        "disposition": disposition,
        "decided_on": decided_on.isoformat(),
        "operator_ref": operator_ref,
        "reasons": reasons,
        "note": note,
        "commercial_authorized": False,
    }


def _canonical(document):
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False)
    if len(canonical.encode("ascii")) > MAX_DOCUMENT_BYTES:
        raise ValueError("Learning record document exceeds the size limit")
    return canonical


def _document_digest(document):
    return hashlib.sha256(_canonical(document).encode("ascii")).hexdigest()


def report(data: dict, *, today: str) -> dict:
    """Validate and normalize one learning record; return it with its digest.

    ``today`` is the caller-supplied canonical date and ``decided_on`` must
    not be after it. The digest is a consistency reference over the
    canonical document (sorted keys, compact separators, ASCII), not a
    signature or a trusted timestamp. The input is never mutated.
    """
    reference = day(today)
    document = _validated_document(data, reference=reference)
    return {**document, DIGEST_FIELD: _document_digest(document)}


def to_profile(data, *, today) -> dict:
    """Return the record's reasons as a consumable learning profile.

    Accepts a raw record or the output of :func:`report`; when a
    ``learning_sha256`` digest is present it is rechecked against the
    validated document. ``today`` is required: a raw record has not been
    checked against any date yet, and the profile feeds ``decide()``, so a
    future-dated record must not become consumable.

    The result is exactly the shape ``commercial_experiment._learning()``
    accepts. Signals are the decision reasons translated to the INPUT
    vocabulary that ``decide()`` understands (see ``REASON_TO_SIGNAL``);
    no weights or policies are ever changed and commerce stays unauthorized.
    """
    reference = day(today)
    candidate = data
    reported_digest = None
    if isinstance(data, dict) and DIGEST_FIELD in data:
        reported_digest = data[DIGEST_FIELD]
        candidate = {key: value for key, value in data.items() if key != DIGEST_FIELD}
    document = _validated_document(candidate, reference=reference)
    digest = _document_digest(document)
    if reported_digest is not None and reported_digest != digest:
        raise ValueError("Learning record digest mismatch")
    mapped = {REASON_TO_SIGNAL[reason] for reason in document["reasons"] if reason in REASON_TO_SIGNAL}
    signals = [signal for signal in PROFILE_SIGNALS if signal in mapped]
    return {
        "schema": PROFILE_SCHEMA,
        "signals": signals,
        "auto_policy_change": False,
        "weights_changed": False,
        "commercial_authorized": False,
    }
