#!/usr/bin/env python3
"""Publish one production receipt from the 4GB host after the fixed wrapper.

The SSM document supplies the authenticated request context as SSM_* values.
Every host check must pass before a receipt is written; there are no retries.
Publishing and admission remain separate operations.
"""
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import release_receipt as builder  # noqa: E402
import release_receipt_transport as transport  # noqa: E402
import ssh_deploy_receipt  # noqa: E402

NODE = "mi-00a0a0f9c8820db5c"
DOCUMENT = "Bakata-Prod-Deploy"
CURRENT = Path("/srv/bakata/current")
LEDGER = Path("/var/lib/bakata/production/release-ledger.jsonl")
JOURNAL = Path("/var/lib/bakata/production/release-journal.json")
BACKUP_ROOT = Path("/var/backups/bakata-prod-candidate")
POLICY = Path("/etc/bakata/migration-policy.json")
ACTIVATION = Path("/etc/bakata/runtime-consumes-current")
RECEIPT_ROLE = "arn:aws:iam::765761474007:role/bakata-control-receipt-publisher"
DOCKER = "/usr/bin/docker"
WP = "bakata-cutover-wp"
DB = "bakata-cutover-db"
SHA = re.compile(r"[a-f0-9]{40}")
CID = re.compile(r"[a-f0-9]{64}")
COMMAND = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DIGITS = re.compile(r"[1-9][0-9]{0,15}")
GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
CONTEXT = {"SSM_Sha": SHA, "SSM_CorrelationId": CID, "SSM_CiRun": DIGITS,
           "SSM_CiAttempt": DIGITS, "SSM_ArtifactId": DIGITS,
           "SSM_GithubDigest": GITHUB_DIGEST, "SSM_RunId": DIGITS,
           "SSM_RunAttempt": DIGITS, "SSM_COMMAND_ID": COMMAND}


def context(environ):
    """Normalize the document-supplied context; any missing value blocks."""
    if environ.get("BAKATA_DEPLOY_TRANSPORT") == "ssh":
        # The receipt contract is bound to an SSM command (command_id, document,
        # managed node) and to the Control ledger. An SSH deploy has no command
        # to authenticate, so it must not mint one: admission for SSH provenance
        # is a Control-side contract change, not a host-side value.
        raise ValueError("ssh-transport-control-admission-pending")
    values = {}
    for key, pattern in CONTEXT.items():
        value = environ.get(key)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("missing-or-invalid-" + key)
    values.update(sha=environ["SSM_Sha"], correlation_id=environ["SSM_CorrelationId"],
                  ci_run=int(environ["SSM_CiRun"]), ci_attempt=int(environ["SSM_CiAttempt"]),
                  artifact_id=int(environ["SSM_ArtifactId"]),
                  github_digest=environ["SSM_GithubDigest"],
                  run_id=int(environ["SSM_RunId"]), run_attempt=int(environ["SSM_RunAttempt"]),
                  command_id=environ["SSM_COMMAND_ID"], managed_node=NODE,
                  document=DOCUMENT, document_version="2")
    return values


GITHUB_CONTEXT = (("repository", "GITHUB_REPOSITORY"), ("workflow_ref", "GITHUB_WORKFLOW_REF"),
                  ("run_id", "GITHUB_RUN_ID"), ("run_attempt", "GITHUB_RUN_ATTEMPT"),
                  ("artifact_id", "BAKATA_ARTIFACT_ID"),
                  ("github_digest", "BAKATA_GITHUB_DIGEST"))


def _hostname():
    try:
        return Path("/proc/sys/kernel/hostname").read_text().strip()
    except OSError:
        import socket
        return socket.gethostname()


