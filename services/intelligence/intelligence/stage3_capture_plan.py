"""Pure stage-3 capture PLAN contract.

``plan`` only decides which (product, source) pairs *would* be captured,
in Pareto order, under an explicit call policy. It never captures: there
is no network, no clock and no randomness here, and the resulting plan
carries ``external_queries_allowed`` / ``commercial_authorized`` /
``dispatch_authorized`` as literal ``False``. ``query_ref`` is an opaque
reference to a query held elsewhere, never query text, a URL or a token.

Source declarations are validated (and normalized) exclusively through
``evidence_connector.declare``; ``today`` is caller-supplied and forwarded
verbatim, so a declaration verified after ``today`` is rejected there.
"""
import re

from . import evidence_connector as connectors
from .references import ref

SCHEMA = "bakata-stage3-capture-plan-v1"

MAX_PRODUCTS = 10000
MAX_SOURCES = 20

_PRODUCT_FIELDS = ("identity", "pareto_layer", "query_ref")
_POLICY_FIELDS = ("max_calls_per_source", "max_calls_total", "window_days")
_POLICY_BOUNDS = {
    "max_calls_per_source": (1, 1000),
    "max_calls_total": (1, 100000),
    "window_days": (1, 30),
}
_IDENTITY = re.compile(r"[0-9a-f]{64}")
# Same literals as the non-authorized AUTHORIZATION_STATES: a blocked
# operation is kept in the plan and says why, never silently omitted.
_BLOCKED_REASONS = {
    "requires_approval": "requires_approval",
    "human_only": "human_only",
    "restricted": "restricted",
}


def _validate_policy(policy):
    if not isinstance(policy, dict) or set(policy) != set(_POLICY_FIELDS):
        raise ValueError("Unexpected capture plan policy")
    validated = {}
    for field in _POLICY_FIELDS:
        value = policy[field]
        minimum, maximum = _POLICY_BOUNDS[field]
        # ``type(...) is int`` rejects bool, which subclasses int.
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("Invalid capture plan policy")
        validated[field] = value
    return validated


def _validate_products(products):
    if not isinstance(products, list) or not 1 <= len(products) <= MAX_PRODUCTS:
        raise ValueError("Invalid product list")
    validated = []
    seen = set()
    for entry in products:
        if not isinstance(entry, dict) or set(entry) != set(_PRODUCT_FIELDS):
            raise ValueError("Unexpected product entry")
        identity = entry["identity"]
        if not isinstance(identity, str) or _IDENTITY.fullmatch(identity) is None:
            raise ValueError("Invalid product identity")
        if identity in seen:
            raise ValueError("Duplicate product identity")
        seen.add(identity)
        layer = entry["pareto_layer"]
        if type(layer) is not int or layer < 1:
            raise ValueError("Invalid Pareto layer")
        # references.ref rejects spaces, "://" and anything outside
        # [A-Za-z0-9._-] (1..128 chars), so a URL can never pass as a ref.
        validated.append({
            "identity": identity,
            "pareto_layer": layer,
            "query_ref": ref(entry["query_ref"]),
        })
    validated.sort(key=lambda product: (product["pareto_layer"], product["identity"]))
    return validated


def _validate_sources(sources, today):
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES:
        raise ValueError("Invalid source list")
    validated = []
    seen = set()
    for entry in sources:
        declaration = connectors.declare(entry, today=today)
        source_kind = declaration["source_kind"]
        if source_kind in seen:
            raise ValueError("Duplicate source kind")
        seen.add(source_kind)
        validated.append(declaration)
    validated.sort(key=lambda declaration: declaration["source_kind"])
    return validated


def plan(products, sources, *, policy, today):
    """Build a deterministic capture plan for ``products`` x ``sources``.

    ``products`` is a list of 1..10000 ``{"identity", "pareto_layer",
    "query_ref"}`` entries (unique hex-64 identities, layers >= 1);
    ``sources`` a list of 1..20 declarations valid for
    ``evidence_connector.declare`` (unique ``source_kind``); ``policy`` an
    exact ``{"max_calls_per_source", "max_calls_total", "window_days"}``
    mapping; and ``today`` the caller-supplied UTC date forwarded to
    ``declare``. Every product is paired with every source, layer 1 first
    (all layers included), one planned call each. Exceeding either call
    limit raises ``ValueError`` (fail closed, never truncated). This is a
    plan only: nothing is fetched, dispatched or authorized by it.
    """
    validated_policy = _validate_policy(policy)
    validated_products = _validate_products(products)
    declarations = _validate_sources(sources, today)
    if len(validated_products) > validated_policy["max_calls_per_source"]:
        raise ValueError("Planned calls per source exceed the policy limit")
    if len(validated_products) * len(declarations) > validated_policy["max_calls_total"]:
        raise ValueError("Planned calls exceed the total policy limit")

    operations = []
    by_source = {}
    by_authorization_state = {}
    executable_count = 0
    for product in validated_products:
        for declaration in declarations:
            executable = connectors.capture_allowed(declaration)
            operation = {
                "identity": product["identity"],
                "pareto_layer": product["pareto_layer"],
                "source_kind": declaration["source_kind"],
                "access_mode": declaration["access_mode"],
                "authorization_state": declaration["authorization_state"],
                "query_ref": product["query_ref"],
                "ttl_seconds": declaration["ttl_seconds"],
                "dedupe_fields": list(declaration["dedupe_fields"]),
                "provenance_fields": list(declaration["provenance_fields"]),
                "planned_calls": 1,
                "executable": executable,
            }
            if executable:
                executable_count += 1
            else:
                operation["blocked_reason"] = _BLOCKED_REASONS[
                    declaration["authorization_state"]]
            operations.append(operation)
            kind = declaration["source_kind"]
            by_source[kind] = by_source.get(kind, 0) + 1
            state = declaration["authorization_state"]
            by_authorization_state[state] = by_authorization_state.get(state, 0) + 1

    return {
        "schema": SCHEMA,
        "generated_for": {
            "products": len(validated_products),
            "sources": len(declarations),
            "window_days": validated_policy["window_days"],
        },
        "policy": validated_policy,
        "operations": operations,
        "totals": {
            "operations": len(operations),
            "executable": executable_count,
            "blocked": len(operations) - executable_count,
            "by_source": {kind: by_source[kind] for kind in sorted(by_source)},
            "by_authorization_state": {
                state: by_authorization_state[state]
                for state in sorted(by_authorization_state)
            },
        },
        "external_queries_allowed": False,
        "commercial_authorized": False,
        "dispatch_authorized": False,
    }
