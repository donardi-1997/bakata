#!/usr/bin/env python3
"""Inventory pinned public container inputs and stage exact Python dependency lists."""
import argparse
import ast
from collections import Counter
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
COMPOSE_NAMES = {"compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}
RUNTIME_MANIFEST = "infra/bqi-lightsail/runtime-manifest.json"
DEPLOYMENT_IMAGE_SOURCES = {
    "scripts/bba-qa-deploy.sh",
    "scripts/bqi-lightsail-bootstrap.sh",
    "scripts/bqi-lightsail-validate.py",
    "scripts/deploy-production-rc3.sh",
    "scripts/deploy-production-dropi-overlay.sh",
}
TASK_DEFINITION_SOURCES = {
    "infra/research-aws/foundation.json",
    "infra/research-aws/proxy-task.json",
}
DYNAMIC_COMPOSE_IMAGES = {
    "infra/research-lab/compose.json": Counter({"BAKATA_LAB_IMAGE": 2}),
    "infra/bth/compose.intelligence.yaml": Counter({"BTH_INTELLIGENCE_IMAGE": 2}),
    "infra/security-candidates/compose-root-fpm.override.yaml": Counter({
        "BAKATA_CANDIDATE_MARIADB_IMAGE": 1,
        "BAKATA_CANDIDATE_WP_FPM_IMAGE": 1,
        "BAKATA_CANDIDATE_WP_CLI_IMAGE": 1,
        "BAKATA_CANDIDATE_NGINX_IMAGE": 1,
    }),
    "infra/security-candidates/compose-bqi-fpm.override.yaml": Counter({
        "BAKATA_CANDIDATE_MARIADB_IMAGE": 1,
        "BAKATA_CANDIDATE_WP_FPM_IMAGE": 1,
        "BAKATA_CANDIDATE_BQI_WP_CLI_IMAGE": 1,
        "BAKATA_CANDIDATE_NGINX_IMAGE": 1,
    }),
    "infra/security-candidates/compose-bqi-lightsail-fpm.override.yaml": Counter({
        "BAKATA_CANDIDATE_MARIADB_IMAGE": 1,
        "BAKATA_CANDIDATE_WP_FPM_IMAGE": 1,
        "BAKATA_CANDIDATE_BQI_WP_CLI_IMAGE": 1,
        "BAKATA_CANDIDATE_NGINX_IMAGE": 1,
    }),
}
REQUIRED_INVENTORY_SOURCES = {
    RUNTIME_MANIFEST,
    *DEPLOYMENT_IMAGE_SOURCES,
    *TASK_DEFINITION_SOURCES,
    *DYNAMIC_COMPOSE_IMAGES,
}
PYTHON_INPUTS = {
    "coordinator": "infra/research-aws/coordinator-requirements.lock",
    "agentcore-pilot": "services/intelligence/requirements-agentcore-pilot.txt",
}


def _normalized_pin(path, ref):
    pinned = PIN.fullmatch(ref)
    if not pinned:
        raise ValueError(f"{path}: unreviewed or unpinned image {ref}")
    return pinned[1] + "@sha256:" + pinned[2]


def _compose_file(path):
    name = Path(path).name
    return name in COMPOSE_NAMES or path in DYNAMIC_COMPOSE_IMAGES


def _compose_image_values(path, source):
    if Path(path).name == "compose.json":
        data = json.loads(source)
        services = data.get("services")
        if not isinstance(services, dict) or not services:
            raise ValueError(f"{path}: malformed Compose services")
        values = []
        for service in services.values():
            if not isinstance(service, dict):
                raise ValueError(f"{path}: malformed Compose service")
            if "image" in service:
                values.append(service["image"])
        if not values:
            raise ValueError(f"{path}: Compose has no image declarations")
        return values
    return [
        match[1].strip().strip("'\"")
        for line in source.splitlines()
        if (match := re.match(r"^\s*image:\s*(.*?)\s*(?:#.*)?$", line))
    ]


def _dynamic_compose_variable(path, ref):
    match = re.fullmatch(r"\$\{([A-Z][A-Z0-9_]*):\?[^}]+\}", ref)
    if not match:
        return None
    variable = match[1]
    if path.startswith("infra/security-candidates/"):
        if (path in DYNAMIC_COMPOSE_IMAGES
                and variable in DYNAMIC_COMPOSE_IMAGES[path]):
            return variable
        return None
    expected_error = {
        "infra/research-lab/compose.json": "required",
        "infra/bth/compose.intelligence.yaml": "Set local BTH image",
    }
    if path in expected_error and ref == "${" + variable + ":?" + expected_error[path] + "}":
        expected_variable = {
            "infra/research-lab/compose.json": "BAKATA_LAB_IMAGE",
            "infra/bth/compose.intelligence.yaml": "BTH_INTELLIGENCE_IMAGE",
        }[path]
        if variable == expected_variable:
            return variable
    return None


def validate_dynamic_compose(path, source, root):
    """Allow only reviewed dynamic Compose slots with an exact caller contract."""
    expected = DYNAMIC_COMPOSE_IMAGES.get(path)
    if expected is None:
        return
    actual = Counter()
    for ref in _compose_image_values(path, source):
        variable = _dynamic_compose_variable(path, ref)
        if variable is None:
            raise ValueError(f"{path}: unreviewed dynamic image reference {ref}")
        actual[variable] += 1
    if actual != expected:
        raise ValueError(f"{path}: dynamic image slots changed")

    if path == "infra/research-lab/compose.json":
        caller = (root / "scripts/run-research-local-lab.py").read_text(encoding="utf-8")
        if ('image="bakata-research-lab:"+token' not in caller
                or "BAKATA_LAB_IMAGE=image" not in caller
                or '"infra/research-aws/proxy.Dockerfile"' not in caller):
            raise ValueError(f"{path}: local image is not bound to its pinned build recipe")
    elif path == "infra/bth/compose.intelligence.yaml":
        caller = (root / "scripts/bth-pilot.sh").read_text(encoding="utf-8")
        if ('export BTH_INTELLIGENCE_IMAGE="bth-intelligence:$(git rev-parse HEAD)"'
                not in caller
                or 'docker build --network none --tag "$BTH_INTELLIGENCE_IMAGE" services/intelligence'
                not in caller):
            raise ValueError(f"{path}: local image is not bound to its pinned build recipe")


def image_refs(path, source):
    """Literal FROM/image entries only; fail closed if an external reference is mutable."""
    name = Path(path).name
    docker = name.startswith("Dockerfile") or name.endswith(".Dockerfile")
    compose = _compose_file(path)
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
    if docker:
        values = [
            match[1]
            for line in source.splitlines()
            if (match := re.match(r"^\s*FROM\s+(\S+)", line, re.I))
        ]
    else:
        values = _compose_image_values(path, source)
    for ref in values:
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
        if compose and _dynamic_compose_variable(path, ref):
            continue  # Validated separately; runtime candidate values are scanned at build time.
        refs.add(_normalized_pin(path, ref))
    return refs


def runtime_manifest_refs(source):
    data = json.loads(source)
    images = data.get("images")
    if data.get("schema") != 1 or not isinstance(images, dict) or set(images) != {"wordpress", "db"}:
        raise ValueError(f"{RUNTIME_MANIFEST}: unexpected runtime manifest schema or image set")
    if any(not isinstance(ref, str) for ref in images.values()):
        raise ValueError(f"{RUNTIME_MANIFEST}: image references must be strings")
    return {_normalized_pin(RUNTIME_MANIFEST, ref) for ref in images.values()}


def _task_digest_is_required(rules, parameter):
    def equals_empty(expression):
        if not isinstance(expression, dict) or "Fn::Equals" not in expression:
            return False
        pair = expression["Fn::Equals"]
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        return pair in ([{"Ref": parameter}, ""], ["", {"Ref": parameter}])

    def contains_assertion(value):
        if isinstance(value, dict):
            negated = value.get("Fn::Not")
            if isinstance(negated, list) and len(negated) == 1 and equals_empty(negated[0]):
                return True
            return any(contains_assertion(child) for child in value.values())
        if isinstance(value, list):
            return any(contains_assertion(child) for child in value)
        return False

    return contains_assertion(rules)


def task_definition_refs(path, source):
    """Validate CloudFormation ECS image slots, including URI@digest substitutions."""
    data = json.loads(source)
    parameters = data.get("Parameters", {})
    resources = data.get("Resources", {})
    task_definitions = [
        (name, resource) for name, resource in resources.items()
        if isinstance(resource, dict) and resource.get("Type") == "AWS::ECS::TaskDefinition"
    ]
    if not task_definitions:
        raise ValueError(f"{path}: no ECS task definitions found")

    refs = set()
    for task_name, task in task_definitions:
        properties = task.get("Properties", {})
        containers = properties.get("ContainerDefinitions")
        if not isinstance(containers, list) or not containers:
            raise ValueError(f"{path}: {task_name} has no container definitions")
        if not task.get("Condition"):
            raise ValueError(f"{path}: {task_name} task definition must remain opt-in")
        for container in containers:
            if not isinstance(container, dict) or "Image" not in container:
                raise ValueError(f"{path}: malformed container image in {task_name}")
            image = container["Image"]
            if isinstance(image, str):
                refs.add(_normalized_pin(path, image))
                continue
            template = (
                image.get("Fn::Sub")
                if isinstance(image, dict) and set(image) == {"Fn::Sub"}
                else None
            )
            match = re.fullmatch(
                r"\$\{([A-Za-z][A-Za-z0-9]*)Repository\.RepositoryUri\}"
                r"@\$\{([A-Za-z][A-Za-z0-9]*)ImageDigest\}",
                template or "",
            )
            if not match or match[1] != match[2]:
                raise ValueError(f"{path}: {task_name} has an unreviewed dynamic image")
            prefix = match[1]
            repository_name = prefix + "Repository"
            digest_name = prefix + "ImageDigest"
            repository = resources.get(repository_name, {})
            parameter = parameters.get(digest_name, {})
            allowed = parameter.get("AllowedPattern")
            if (repository.get("Type") != "AWS::ECR::Repository"
                    or parameter.get("Type") != "String"
                    or parameter.get("Default") != ""
                    or allowed not in ("^$|^sha256:[0-9a-f]{64}$", "^$|^sha256:[a-f0-9]{64}$")
                    or not _task_digest_is_required(data.get("Rules", {}), digest_name)):
                raise ValueError(f"{path}: {task_name} image digest is not constrained and required")
    return refs


def deployment_script_refs(path, source, root=None):
    """Read concrete image pins from deployment-time guards and approvals."""
    if path == "scripts/bba-qa-deploy.sh":
        values = re.findall(r"^readonly WP_IMAGE=['\"]([^'\"]+)['\"]\s*$", source, re.M)
        if len(values) != 1:
            raise ValueError(f"{path}: expected exactly one pinned WP_IMAGE")
        return {_normalized_pin(path, values[0])}

    if path == "scripts/bqi-lightsail-bootstrap.sh":
        matches = re.findall(
            r'assert\s+p\["(database_image|wordpress_image|wpcli_source)"\]'
            r'\s*==\s*"([^"]+)"',
            source,
        )
        values = dict(matches)
        if (len(matches) != 3
                or set(values) != {"database_image", "wordpress_image", "wpcli_source"}):
            raise ValueError(f"{path}: runtime approval image pins are incomplete")
        return {_normalized_pin(path, ref) for ref in values.values()}

    if path == "scripts/bqi-lightsail-validate.py":
        tree = ast.parse(source, filename=path)
        assignments = []
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "EXPECTED"
                    for target in node.targets):
                assignments.append(node)
        if len(assignments) != 1:
            raise ValueError(f"{path}: expected exactly one resolved Compose image contract")
        expected = ast.literal_eval(assignments[0].value)
        if not isinstance(expected, dict) or set(expected) != {"db", "wordpress", "cli"}:
            raise ValueError(f"{path}: resolved Compose image contract is incomplete")
        if expected["cli"] not in LOCAL:
            raise ValueError(f"{path}: local CLI build output changed unexpectedly")
        return {_normalized_pin(path, expected[key]) for key in ("db", "wordpress")}

    if path in {
            "scripts/deploy-production-rc3.sh",
            "scripts/deploy-production-dropi-overlay.sh"}:
        if root is None:
            raise ValueError(f"{path}: Compose source is required to resolve deployment image guards")
        checks = re.findall(
            r"""docker inspect --format '\{\{\.Image\}\}' "\$(wp|db)"\) == sha256:([0-9a-f]{64})""",
            source,
        )
        by_service = dict(checks)
        if (len(checks) != 2 or set(by_service) != {"wp", "db"}
                or len(set(by_service.values())) != 2):
            raise ValueError(f"{path}: deployment image identity guards are incomplete")
        compose_refs = image_refs(
            "compose.yaml", (root / "compose.yaml").read_text(encoding="utf-8")
        )
        by_digest = {ref.rsplit("@sha256:", 1)[1]: ref for ref in compose_refs}
        if any(digest not in by_digest for digest in by_service.values()):
            raise ValueError(f"{path}: deployment image guard is not tied to the root Compose pins")
        return {by_digest[digest] for digest in by_service.values()}

    raise ValueError(f"{path}: no deployment image parser is defined")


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
    paths = {path for path in raw.decode("utf-8").split("\0") if path}
    missing = REQUIRED_INVENTORY_SOURCES - paths
    if missing:
        raise ValueError("required image inventory sources are missing: " + ", ".join(sorted(missing)))
    refs = set()
    for path in sorted(paths):
        name = Path(path).name
        if name.startswith("Dockerfile") or name.endswith(".Dockerfile") or _compose_file(path):
            source = (root / path).read_text(encoding="utf-8")
            refs |= image_refs(path, source)
            validate_dynamic_compose(path, source, root)
        if path == RUNTIME_MANIFEST:
            refs |= runtime_manifest_refs((root / path).read_text(encoding="utf-8"))
        if path in DEPLOYMENT_IMAGE_SOURCES:
            refs |= deployment_script_refs(
                path, (root / path).read_text(encoding="utf-8"), root
            )
        if path in TASK_DEFINITION_SOURCES:
            refs |= task_definition_refs(path, (root / path).read_text(encoding="utf-8"))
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