def ssh_receipt(sha, correlation_id, environ, *, now=None, ledger=None):
    """The SSH-transport receipt: bound to the host ledger row, no SSM fields."""
    if not SHA.fullmatch(sha or "") or not CID.fullmatch(correlation_id or ""):
        raise ValueError("invalid-ssh-context")
    lines = [line for line in Path(ledger or LEDGER).read_text(encoding="utf-8").splitlines()
             if line.strip()]
    matching = [(line, row) for line in lines
                for row in [json.loads(line)]
                if row.get("sha") == sha and row.get("correlation_id") == correlation_id]
    if len(matching) != 1:
        raise ValueError("ssh-ledger-not-unique")
    line, row = matching[0]
    if row.get("state") not in ("succeeded", "blocked", "reconciliation-required"):
        raise ValueError("ssh-ledger-state-invalid")
    github = None
    values = {name: environ.get(env) for name, env in GITHUB_CONTEXT}
    if all(value is not None for value in values.values()):
        github = {name: (int(value) if name in ("run_id", "run_attempt", "artifact_id")
                         else value) for name, value in values.items()}
    now = now or dt.datetime.now(dt.timezone.utc)
    return ssh_deploy_receipt.build(
        sha=sha, correlation_id=correlation_id, release=Path(row["release"]).name,
        result={"state": row["state"],
                "verification_scope": row.get("verification_scope") or "unknown"},
        executor_receipt_sha256=hashlib.sha256(line.encode("utf-8")).hexdigest(),
        host={"hostname": _hostname(),
              "ssh_connection": environ.get("SSH_CONNECTION", "")},
        observed_at=now.isoformat(), github=github)


def evaluate(*, runtime_verified, wordpress_running, mariadb_ready, plugins,
             proxy_status, wordpress_status, security_verified):
    """Map observed facts to the seven contract checks; never optimistic."""
    names = set(plugins if isinstance(plugins, (set, list, tuple)) else ())
    return {
        "runtime_inventory": "pass" if runtime_verified is True else "blocked",
        # wp-login.php legitimately redirects (canonical/HTTPS) through the
        # pinned proxy; accept the same {200,301,302} subset the runtime
        # adapter accepts for its in-container GET / probe. The proxy check
        # below still requires an exact 200 on GET /.
        "wordpress": "pass" if wordpress_running is True and wordpress_status in (
            200, 301, 302) else "blocked",
        "woocommerce": "pass" if "woocommerce/woocommerce.php" in names else "blocked",
        "mariadb": "pass" if mariadb_ready is True else "blocked",
        "bakata_core": "pass" if "bakata-core/bakata-core.php" in names else "blocked",
        "proxy": "pass" if proxy_status == 200 else "blocked",
        "security": "pass" if security_verified is True else "blocked",
    }


def build(context, facts):
    """Assemble the closed receipt only from complete host facts."""
    checks = evaluate(**{key: facts[key] for key in (
        "runtime_verified", "wordpress_running", "mariadb_ready", "plugins",
        "proxy_status", "wordpress_status", "security_verified")})
    if any(value != "pass" for value in checks.values()):
        raise ValueError("receipt-checks-not-passed")
    return builder.build(
        sha=context["sha"], correlation_id=context["correlation_id"],
        ci_run=context["ci_run"], ci_attempt=context["ci_attempt"],
        artifact_id=context["artifact_id"], github_digest=context["github_digest"],
        runtime_digest=facts["runtime_digest"],
        previous_runtime_digest=facts["previous_runtime_digest"],
        run_id=context["run_id"], run_attempt=context["run_attempt"],
        command_id=context["command_id"], managed_node=context["managed_node"],
        document=context["document"], document_version=context["document_version"],
        observed_at=facts["observed_at"],
        observed_runtime_digest=facts["observed_runtime_digest"],
        backup_receipt_sha256=facts["backup_receipt_sha256"],
        restore_receipt_sha256=facts["restore_receipt_sha256"], checks=checks)


def _digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _run(*args, timeout=30):
    process = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return process.returncode, process.stdout.strip()


