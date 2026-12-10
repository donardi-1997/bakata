#!/usr/bin/env python3
"""Validate and summarize a BCS Control projection for Control Bakatá.

Reads the versioned aggregate document, enforces its JSON Schema subset and
rejects leaked identities. It never prints personal data.

Usage:
  python scripts/bcs_control_ingest.py infra/bcs/control-projection.example.json
  python scripts/bcs_control_ingest.py --max-age 900 projection.json
Exit codes: 0 valid, 2 invalid, 3 stale.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCHEMA_ID = "bakata-bcs-control-v1"
DEFAULT_SCHEMA = Path(__file__).resolve().parent.parent / "services" / "contracts" / "bcs" / "control-projection-v1.schema.json"
FORBIDDEN_KEYS = re.compile(r"(?:^|_)(?:phone|phone_number|bsuid|email|name|address|body|text|caption|wa_id|to|username)$")


def _is_type(value, expected):
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }.get(expected, False)


def validate(value, schema, path="$"):
    """Subset of JSON Schema 2020-12 used by the BCS contract."""
    errors = []
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, expected) for expected in types):
            return [f"{path}: expected {'|'.join(types)}"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: const mismatch")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: not in enum")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above maximum")
    if isinstance(value, str):
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: too long")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: pattern mismatch")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}.{key}: required")
        for key, child in value.items():
            if key in schema.get("properties", {}):
                errors += validate(child, schema["properties"][key], f"{path}.{key}")
            elif schema.get("additionalProperties", True) is False:
                errors.append(f"{path}.{key}: additional property")
    if isinstance(value, list):
        if "items" in schema:
            for index, child in enumerate(value):
                errors += validate(child, schema["items"], f"{path}[{index}]")
        if schema.get("uniqueItems") and len(value) != len({json.dumps(item, sort_keys=True) for item in value}):
            errors.append(f"{path}: items not unique")
    return errors


def pii_findings(document, path="$"):
    findings = []
    if isinstance(document, dict):
        for key, value in document.items():
            if FORBIDDEN_KEYS.search(str(key).lower()):
                findings.append(f"{path}.{key}: forbidden key")
            findings += pii_findings(value, f"{path}.{key}")
    elif isinstance(document, list):
        for index, value in enumerate(document):
            findings += pii_findings(value, f"{path}[{index}]")
    elif isinstance(document, str):
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", document):
            findings.append(f"{path}: email")
        elif re.fullmatch(r"[A-Z]{2}\.(?:ENT\.)?[A-Za-z0-9]{1,128}", document):
            findings.append(f"{path}: bsuid")
        elif re.fullmatch(r"\+?\d{10,15}", document):
            findings.append(f"{path}: phone-like")
    return findings


def summarize(document):
    health = document["health"]
    conversations = document["conversations"]
    messages = document["messages"]
    quality = document["quality"]
    commerce = document["commerce"]
    enabled = ",".join(key for key, value in document["activation"].items() if value is True) or "none"
    return (f"BCS health={'ok' if health['ok'] else 'attention'} conversations={conversations['total']} "
            f"open={conversations['open']} human={conversations['human']} handoffs={conversations['handoffs']} "
            f"messages={messages['recorded']} failed={messages['failed']} ambiguous={messages['ambiguous']} "
            f"fallbacks={quality['ai_fallbacks']} cost_minor={commerce['cost_minor']} activation={enabled}")


def check(document, schema, max_age=None, now=None):
    errors = validate(document, schema) + pii_findings(document)
    if document.get("schema") != SCHEMA_ID:
        errors.append("$: unsupported schema")
    if max_age is not None and now is not None and now - int(document.get("generated_at", 0)) > max_age:
        errors.append("$: stale projection")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, help="projection JSON (default: stdin)")
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--max-age", type=int, default=None, help="seconds before the projection is stale")
    parser.add_argument("--now", type=int, default=None, help="epoch to evaluate staleness (default: current time)")
    args = parser.parse_args(argv)

    raw = args.input.read_text(encoding="utf-8") if args.input else sys.stdin.read()
    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    try:
        document = json.loads(raw)
    except json.JSONDecodeError:
        print("invalid projection: not JSON", file=sys.stderr)
        return 2
    if not isinstance(document, dict):
        print("invalid projection: expected an object", file=sys.stderr)
        return 2
    now = args.now if args.now is not None else int(__import__("time").time())
    errors = check(document, schema, args.max_age, now)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 3 if any("stale" in error for error in errors) else 2
    print(summarize(document))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
