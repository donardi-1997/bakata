#!/usr/bin/env python3
"""Inventory pinned public container inputs and stage exact Python dependency lists."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

PIN = re.compile(r"([a-z0-9][a-z0-9./_-]*)(?::[A-Za-z0-9_.-]+)?@sha256:([a-f0-9]{64})")
ARG = re.compile(r"^\s*ARG\s+([A-Za-z_][A-Za-z0-9_]*)=([^\s#]+)\s*$")
ARG_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
REQ = re.compile(r"([A-Za-z0-9_.-]+)==([0-9][A-Za-z0-9_.+!-]*)(?: --hash=sha256:[a-f0-9]{64})?")
LOCAL = {"bakata-bqi-qa-wp-cli:7.1.5", "bakata-lightsail-qa-wp-cli:7.1.5"}
PYTHON_INPUTS = {
    "coordinator": "infra/research-aws/coordinator-requirements.lock",
    "agentcore-pilot": "services/intelligence/requirements-agentcore-pilot.txt",
}


def image_refs(path, source):
    """Literal FROM/image entries only; fail closed if an external reference is mutable."""
    name = Path(path).name
    docker = name.startswith("Dockerfile") or name.endswith(".Dockerfile")
    compose = name in {"compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}
    if not (docker or compose):
        return set()
    refs = set()
    build_args = {}
    if docker:
        for line in source.splitlines():
            argument = ARG.match(line)
            if argument:
                if argument[1] in build_args:
                    raise ValueError(f"{path}: duplicate image build argument {argument[1]}")
                build_args[argument[1]] = argument[2]
    for line in source.splitlines():
        match = (re.match(r"^\s*FROM\s+(\S+)", line, re.I) if docker
                 else re.match(r"^\s*image:\s*([^\s#]+)", line))
        if not match:
            continue
        ref = match[1].strip("'\"")
        if docker:
            variable = ARG_REF.fullmatch(ref)
            if variable:
                if variable[1] not in build_args:
                    raise ValueError(f"{path}: FROM references an undefined image argument")
                ref = build_args[variable[1]]
        if compose and ref in LOCAL:
            continue  # Locally built output, not a registry base image.
        if docker and ref == "scratch":
            continue
        pinned = PIN.fullmatch(ref)
        if not pinned:
            raise ValueError(f"{path}: unreviewed or unpinned image {ref}")
        refs.add(pinned[1] + "@sha256:" + pinned[2])
    return refs


def requirements(source, require_hash=False):
    """Preserve every exact declared version; never resolve/install untrusted packages."""
    result = {}
    for line in source.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = REQ.fullmatch(line)
        if not match or (require_hash and " --hash=sha256:" not in line):
            raise ValueError("unsupported or unpinned Python requirement")
        key = re.sub(r"[-_.]+", "-", match[1]).lower()
        if key in result:
            raise ValueError("duplicate normalized Python requirement")
        result[key] = match[2]
    if not result:
        raise ValueError("empty Python input")
    return result


def stage(root, out):
    for group, path in PYTHON_INPUTS.items():
        pins = requirements((root / path).read_text(encoding="utf-8"), group == "coordinator")
        target = out / group
        target.mkdir(parents=True, exist_ok=True)
        (target / "requirements.txt").write_text(
            "".join(f"{name}=={version}\n" for name, version in sorted(pins.items())), encoding="utf-8")


def verify_sbom(requirements_path, sbom_path):
    expected = requirements(requirements_path.read_text(encoding="utf-8"))
    data = json.loads(sbom_path.read_text(encoding="utf-8"))
    if data.get("bomFormat") != "CycloneDX":
        raise ValueError("invalid SBOM format")
    actual = {(re.sub(r"[-_.]+", "-", str(c.get("name", ""))).lower(), c.get("version"))
              for c in data.get("components", [])}
    if set(expected.items()) - actual:
        raise ValueError("SBOM omitted declared Python components")


def inventory(root):
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    refs = set()
    for path in raw.decode("utf-8").split("\0"):
        name = Path(path).name
        if name.startswith("Dockerfile") or name.endswith(".Dockerfile") or name in {
                "compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}:
            refs |= image_refs(path, (root / path).read_text(encoding="utf-8"))
    if not refs or len(refs) > 24:
        raise ValueError("missing or oversized image inventory")
    return {"include": [{"name": f"image-{i:02d}", "image": image}
                        for i, image in enumerate(sorted(refs), 1)]}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["inventory", "stage", "verify-sbom"])
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--out", type=Path)
    p.add_argument("--requirements", type=Path)
    p.add_argument("--sbom", type=Path)
    args = p.parse_args()
    if args.mode == "inventory":
        data = json.dumps(inventory(args.root), separators=(",", ":"))
        print(data)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                out.write("matrix=" + data + "\n")
    elif args.mode == "stage":
        stage(args.root, args.out)
    else:
        verify_sbom(args.requirements, args.sbom)


if __name__ == "__main__":
    main()
