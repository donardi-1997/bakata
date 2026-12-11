#!/usr/bin/env python3
"""Solo candidate publication, deliberately not a deployment or release tool.

Run only on the reviewed, trusted local Linux workstation, not on a runtime
host. Approval files are local, hash-bound audit records, not signatures or
IAM enforcement. The human federation principal and actual IAM policy must
be audited separately before any use.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

import ecr_solo_preflight as pre
from ecr_candidate_publish import candidate_tag, manifest_digest, REGISTRY, MEDIA
from ecr_release_preflight import require, read, sha256, HASH
from security_candidate_bundle import validate_reports

APPROVAL_TTL = 3600
ROLE_SECONDS = 3600
TRIVY_VERSION = "0.77.0"
TRIVY_ARCHIVE_SHA = "c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6"
TRIVY_URL = ("https://github.com/aquasecurity/trivy/releases/download/v" +
             TRIVY_VERSION + "/trivy_" + TRIVY_VERSION + "_Linux-64bit.tar.gz")
SOCKET = "unix:///var/run/docker.sock"
OPERATOR = re.compile(r"arn:aws:iam::" + pre.ACCOUNT +
                      r":role/aws-reserved/sso\.amazonaws\.com/(?:[a-z0-9-]+/)?"
                      r"AWSReservedSSO_[A-Za-z0-9_]+_[a-f0-9]{16}")
NONCE = re.compile(r"[0-9a-f]{32}")
PROFILE = re.compile(r"[A-Za-z0-9_.@+-]{1,128}")


def now():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.isoformat(timespec="seconds")


def parse_time(value):
    require(type(value) is str, "invalid approval time")
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None and dt.utcoffset() == timedelta(0), "approval time must be UTC")
    return dt


def digest_value(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_local():
    require(sys.platform == "linux" and not os.environ.get("GITHUB_ACTIONS")
            and not os.environ.get("CI"), "use an isolated local Linux/WSL workstation, not CI or a runtime host")
    require(Path("/var/run/docker.sock").is_socket(), "local Docker socket required")


def require_outside_checkout(work):
    require(not work.is_relative_to(pre.ROOT.resolve()), "work directory must be outside the reviewed checkout")


def validate_source_identity(identity, operator_role):
    require(type(operator_role) is str and OPERATOR.fullmatch(operator_role)
            and not operator_role.endswith("/") and "//" not in operator_role
            and operator_role != pre.ROLE_ARN, "exact separately reviewed human role required")
    name = operator_role.rsplit("/", 1)[-1]
    arn = identity.get("Arn", "")
    prefix = f"arn:aws:sts::{pre.ACCOUNT}:assumed-role/{name}/"
    user_id = identity.get("UserId", "")
    require(identity.get("Account") == pre.ACCOUNT and type(arn) is str
            and arn.startswith(prefix) and re.fullmatch(r"[A-Za-z0-9+=,.@_-]{2,64}", arn[len(prefix):])
            and type(user_id) is str and re.fullmatch(r"AROA[A-Z0-9]+:[A-Za-z0-9+=,.@_-]{2,64}", user_id)
            and user_id.split(":", 1)[1] == arn[len(prefix):], "wrong source federated session")
    return {"Account": pre.ACCOUNT, "Arn": arn, "UserId": user_id}


def approval_for(receipt, receipt_hash, identity, operator_role, at, nonce):
    require(type(receipt_hash) is str and HASH.fullmatch(receipt_hash)
            and type(nonce) is str and NONCE.fullmatch(nonce), "invalid approval identity")
    require(receipt.get("status") == "solo-preflight-verified-not-authorized"
            and receipt.get("publication_authorized") is False
            and receipt.get("deployment_authorized") is False
            and receipt.get("account") == pre.ACCOUNT and receipt.get("region") == pre.REGION
            and receipt.get("publisher_role_arn") == pre.ROLE_ARN
            and receipt.get("source_ref") == pre.REF and receipt.get("workflow") == pre.WORKFLOW
            and receipt.get("repository") == pre.REPOSITORY
            and type(receipt.get("source_commit")) is str and pre.SHA.fullmatch(receipt["source_commit"])
            and type(receipt.get("run_id")) is str and pre.NUMBER.fullmatch(receipt["run_id"])
            and type(receipt.get("run_attempt")) is str and pre.NUMBER.fullmatch(receipt["run_attempt"])
            and set(receipt["images"]) == pre.TARGETS
            and HASH.fullmatch(receipt.get("release_index_sha256", "")), "invalid preflight receipt")
    at = at.replace(microsecond=0)
    return {"schema": 1, "status": "operator-approved-unsigned-candidates-only",
            "nonce": nonce, "approved_at": stamp(at),
            "expires_at": stamp(at + timedelta(seconds=APPROVAL_TTL)),
            "account": pre.ACCOUNT, "region": pre.REGION, "publisher_role_arn": pre.ROLE_ARN,
            "operator_role_arn": operator_role, "operator_session": validate_source_identity(identity, operator_role),
            "source_commit": receipt["source_commit"], "source_run_id": receipt["run_id"],
            "source_run_attempt": receipt["run_attempt"], "source_ref": pre.REF,
            "preflight_sha256": receipt_hash, "release_index_sha256": receipt["release_index_sha256"],
            "artifacts_sha256": digest_value(receipt["artifacts"]), "targets": sorted(pre.TARGETS),
            "unsigned_candidates_only": True, "deployment_authorized": False}


def validate_approval(approval, receipt, receipt_hash, identity, operator_role, at):
    issued = parse_time(approval.get("approved_at"))
    expected = approval_for(receipt, receipt_hash, identity, operator_role, issued, approval.get("nonce"))
    require(approval == expected, "approval does not bind exact evidence and operator session")
    require(issued <= at < parse_time(approval["expires_at"]), "approval expired or not yet valid")


def reverify(work, extracted):
    """Re-extract authenticated ZIPs; never trust previously extracted files."""
    path = work / "preflight.json"
    original_hash = sha256(path)
    receipt = read(path)
    commit, run, attempt = (receipt[k] for k in ("source_commit", "run_id", "run_attempt"))
    pre.checkout(commit)
    jobs, failures = pre.current_run(commit, run, attempt)
    endpoint = pre.API + f"actions/runs/{run}/artifacts?per_page=100"
    artifacts = pre.select_artifacts(pre.pages_list(pre.gh(endpoint, paginate=True), "artifacts"),
                                     commit, run, attempt)
    require(receipt.get("artifacts") == artifacts, "artifact metadata changed")
    (extracted / "zips").mkdir()
    for meta in artifacts.values():
        name = str(meta["id"]) + ".zip"
        src = work / "zips" / name
        require(src.is_file() and not src.is_symlink() and src.stat().st_size == meta["size"],
                "missing/unsafe stored ZIP")
        # Copy to private execution workspace; verify copied bytes during extraction.
        import shutil
        with src.open("rb") as inp, (extracted / "zips" / name).open("xb") as out:
            shutil.copyfileobj(inp, out, 1024 * 1024)
    recomputed = pre.inspect_files(extracted, commit, run, attempt, jobs, failures, artifacts)
    require(recomputed == receipt and sha256(path) == original_hash, "preflight evidence changed")
    refresh(receipt)
    return receipt, original_hash


def refresh(receipt):
    commit, run, attempt = (receipt[k] for k in ("source_commit", "run_id", "run_attempt"))
    pre.checkout(commit)
    pre.current_run(commit, run, attempt)
    endpoint = pre.API + f"actions/runs/{run}/artifacts?per_page=100"
    require(pre.select_artifacts(pre.pages_list(pre.gh(endpoint, paginate=True), "artifacts"),
                                 commit, run, attempt) == receipt["artifacts"], "live artifact metadata changed")


def source_env():
    # The trusted local profile is selected explicitly; no ambient AWS keys,
    # endpoint overrides or role configuration from environment variables.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AWS_")}
    env.update(AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true", AWS_CLI_AUTO_PROMPT="off",
               AWS_PAGER="", AWS_REGION=pre.REGION)
    return env


def run_command(args, *, env, cwd, capture=False, input_text=None, timeout=900):
    return subprocess.run(args, env=env, cwd=cwd, text=True, input=input_text,
                          stdout=subprocess.PIPE if capture else None,
                          check=True, timeout=timeout).stdout


def aws_command(args, env, cwd, profile=None, *, raw=False):
    command = ["aws", "--region", pre.REGION, "--no-cli-pager"]
    if profile is not None:
        require(PROFILE.fullmatch(profile), "invalid source profile")
        command += ["--profile", profile]
    if not raw:
        command += ["--output", "json"]
    value = run_command(command + list(args), env=env, cwd=cwd, capture=True, timeout=120)
    return value if raw else json.loads(value)


def session_env(response, approval, at):
    session = response["AssumedRoleUser"]
    expected_arn = f"arn:aws:sts::{pre.ACCOUNT}:assumed-role/{pre.ROLE_NAME}/bakata-ecr-{approval['nonce']}"
    credentials = response["Credentials"]
    expires = parse_time(credentials["Expiration"].replace("Z", "+00:00"))
    require(session.get("Arn") == expected_arn and at < expires <= at + timedelta(seconds=ROLE_SECONDS + 60),
            "unexpected assumed role identity or session lifetime")
    require(all(type(credentials.get(k)) is str and credentials[k] for k in
                ("AccessKeyId", "SecretAccessKey", "SessionToken")), "missing temporary credentials")
    env = source_env()
    # Force the child AWS CLI to use only the returned temporary session.
    env.update(AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull,
               AWS_ACCESS_KEY_ID=credentials["AccessKeyId"],
               AWS_SECRET_ACCESS_KEY=credentials["SecretAccessKey"],
               AWS_SESSION_TOKEN=credentials["SessionToken"],
               AWS_EC2_METADATA_DISABLED="true")
    return env, expected_arn, expires


def verify_repositories(response, target):
    rows = response.get("repositories", [])
    name = "bakata/runtime/" + target
    require(type(rows) is list and len(rows) == 1, "repository lookup mismatch")
    row = rows[0]
    require(row.get("registryId") == pre.ACCOUNT and row.get("repositoryName") == name
            and row.get("repositoryArn") == f"arn:aws:ecr:{pre.REGION}:{pre.ACCOUNT}:repository/{name}"
            and row.get("repositoryUri") == f"{REGISTRY}/{name}"
            and row.get("imageTagMutability") == "IMMUTABLE"
            and row.get("encryptionConfiguration", {}).get("encryptionType") in {"AES256", "KMS", "KMS_DSSE"}
            and row.get("imageScanningConfiguration", {}).get("scanOnPush") is True,
            "ECR repository properties mismatch")


def install_scanner(root):
    archive = root / "trivy.tar.gz"
    with urlopen(TRIVY_URL, timeout=120) as response, archive.open("xb") as out:
        require(response.geturl().startswith("https://"), "insecure scanner download")
        import shutil
        shutil.copyfileobj(response, out, 1024 * 1024)
    require(sha256(archive) == TRIVY_ARCHIVE_SHA, "Trivy archive checksum mismatch")
    binary = root / "trivy"
    with tarfile.open(archive, "r:gz") as tar:
        member = tar.getmember("trivy")
        require(member.isfile() and 0 < member.size < 512 * 1024 ** 2, "invalid scanner member")
        with tar.extractfile(member) as src, binary.open("xb") as out:
            import shutil
            shutil.copyfileobj(src, out, 1024 * 1024)
    binary.chmod(0o700)
    return binary


class LocalTools:
    def __init__(self, root):
        self.root = root
        self.config = root / "docker"
        self.config.mkdir()
        (self.config / "config.json").write_text("{}", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.upper().startswith(("AWS_", "DOCKER_", "TRIVY_", "GH_", "GITHUB_"))}
        self.env.update(DOCKER_HOST=SOCKET, DOCKER_CONFIG=str(self.config),
                        TRIVY_CACHE_DIR=str(root / "cache"))
        self.binary = install_scanner(root)
        self.ignore = root / "empty.trivyignore"
        self.ignore.touch()
        self.trivy_config = root / "trivy.yaml"
        self.trivy_config.write_text("{}\n", encoding="utf-8")

    def docker(self, *args, capture=False, input_text=None):
        return run_command(["docker", "--host", SOCKET, "--config", str(self.config), *args],
                           env=self.env, cwd=self.root, capture=capture, input_text=input_text)

    def identity(self, image, expected):
        require(self.docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}}/{{.Architecture}}",
                            capture=True).strip() == expected + " linux/amd64", "Docker image identity mismatch")

    def scan(self, image, source, directory, expected):
        directory.mkdir(parents=True, exist_ok=False)
        report = directory / "vulnerabilities.json"
        sbom = directory / "sbom.cdx.json"
        base = [str(self.binary), "--config", str(self.trivy_config), "image",
                "--ignorefile", str(self.ignore), "--image-src", source, "--platform", "linux/amd64"]
        run_command(base + ["--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--exit-code", "1",
                            "--format", "json", "--output", str(report), image], env=self.env, cwd=self.root)
        run_command(base + ["--format", "cyclonedx", "--output", str(sbom), image], env=self.env, cwd=self.root)
        validate_reports(read(report), read(sbom), expected)
        return {"vulnerabilities_sha256": sha256(report), "sbom_sha256": sha256(sbom)}


def approve(work, profile, operator_role, receipt_hash, output):
    require_local()
    require_outside_checkout(work)
    require_outside_checkout(output)
    with tempfile.TemporaryDirectory(prefix="bakata-ecr-approval-") as temp:
        root = Path(temp)
        receipt, actual_hash = reverify(work, root)
        require(receipt_hash == actual_hash, "operator supplied wrong preflight hash")
        identity = aws_command(("sts", "get-caller-identity"), source_env(), root, profile)
        validate_source_identity(identity, operator_role)
        print(json.dumps({"source": receipt["source_commit"], "run": receipt["run_id"],
                          "attempt": receipt["run_attempt"], "index": receipt["release_index_sha256"],
                          "account": pre.ACCOUNT, "role": pre.ROLE_ARN, "targets": sorted(pre.TARGETS)}, indent=2))
        require(sys.stdin.isatty() and input("Type APPROVE " + actual_hash + ": ") == "APPROVE " + actual_hash,
                "explicit operator approval required")
        row = approval_for(receipt, actual_hash, identity, operator_role, now(), secrets.token_hex(16))
        pre.write_new(output, row)
    return sha256(output)


def scan_then_assume(tools, root, out, receipt, receipt_hash, approval, approval_path,
                     approval_hash, profile, operator_role):
    require(set(receipt["images"]) == pre.TARGETS, "incomplete local scan set")
    for target, row in sorted(receipt["images"].items()):
        require(now() < parse_time(approval["expires_at"]), "publication approval expired")
        bundle = root / "bundles" / row["artifact"]
        m = read(bundle / "manifest.json")
        require(sha256(bundle / "image.tar.gz") == row["archive_sha256"], "archive changed")
        tools.docker("load", "-i", str(bundle / "image.tar.gz"))
        tools.identity(m["tag"], row["image_id"])
        tools.scan(row["image_id"], "docker", out / target / "local", row["image_id"])
    refresh(receipt)
    require(sha256(approval_path) == approval_hash, "approval changed during scan")
    identity = aws_command(("sts", "get-caller-identity"), source_env(), root, profile)
    validate_approval(approval, receipt, receipt_hash, identity, operator_role, now())
    session_name = "bakata-ecr-" + approval["nonce"]
    response = aws_command(("sts", "assume-role", "--role-arn", pre.ROLE_ARN, "--role-session-name",
                            session_name, "--duration-seconds", str(ROLE_SECONDS)), source_env(), root, profile)
    return session_env(response, approval, now())


def execute(work, profile, operator_role, approval_path, approval_hash):
    require_local()
    require_outside_checkout(work)
    require(HASH.fullmatch(approval_hash) and sha256(approval_path) == approval_hash, "approval file digest mismatch")
    approval = read(approval_path)
    # All retries need a new approval, even after partial publication. This
    # exclusive local marker is not a distributed lock or signed authorization.
    with tempfile.TemporaryDirectory(prefix="bakata-ecr-publish-") as temp:
        root = Path(temp)
        receipt, receipt_hash = reverify(work, root)
        identity = aws_command(("sts", "get-caller-identity"), source_env(), root, profile)
        validate_approval(approval, receipt, receipt_hash, identity, operator_role, now())
        require(sys.stdin.isatty() and input("Type PUBLISH " + approval_hash + ": ") == "PUBLISH " + approval_hash,
                "explicit publication confirmation required")
        out = work / ("publication-" + approval["nonce"])
        out.mkdir(exist_ok=False)
        pre.write_new(out / "started.json", {"approval_sha256": approval_hash, "deployment_authorized": False})
        tools = LocalTools(root)
        # All thirteen archives must pass a fresh local scan BEFORE obtaining
        # publication credentials or pushing any image.
        env, arn, expires = scan_then_assume(tools, root, out, receipt, receipt_hash,
                                              approval, approval_path, approval_hash, profile, operator_role)

        def aws(*args, raw=False):
            require(now() < min(expires, parse_time(approval["expires_at"])), "publication authorization expired")
            return aws_command(args, env, root, raw=raw)

        caller = aws("sts", "get-caller-identity")
        require(caller.get("Account") == pre.ACCOUNT and caller.get("Arn") == arn, "wrong publisher session")
        for target in sorted(pre.TARGETS):
            verify_repositories(aws("ecr", "describe-repositories", "--repository-names", "bakata/runtime/" + target), target)
        tag = candidate_tag(receipt)
        password = aws("ecr", "get-login-password", raw=True)
        entries = {}
        try:
            tools.docker("login", "--username", "AWS", "--password-stdin", REGISTRY, input_text=password)
            del password
            for target, row in sorted(receipt["images"].items()):
                require(now() < min(expires, parse_time(approval["expires_at"])), "publication authorization expired")
                repo = "bakata/runtime/" + target
                image_id = row["image_id"]
                remote_tag = f"{REGISTRY}/{repo}:{tag}"

                def lookup(selector):
                    key, value = next(iter(selector.items()))
                    result = aws("ecr", "batch-get-image", "--repository-name", repo,
                                 "--image-ids", f"{key}={value}", "--accepted-media-types", *sorted(MEDIA))
                    return manifest_digest(result, repo, selector, image_id)

                tools.identity(image_id, image_id)
                digest = lookup({"imageTag": tag})
                if digest is None:
                    tools.docker("tag", image_id, remote_tag)
                    tools.identity(remote_tag, image_id)
                    # A blocking Docker push is bounded by remaining approval
                    # time; the ECR token itself cannot be revoked by this code.
                    remaining = int((min(expires, parse_time(approval["expires_at"])) - now()).total_seconds())
                    require(remaining > 0, "publication authorization expired")
                    pre.write_new(out / target / "push-intent.json",
                                  {"image": remote_tag, "image_id": image_id,
                                   "approval_sha256": approval_hash,
                                   "status": "push-intent-outcome-unknown", "deployment_authorized": False})
                    run_command(["docker", "--host", SOCKET, "--config", str(tools.config), "push", remote_tag],
                                env=tools.env, cwd=root, timeout=remaining)
                    digest = lookup({"imageTag": tag})
                require(digest and lookup({"imageDigest": digest}) == digest, "registry digest verification failed")
                remote = f"{REGISTRY}/{repo}@{digest}"
                pre.write_new(out / target / "digest-observed.json",
                              {"image": remote, "image_id": image_id, "registry_manifest_digest": digest,
                               "status": "digest-observed-not-yet-rescanned", "deployment_authorized": False})
                tools.docker("pull", "--platform", "linux/amd64", remote)
                tools.identity(remote, image_id)
                scan = tools.scan(remote, "remote", out / target / "registry", image_id)
                entry = {"image": remote, "registry_manifest_digest": digest, "image_id": image_id,
                         "archive_sha256": row["archive_sha256"], **scan,
                         "signature_verified": False, "deployment_authorized": False}
                pre.write_new(out / target / "receipt.json", entry)
                entries[target] = entry
            require(set(entries) == pre.TARGETS
                    and now() < min(expires, parse_time(approval["expires_at"])), "incomplete or expired publication")
            pre.write_new(out / "publication.json",
                          {"schema": 1, "status": "published-unsigned-candidates-not-deployable",
                           "source_commit": receipt["source_commit"], "source_run_id": receipt["run_id"],
                           "source_run_attempt": receipt["run_attempt"], "approval_sha256": approval_hash,
                           "preflight_sha256": receipt_hash, "tag": tag, "images": entries,
                           "signature_verified": False, "deployment_authorized": False})
        finally:
            # Temporary Docker config is also removed on ordinary exit.
            try:
                tools.docker("logout", REGISTRY)
            finally:
                env.clear()
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("approve", "publish"):
        cmd = modes.add_parser(mode)
        cmd.add_argument("--work", type=Path, required=True)
        cmd.add_argument("--profile", required=True)
        cmd.add_argument("--operator-role-arn", required=True)
        cmd.add_argument("--approval", type=Path, required=True)
        cmd.add_argument("--preflight-sha256" if mode == "approve" else "--approval-sha256", required=True)
    args = parser.parse_args()
    if args.mode == "approve":
        result = approve(args.work.resolve(), args.profile, args.operator_role_arn,
                         args.preflight_sha256, args.approval.resolve())
        print(json.dumps({"approval_sha256": result, "deployment_authorized": False}))
    else:
        result = execute(args.work.resolve(), args.profile, args.operator_role_arn,
                         args.approval.resolve(), args.approval_sha256)
        print(json.dumps({"receipt_directory": str(result), "deployment_authorized": False}))


if __name__ == "__main__":
    main()