def _smoke(path="/"):
    class EndpointOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), EndpointOnly())
    url = "http://127.0.0.1:8080" + path
    try:
        with opener.open(urllib.request.Request(url, headers={"Host": "localhost"}), timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code
    except Exception:
        return None


def _plugins():
    code = ('$h=getenv("WORDPRESS_DB_HOST");$u=getenv("WORDPRESS_DB_USER");'
            '$p=getenv("WORDPRESS_DB_PASSWORD");$n=getenv("WORDPRESS_DB_NAME");'
            '$m=new mysqli(explode(":",$h)[0],$u,$p,$n);'
            '$r=$m->query("SELECT option_value FROM wp_options WHERE option_name=\\"active_plugins\\"");'
            'foreach(unserialize($r->fetch_row()[0],["allowed_classes"=>false]) as $v){echo $v,"\\n";}')
    status, output = _run(DOCKER, "exec", WP, "php", "-r", code)
    return set(output.splitlines()) if status == 0 else set()


def _runtime_verified(release):
    try:
        from bakata_candidate_runtime_layer import verify_runtime_release
        report = verify_runtime_release(release)
        return report["manifest_sha256"] == _digest(release / "runtime-manifest.json")
    except Exception:
        return False


def _security(target):
    try:
        info = Path(target).lstat()
        policy = POLICY.lstat()
        marker = ACTIVATION.lstat()
        if (not CURRENT.is_symlink() or info.st_uid != 0 or policy.st_uid != 0
                or policy.st_mode & 0o777 not in (0o400, 0o600)
                or marker.st_uid != 0 or marker.st_mode & 0o777 != 0o400):
            return False
        status, output = _run(DOCKER, "inspect", "--format",
                              "{{json .Mounts}}", WP)
        mounts = json.loads(output) if status == 0 else None
        if type(mounts) is not list or not mounts:
            return False
        for row in mounts:
            source, destination = str(row.get("Source", "")), row.get("Destination")
            if "docker.sock" in source or "docker.sock" in str(destination):
                return False
            if row.get("RW") is True and destination != "/var/www/html":
                return False
            if (destination or "").startswith("/var/www/html/wp-content/") and not \
                    PurePosixPath(source).is_relative_to(PurePosixPath(str(target))):
                return False
        return True
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


MAX_READ = 16 * 1024 * 1024
LOCK = Path("/run/lock/bakata-candidate-ops.lock")


def _read_json(path):
    path = Path(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_READ
            or path.is_symlink()):
        raise ValueError("unsafe-evidence-file")
    return json.loads(path.read_text(encoding="utf-8"))


def _mounted_release(mounts):
    marker = PurePosixPath("wp-content/plugins/bakata-core")
    core = [row for row in mounts or []
            if row.get("Destination") == "/var/www/html/" + str(marker)]
    if len(core) != 1:
        raise ValueError("ambiguous-release-mount")
    source = PurePosixPath(str(core[0].get("Source", "")))
    if source.parts[-len(marker.parts):] != marker.parts:
        raise ValueError("invalid-release-mount")
    return Path(*source.parts[:-len(marker.parts)])


@contextlib.contextmanager
def _shared_lock():
    import fcntl
    fd = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe-operations-lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("operations-lock-busy") from None
        yield
    finally:
        os.close(fd)


def _observe(ctx):
    """One consistent read-only snapshot under the shared operations lock."""
    with _shared_lock():
        journal = _read_json(JOURNAL)
        target = CURRENT.resolve(strict=True)
        if (journal.get("state") != "succeeded"
                or Path(journal.get("target", "")).resolve(strict=True) != target):
            raise ValueError("journal-not-succeeded-for-target")
        previous = Path(journal["previous"]).resolve(strict=True)
        manifest = _read_json(target / "runtime-manifest.json")
        if manifest.get("source_commit") != ctx["sha"]:
            raise ValueError("release-sha-mismatch")
        status, raw = _run(DOCKER, "inspect", WP)
        info = json.loads(raw) if status == 0 else None
        if type(info) is not list or len(info) != 1:
            raise ValueError("container-inventory-unavailable")
        mounted = _mounted_release(info[0].get("Mounts"))
        if mounted != target:
            raise ValueError("mounted-release-mismatch")
        backups = sorted(path for path in BACKUP_ROOT.glob("backup-*")
                         if path.is_dir() and not path.is_symlink())
        if not backups:
            raise ValueError("no-backup")
        latest = backups[-1]
        from bakata_prod_release_executor import verify_backup
        verify_backup(latest)
        drill = _read_json(latest / "restore-drill.json")
        if (drill.get("schema") != "bakata-candidate-backup-restore-v1"
                or drill.get("backup") != latest.name
                or drill.get("status") != "verified-disposable-restore"
                or drill.get("network") != "none"
                or drill.get("production_activated") is not False
                or drill.get("deployment_authorized") is not False):
            raise ValueError("restore-drill-unverified")
        running = info[0].get("State", {}).get("Running") is True
        runtime_digest = _digest(target / "runtime-manifest.json")
        return {
            "runtime_verified": _runtime_verified(target),
            "wordpress_running": running,
            "mariadb_ready": _run(DOCKER, "exec", DB, "healthcheck.sh",
                                 "--connect", "--innodb_initialized", timeout=8)[0] == 0,
            "plugins": _plugins(),
            "proxy_status": _smoke("/"),
            "wordpress_status": _smoke("/wp-login.php"),
            "security_verified": _security(target),
            "runtime_digest": runtime_digest,
            "previous_runtime_digest": _digest(previous / "runtime-manifest.json"),
            "observed_runtime_digest": _digest(mounted / "runtime-manifest.json"),
            "observed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "backup_receipt_sha256": _digest(latest / "receipt.json"),
            "restore_receipt_sha256": _digest(latest / "restore-drill.json"),
            "started_at": journal.get("created"),
        }


def _publish_ssh(args):
    try:
        if args.ssh_sha is None or args.ssh_cid is None:
            raise ValueError("ssh-context-incomplete")
        receipt = ssh_receipt(args.ssh_sha, args.ssh_cid, os.environ)
        import boto3
        base = boto3.Session()
        credentials = base.client("sts").assume_role(
            RoleArn=RECEIPT_ROLE, RoleSessionName="bco-receipt",
            DurationSeconds=900)["Credentials"]
        client = boto3.Session(
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"]).client("s3")
        result = ssh_deploy_receipt.publish(client, receipt, bucket=transport.BUCKET,
                                            owner=transport.ACCOUNT)
    except (ValueError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]}, sort_keys=True))
        return 2
    summary = {"schema": "bakata-ssh-receipt-publication-v1", "state": result["state"],
               "version_id": result["version_id"],
               "receipt_sha256": result["receipt_sha256"],
               "correlation_id": result["correlation_id"]}
    if args.output:
        args.output.write_text(json.dumps(summary, sort_keys=True) + "\n")
    print(json.dumps(summary, sort_keys=True))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ssh-sha", help="SSH transport: the deployed commit")
    parser.add_argument("--ssh-cid", help="SSH transport: its correlation id")
    args = parser.parse_args(argv)
    if args.ssh_sha is not None or args.ssh_cid is not None:
        return _publish_ssh(args)
    try:
        ctx = context(os.environ)
        facts = _observe(ctx)
        started = facts.pop("started_at")
        receipt = build(ctx, facts)
        expected = {
            "sha": ctx["sha"], "correlation_id": ctx["correlation_id"],
            "target": "production", "ci_run": ctx["ci_run"],
            "ci_attempt": ctx["ci_attempt"], "artifact_id": ctx["artifact_id"],
            "github_digest": ctx["github_digest"], "runtime_digest": facts["runtime_digest"],
            "run_id": ctx["run_id"], "run_attempt": ctx["run_attempt"],
            "command_id": ctx["command_id"], "managed_node": ctx["managed_node"],
            "document": ctx["document"], "document_version": ctx["document_version"],
        }
        import boto3
        base = boto3.Session()
        credentials = base.client("sts").assume_role(
            RoleArn=RECEIPT_ROLE, RoleSessionName="bco-receipt", DurationSeconds=900)["Credentials"]
        client = boto3.Session(
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"]).client("s3")
        result = transport.publish(client, receipt, expected,
                                   started_at=started, now=facts["observed_at"])
        summary = {"schema": "bakata-control-receipt-publication-v1",
                   "state": result["state"], "deployment_verified": False,
                   "version_id": result["version_id"],
                   "receipt_sha256": result["receipt_sha256"],
                   "correlation_id": result["correlation_id"]}
        if args.output:
            args.output.write_text(json.dumps(summary, sort_keys=True) + "\n")
        print(json.dumps(summary, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
