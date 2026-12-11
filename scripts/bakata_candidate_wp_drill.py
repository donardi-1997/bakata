#!/usr/bin/env python3
"""Restore an isolated WordPress candidate on a private Docker network.

DB permissions are bounded to the rehearsal schema: historical Bakatá Core
requires writes and DDL during bootstrap. No public ports, public egress,
cron, original production secrets or intentional commercial operations.
A successful drill leaves the isolated containers for functional checks;
it does not activate production.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import time

COMMIT = "ee6bccce3425ece18f3a9e4f3415e0e05377e47c"
ARTIFACT = "e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af"
AUX = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"
FONTS = {
    "inter-italic.woff2": "e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a",
    "inter.woff2": "693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3",
    "plus-jakarta-sans.woff2": "49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2",
}
RUNTIME = "80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc"
BASE_RELEASE = Path("/srv/bakata/releases") / (COMMIT + "-" + ARTIFACT)
RELEASE = Path("/srv/bakata/releases") / (COMMIT + "-" + RUNTIME)
ASSETS = Path("/srv/bakata/auxiliary") / (COMMIT + "-" + AUX)
BACKUP = Path("/var/lib/bakata/restore-staging/backup-20261208T080144Z")
SOURCE = Path("/var/lib/bakata/restore-staging/rehearsal-20261208/wordpress/wp-content")
STATE = Path("/var/lib/bakata/restore-staging/rehearsal-20261208")
NETWORK = "bakata-recovery-internal-v3-20261208"
DB = "bakata-recovery-db-v3-20261208"
WP = "bakata-recovery-wp-v3-20261208"
DB_VOLUME = "bakata-recovery-db-data-v3-20261208"
WP_VOLUME = "bakata-recovery-wp-data-v3-20261208"
MYSQL_IMAGE = "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
WP_IMAGE = "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
CLI_IMAGE = "wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"
LABEL = "bakata.purpose=isolated-wp-recovery"
CLONE_DB_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX"


def run(*cmd, timeout=120, input_stream=None):
    if input_stream is not None:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                for block in iter(lambda: input_stream.read(1024 * 1024), b""):
                    proc.stdin.write(block)
                proc.stdin.close()
                status = proc.wait(timeout=timeout)
            except BaseException:
                proc.kill()
                proc.wait()
                raise
        if status:
            raise RuntimeError("import-failed:" + str(status))
        return b""
    result = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("command-failed:" + cmd[0] + ":" + str(result.returncode))
    return result.stdout


def db_sql(query):
    return run("docker", "exec", DB, "sh", "-ec",
               'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --batch --skip-column-names '
               '--protocol=socket -uroot -e "$1"', "sh", query).decode().strip()


def db_input(raw):
    with subprocess.Popen(
            ["docker", "exec", "-i", DB, "sh", "-ec",
             'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot'],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL) as proc:
        proc.stdin.write(raw)
        proc.stdin.close()
        if proc.wait(timeout=30):
            raise RuntimeError("database-clone-grant-failed")


def verify_source():
    if os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229":
        raise ValueError("wrong-candidate")
    if any(p.is_symlink() for p in (BACKUP, SOURCE, STATE, BASE_RELEASE, RELEASE, ASSETS)):
        raise ValueError("unsafe-source-path")
    import sys as _sys
    _sys.path.insert(0, str(BACKUP.parent / "historical-tools-42716889"))
    from bpr_qa_artifact import canonical, read_verified
    from bakata_release_mounts import _verify_tree
    report, files = read_verified(BACKUP.parent / ("bpr-" + COMMIT + ".zip"), ARTIFACT, COMMIT)
    receipt = {"schema": "bakata-immutable-release-stage-v1",
               "release_id": COMMIT + "-" + ARTIFACT, "source_commit": COMMIT,
               "artifact_sha256": ARTIFACT, "manifest_sha256": report["manifest_sha256"],
               "file_count": report["files"], "scope": report["scope"],
               "deployment_authorized": False, "deployment_performed": False}
    _verify_tree(BASE_RELEASE, dict(files, **{"stage-receipt.json": canonical(receipt)}))
    manifest = ASSETS / "auxiliary-manifest.json"
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != AUX:
        raise ValueError("auxiliary-manifest-drift")
    expanded = dict(files)
    for name, digest in FONTS.items():
        path = ASSETS / name
        if path.is_symlink() or path.stat().st_uid or stat.S_IMODE(path.stat().st_mode) != 0o444:
            raise ValueError("auxiliary-file-mode-drift")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("auxiliary-file-byte-drift")
        relative = "wp-content/themes/bakata/assets/fonts/" + name
        if relative in expanded:
            raise ValueError("bpr-auxiliary-path-conflict")
        expanded[relative] = path.read_bytes()
    manifest = {"schema": "bakata-composite-runtime-v1", "source_commit": COMMIT,
                "bpr_artifact_sha256": ARTIFACT, "auxiliary_manifest_sha256": AUX,
                "files": [{"path": name, "sha256": hashlib.sha256(content).hexdigest(),
                           "bytes": len(content)} for name, content in sorted(expanded.items())]}
    raw = canonical(manifest)
    if hashlib.sha256(raw).hexdigest() != RUNTIME:
        raise ValueError("composite-runtime-digest-drift")
    _verify_tree(RELEASE, dict(expanded, **{"runtime-manifest.json": raw}))
    for name in ("woocommerce", "woocommerce-mercadopago", "wc-dropi-integration", "uploads"):
        root = SOURCE / ("plugins/" + name if name != "uploads" else name)
        if root.is_symlink() or not root.is_dir():
            raise ValueError("source-plugin-or-media-missing")
        for base, dirs, names in os.walk(root, followlinks=False):
            for entry in dirs + names:
                if not (stat.S_ISDIR((Path(base) / entry).lstat().st_mode)
                        or stat.S_ISREG((Path(base) / entry).lstat().st_mode)):
                    raise ValueError("unsafe-source-member")
    sums = (BACKUP / "SHA256SUMS").read_text("ascii")
    expected = next((line.split("  ", 1)[0] for line in sums.splitlines()
                     if line.endswith("  database.sql.gz")), None)
    sha = hashlib.sha256()
    with (BACKUP / "database.sql.gz").open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(chunk)
    if sha.hexdigest() != expected:
        raise ValueError("backup-checksum-drift")


def no_prior_resources():
    for name in (DB, WP):
        if subprocess.run(["docker", "inspect", name], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=15).returncode == 0:
            raise ValueError("recovery-container-exists")
    for name in (NETWORK,):
        if subprocess.run(["docker", "network", "inspect", name], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=15).returncode == 0:
            raise ValueError("recovery-network-exists")
    for name in (DB_VOLUME, WP_VOLUME):
        if subprocess.run(["docker", "volume", "inspect", name], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=15).returncode == 0:
            raise ValueError("recovery-volume-exists")
    for name in ("db-functional.env", "wp-functional.env", "wp-functional-receipt.json"):
        if (STATE / name).exists() or (STATE / name).is_symlink():
            raise ValueError("recovery-file-exists")


def mount_args():
    entries = [("wp-content/themes/bakata", RELEASE / "wp-content/themes/bakata"),
               ("wp-content/plugins/bakata-core", RELEASE / "wp-content/plugins/bakata-core")]
    return [item for relative, source in entries
            for item in ("--mount", "type=bind,src=" + str(source)
                         + ",dst=/var/www/html/" + relative + ",readonly")]


def check_mounts():
    info = json.loads(run("docker", "inspect", WP))[0]
    if (info["HostConfig"]["NetworkMode"] != NETWORK
            or info["HostConfig"]["PortBindings"] != {}
            or info["HostConfig"]["RestartPolicy"]["Name"] != "no"):
        raise ValueError("isolation-or-ports-drift")
    actual = {entry["Destination"]: entry for entry in info["Mounts"]}
    if actual["/var/www/html"]["Name"] != WP_VOLUME:
        raise ValueError("persistent-data-mount-drift")
    expected = {"/var/www/html/wp-content/themes/bakata": RELEASE / "wp-content/themes/bakata",
                "/var/www/html/wp-content/plugins/bakata-core": RELEASE / "wp-content/plugins/bakata-core"}
    for target, source in expected.items():
        mount = actual.get(target, {})
        if mount.get("Type") != "bind" or mount.get("Source") != str(source) or mount.get("RW") is not False:
            raise ValueError("immutable-bind-mount-drift")
    return len(expected)


def cli(envfile, *arguments, skip=True):
    argv = ["docker", "run", "--rm", "--network", NETWORK, "--no-healthcheck",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--env-file", str(envfile), "--volumes-from", WP, "--entrypoint", "wp",
            CLI_IMAGE, "--path=/var/www/html"]
    if skip:
        argv += ["--skip-plugins", "--skip-themes"]
    return run(*argv, *arguments, timeout=120).decode("utf-8", "replace").strip()


def main():
    result = {"schema": "bakata-candidate-wp-functional-v1", "candidate": "bakata-prod-2gb",
              "production_activated": False, "public_ports": False,
              "source_commit": COMMIT, "artifact_sha256": ARTIFACT, "auxiliary_sha256": AUX}
    try:
        verify_source()
        no_prior_resources()
        secret = secrets.token_hex(32)
        root_secret = secrets.token_hex(32)
        wp_keys = ["AUTH_KEY", "SECURE_AUTH_KEY", "LOGGED_IN_KEY", "NONCE_KEY",
                   "AUTH_SALT", "SECURE_AUTH_SALT", "LOGGED_IN_SALT", "NONCE_SALT"]
        db_env = STATE / "db-functional.env"
        wp_env = STATE / "wp-functional.env"
        for path, lines in (
                (db_env, ["MARIADB_ROOT_PASSWORD=" + root_secret]),
                (wp_env, ["WORDPRESS_DB_HOST=" + DB + ":3306",
                          "WORDPRESS_DB_USER=wpdrill", "WORDPRESS_DB_NAME=bakata",
                          "WORDPRESS_DB_PASSWORD=" + secret,
                          "WORDPRESS_CONFIG_EXTRA=define('DISABLE_WP_CRON', true); "
                          "define('WP_HTTP_BLOCK_EXTERNAL', true); "
                          "define('DISALLOW_FILE_MODS', true); "
                          "define('AUTOMATIC_UPDATER_DISABLED', true); "
                          "define('WP_ENVIRONMENT_TYPE', 'staging');"]
                         + ["WORDPRESS_" + key + "=" + secrets.token_hex(32)
                            for key in wp_keys])):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write("\n".join(lines) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        run("docker", "network", "create", "--internal", "--label", LABEL, NETWORK)
        if run("docker", "network", "inspect", NETWORK, "--format", "{{.Internal}}").strip() != b"true":
            raise ValueError("network-not-internal")
        for volume in (DB_VOLUME, WP_VOLUME):
            run("docker", "volume", "create", "--label", LABEL, volume)
        run("docker", "run", "-d", "--name", DB, "--network", NETWORK, "--restart", "no",
            "--memory", "640m", "--cpus", "1", "--no-healthcheck", "--label", LABEL,
            "--env-file", str(db_env), "-v", DB_VOLUME + ":/var/lib/mysql",
            MYSQL_IMAGE, "--event-scheduler=OFF")
        for _ in range(90):
            try:
                if db_sql("SELECT 1") == "1":
                    break
            except RuntimeError:
                pass
            time.sleep(2)
        else:
            raise RuntimeError("database-start-timeout")
        if db_sql("SELECT @@global.event_scheduler") != "OFF":
            raise ValueError("scheduler-enabled")
        with gzip.open(BACKUP / "database.sql.gz", "rb") as stream:
            run("docker", "exec", "-i", DB, "sh", "-ec",
                'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot',
                input_stream=stream, timeout=900)
        # Historical Core migrates BCC tables on plugins_loaded/REST; SELECT
        # alone produces HTTP 500. Limit writes and DDL to this isolated clone,
        # never grant DROP, GRANT OPTION, FILE, global or production privileges.
        db_input(("CREATE USER 'wpdrill'@'%' IDENTIFIED BY '" + secret
                  + "'; GRANT " + CLONE_DB_PRIVILEGES
                  + " ON bakata.* TO 'wpdrill'@'%';").encode())
        result["app_db_privilege_scope"] = "bakata schema in isolated clone only"
        result["db_table_count"] = int(db_sql(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='bakata'"))
        if result["db_table_count"] != 72:
            raise ValueError("restored-table-count-drift")
        run("docker", "run", "-d", "--name", WP, "--network", NETWORK, "--restart", "no",
            "--memory", "640m", "--cpus", "1", "--no-healthcheck", "--label", LABEL,
            "--env-file", str(wp_env), "-v", WP_VOLUME + ":/var/www/html",
            *mount_args(), WP_IMAGE)
        for _ in range(90):
            info = json.loads(run("docker", "inspect", WP))[0]
            if not info["State"]["Running"]:
                raise RuntimeError("wordpress-exited")
            if subprocess.run(["docker", "exec", WP, "test", "-f",
                               "/var/www/html/wp-config.php"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0:
                break
            time.sleep(2)
        else:
            raise RuntimeError("wordpress-start-timeout")
        result["immutable_mounts_verified"] = check_mounts()
        for name in ("woocommerce", "woocommerce-mercadopago", "wc-dropi-integration"):
            run("docker", "exec", WP, "mkdir", "-p",
                "/var/www/html/wp-content/plugins/" + name)
            run("docker", "cp", str(SOURCE / "plugins" / name) + "/.",
                WP + ":/var/www/html/wp-content/plugins/" + name + "/", timeout=300)
        run("docker", "exec", WP, "mkdir", "-p", "/var/www/html/wp-content/uploads")
        run("docker", "cp", str(SOURCE / "uploads") + "/.",
            WP + ":/var/www/html/wp-content/uploads/", timeout=120)
        # docker cp preserves the backup's root-only 0700 directory modes;
        # PHP runs as www-data. Repair traversal only inside the isolated
        # third-party plugin volume, never the root-owned release binds.
        run("docker", "exec", WP, "find",
            *["/var/www/html/wp-content/plugins/" + name
              for name in ("woocommerce", "woocommerce-mercadopago", "wc-dropi-integration")],
            "-type", "d", "-exec", "chmod", "0755", "{}", "+", timeout=120)
        result["third_party_directory_permissions_repaired"] = True
        result["wp_installed"] = cli(wp_env, "core", "is-installed") == ""
        if not result["wp_installed"]:
            raise RuntimeError("wordpress-not-installed")
        plugins = json.loads(cli(wp_env, "plugin", "list", "--format=json"))
        allowed = {"woocommerce", "bakata-core", "woocommerce-mercadopago",
                   "wc-dropi-integration"}
        result["plugin_status"] = {p["name"]: p["status"] for p in plugins if p.get("name") in allowed}
        if result["plugin_status"].get("woocommerce") != "active" or result["plugin_status"].get("bakata-core") != "active":
            raise ValueError("critical-plugin-inactive")
        result["theme_active"] = cli(wp_env, "theme", "list", "--status=active", "--field=name") == "bakata"
        if not result["theme_active"]:
            raise ValueError("theme-not-active")
        result["hpos_option"] = cli(wp_env, "option", "get", "woocommerce_custom_orders_table_enabled")
        run("docker", "restart", DB, timeout=180)
        result["database_restarted"] = True
        for _ in range(60):
            try:
                if db_sql("SELECT 1") == "1":
                    break
            except RuntimeError:
                pass
            time.sleep(2)
        else:
            raise RuntimeError("database-restart-readiness-timeout")
        run("docker", "restart", WP, timeout=180)
        result["wordpress_restarted"] = True
        for _ in range(30):
            try:
                if cli(wp_env, "core", "is-installed") == "":
                    break
            except RuntimeError:
                pass
            time.sleep(2)
        else:
            raise RuntimeError("wordpress-restart-readiness-timeout")
        if check_mounts() != 2:
            raise RuntimeError("restart-persistence-failed")
        result["restart_persistence"] = True
        result["status"] = "isolated-running"
        receipt = STATE / "wp-functional-receipt.json"
        fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return 0
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__,
                      reason=str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "drill-error")
        # Retain volumes for investigation, but remove ephemeral containers and
        # their password-bearing Docker configurations. Never touch unknown IDs.
        for name in (WP, DB):
            inspect = subprocess.run(["docker", "inspect", name], capture_output=True, timeout=15)
            if inspect.returncode == 0:
                info = json.loads(inspect.stdout)[0]
                if info["Config"]["Labels"].get("bakata.purpose") == "isolated-wp-recovery":
                    subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=45)
        for name in ("db-functional.env", "wp-functional.env"):
            (STATE / name).unlink(missing_ok=True)
        return 2
    finally:
        print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    sys.exit(main())
