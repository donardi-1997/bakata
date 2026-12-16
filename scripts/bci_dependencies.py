#!/usr/bin/env python3
"""Validate existing immutable dependency inputs; never download or execute them."""
import base64
import binascii
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

VERSION = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")
PY_PIN = re.compile(r"[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9.+!_-]* --hash=sha256:[0-9a-f]{64}")
IMAGE = re.compile(r"[\w./:-]+@sha256:[0-9a-f]{64}")


def check_npm(package, lock):
    if lock.get("lockfileVersion") != 3 or lock.get("name") != package.get("name"):
        raise ValueError("unexpected npm lock identity/version")
    entries = lock["packages"]
    root = entries[""]
    if root.get("name") != package.get("name"):
        raise ValueError("npm root identity mismatch")
    direct = set()
    for key in ("dependencies", "devDependencies", "optionalDependencies"):
        deps = package.get(key, {})
        if deps != root.get(key, {}):
            raise ValueError("npm manifest and lock disagree")
        for name, version in deps.items():
            if not VERSION.fullmatch(version) or entries["node_modules/" + name]["version"] != version:
                raise ValueError("npm direct version must be exact")
            direct.add(name)
    if not direct:
        raise ValueError("npm lock has no direct dependencies")
    for name, entry in entries.items():
        if name == "":
            continue
        if not name.startswith("node_modules/") or entry.get("link") or not VERSION.fullmatch(entry["version"]):
            raise ValueError("unexpected npm package entry")
        url = urlsplit(entry["resolved"])
        if url.scheme != "https" or url.netloc != "registry.npmjs.org" or not url.path.endswith(".tgz") or url.query or url.fragment:
            raise ValueError("npm source is not approved registry tarball")
        integrity = entry["integrity"]
        if not integrity.startswith("sha512-"):
            raise ValueError("npm tarball missing SHA-512 integrity")
        try:
            decoded = base64.b64decode(integrity[7:], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("invalid npm integrity") from exc
        if len(decoded) != 64:
            raise ValueError("invalid npm integrity length")
    return len(entries) - 1


def check_python(text):
    pins = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not PY_PIN.fullmatch(line):
            raise ValueError("Python requirement not exact and SHA-256 pinned")
        name = re.sub(r"[-_.]+", "-", line.split("==", 1)[0]).lower()
        if name in pins:
            raise ValueError("duplicate Python requirement")
        pins.add(name)
    if not pins:
        raise ValueError("empty Python lock")
    return len(pins)


def check_compose(text):
    # Narrow contract for the current literal image declarations; not a YAML parser.
    # A future Compose interpolation or quoted format requires reviewed adaptation.
    images = [line.split("image:", 1)[1].strip() for line in text.splitlines()
              if re.match(r"^\s+image:", line)]
    if len(images) < 3 or any(not IMAGE.fullmatch(image) for image in images):
        raise ValueError("Compose image declarations must remain digest pinned")
    return len(images)


def check_dockerfile(text):
    # External bases must stay digest pinned; `FROM <stage>` references to a
    # stage defined earlier in the same file are internal and not counted.
    stages = set()
    bases = 0
    for line in text.splitlines():
        match = re.match(r"^\s*FROM\s+([^\s]+)(?:\s+AS\s+([^\s]+))?\s*$", line,
                         re.IGNORECASE)
        if not match:
            continue
        ref, stage = match.group(1), match.group(2)
        if ref in stages:
            pass
        elif IMAGE.fullmatch(ref):
            bases += 1
        else:
            raise ValueError("Dockerfile base images must remain digest pinned")
        if stage:
            stages.add(stage)
    if not bases:
        raise ValueError("Dockerfile base images must remain digest pinned")
    return bases


def main():
    root = Path(__file__).resolve().parents[1]
    try:
        npm = check_npm(
            json.loads((root / "qa/package.json").read_text()),
            json.loads((root / "qa/package-lock.json").read_text()),
        )
        python = check_python((root / "infra/research-aws/coordinator-requirements.lock").read_text())
        ci_test_python = check_python(
            (root / "services/intelligence/ci-test-requirements.lock").read_text())
        images = check_compose((root / "compose.yaml").read_text())
        dockerfile = check_dockerfile((root / "services/intelligence/Dockerfile").read_text())
    except (OSError, TypeError, KeyError, AttributeError, ValueError) as exc:
        print("BCI dependency contract failed: " + str(exc), file=sys.stderr)
        return 1
    print(json.dumps({"npm_tarballs": npm, "python_hashed_pins": python,
                      "ci_test_python_hashed_pins": ci_test_python,
                      "compose_digest_images": images, "dockerfile_digest_bases": dockerfile,
                      "scope": "static lock format; not provenance or vulnerability scanning"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
