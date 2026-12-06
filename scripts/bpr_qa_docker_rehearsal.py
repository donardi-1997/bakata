#!/usr/bin/env python3
"""Run a local, internal-network WordPress/MariaDB BPR disposable rehearsal.

This is an opt-in developer rehearsal, not a QA-host adapter or deployment
consumer. It requires already-cached, digest-pinned Docker images and a
WooCommerce archive matching the repository pin. All created resources are
uniquely scoped and labelled; it never connects to AWS or an active QA host.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
import zipfile

from bpr_qa_artifact import MAX_ARCHIVE, build, read_verified
from bpr_qa_docker_switch import (
    CONFIG,
    DB_IMAGE,
    IMAGE,
    LABEL,
    PATHS,
    DockerDisposableAdapter,
    SwitchError,
    tree_digest,
)
from bpr_qa_runtime_package import stage_verified_release_tree
from bpr_qa_rehearsal import COMMIT
from bpr_qa_switch import exercise

REPOSITORY_WC_SHA256 = (
    "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09"
)
# The local image is installed by the existing BQI runtime build. Verify the
# immutable image ID before using its local tag.
WP_CLI_IMAGE = (
    "wordpress@sha256:"
    "fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"
)
# BQI's Dockerfile selects an upstream WP-CLI image by this digest; the local
# runtime image is pinned separately by bpr_qa_docker_switch.IMAGE.
WP_CLI_IMAGE_ID = (
    "sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"
)
MU_PLUGIN_PATHS = (
    "infra/bqi-lightsail/mu-plugins/qa-guard.php",
    "infra/bqi-lightsail/mu-plugins/00-qa-cart-remove-batch.php",
    "infra/bqi-lightsail/mu-plugins/mp-preference-recovery.php",
)
MAX_WC_ENTRIES = 50_000
MAX_WC_MEMBER_BYTES = 32 * 1024 * 1024
MAX_WC_BYTES = 500 * 1024 * 1024
SAFE_WC_COMPONENT = re.compile(r"[A-Za-z0-9_.@,-]+\Z")
WINDOWS_DEVICE = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?\Z")
CURRENT_STAGE = "preflight"


class RehearsalError(RuntimeError):
    """Sanitized local disposable rehearsal failure."""


def _safe_archive_component(part: str) -> bool:
    return (
        bool(SAFE_WC_COMPONENT.fullmatch(part))
        and not part.startswith(".")
        and not part.endswith((".", " "))
        and not WINDOWS_DEVICE.fullmatch(part)
        and part.lower()
        not in {"secrets", "uploads", "backups", "node_modules", "wp-config.php"}
    )


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise RehearsalError(reason)


def _run(args, *, input_bytes=None, timeout=45, allow_failure=False) -> bytes:
    try:
        result = subprocess.run(
            [str(value) for value in args],
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RehearsalError(f"local-command-unavailable:{CURRENT_STAGE}") from None
    if result.returncode != 0 and not allow_failure:
        raise RehearsalError(f"local-command-failed:{CURRENT_STAGE}")
    return result.stdout


def _docker(*args, **kwargs) -> bytes:
    return _run(["docker", *args], **kwargs)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _stage_authenticated_candidate(
    destination: Path,
    artifact_bytes: bytes,
    expected_sha256: str,
    source_commit: str,
) -> tuple[dict, dict[str, bytes]]:
    """Persist and re-verify the exact authenticated ZIP without rebuilding it."""
    _require(
        isinstance(artifact_bytes, bytes)
        and 0 < len(artifact_bytes) <= MAX_ARCHIVE
        and isinstance(expected_sha256, str)
        and re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
        and hashlib.sha256(artifact_bytes).hexdigest() == expected_sha256,
        "candidate-artifact-digest-mismatch",
    )
    destination = Path(destination)
    _require(
        not destination.exists() and not destination.is_symlink(),
        "candidate-artifact-path-unsafe",
    )
    descriptor = os.open(
        destination,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(artifact_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        report, files = read_verified(destination, expected_sha256, source_commit)
        destination.chmod(0o400)
        return report, files
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        destination.unlink(missing_ok=True)
        raise


def _verify_local_docker() -> None:
    if any(
        os.environ.get(name)
        for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
    ):
        raise RehearsalError("docker-environment-override")
    endpoint = _docker(
        "context",
        "inspect",
        "--format",
        "{{.Endpoints.docker.Host}}",
    ).decode("utf-8", "strict").strip()
    if not (
        endpoint.startswith("unix://")
        or endpoint.startswith("npipe:////./pipe/")
    ):
        raise RehearsalError("docker-endpoint-not-local")
    info = _docker("info", "--format", "{{.OSType}}").decode().strip()
    if info != "linux":
        raise RehearsalError("docker-runtime-not-linux")


def _verify_images() -> dict[str, str]:
    images = {
        "wordpress": IMAGE,
        "mariadb": DB_IMAGE,
        "wp_cli": WP_CLI_IMAGE,
    }
    observed = {}
    for key, image in images.items():
        image_id = _docker(
            "image", "inspect", "--format", "{{.Id}}", image
        ).decode("ascii", "strict").strip()
        _require(
            bool(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)),
            "pinned-image-missing",
        )
        if key != "wp_cli":
            _require(image_id == image, "pinned-image-digest-mismatch")
        observed[key] = image_id
    _require(
        observed["wp_cli"] == WP_CLI_IMAGE_ID,
        "wp-cli-image-digest-mismatch",
    )
    return observed


def _extract_verified_woocommerce(archive_path: Path, base_root: Path) -> dict:
    _require(
        archive_path.is_file()
        and not archive_path.is_symlink()
        and _sha256_file(archive_path) == REPOSITORY_WC_SHA256,
        "woocommerce-archive-digest-mismatch",
    )
    destination = base_root / "plugins" / "woocommerce"
    destination.mkdir(mode=0o700, parents=True)
    seen = set()
    total = 0
    file_count = 0
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        _require(0 < len(infos) < MAX_WC_ENTRIES, "woocommerce-archive-size-limit")
        for info in infos:
            name = info.filename
            path = PurePosixPath(name)
            parts = path.parts
            mode = info.external_attr >> 16
            _require(
                info.orig_filename == name
                and name not in seen
                and not path.is_absolute()
                and "\\" not in name
                and len(parts) >= 1
                and parts[0] == "woocommerce"
                and all(part not in {"", ".", ".."} for part in parts)
                and all(_safe_archive_component(part) for part in parts)
                and not stat.S_ISLNK(mode)
                and (info.is_dir() or not mode or stat.S_ISREG(mode))
                and 0 <= info.file_size <= MAX_WC_MEMBER_BYTES,
                "woocommerce-archive-member-unsafe",
            )
            seen.add(name)
            if info.is_dir():
                continue
            total += info.file_size
            file_count += 1
            _require(total <= MAX_WC_BYTES, "woocommerce-archive-content-limit")
            relative = "/".join(parts[1:])
            _require(relative != "", "woocommerce-archive-member-invalid")
            target = destination.joinpath(*relative.split("/"))
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _require(not target.exists() and not target.is_symlink(),
                     "woocommerce-archive-duplicate-target")
            content = archive.read(info)
            _require(len(content) == info.file_size, "woocommerce-archive-member-invalid")
            target.write_bytes(content)
            target.chmod(0o444)
        main = destination / "woocommerce.php"
        header = main.read_bytes()[:8192].decode("utf-8", "replace")
        _require(
            re.search(r"^\s*\*?\s*Version:\s*11\.3\.1\s*$", header, re.M) is not None,
            "woocommerce-version-mismatch",
        )
    return {
        "sha256": REPOSITORY_WC_SHA256,
        "files": file_count,
        "content_bytes": total,
        "version": "11.3.1",
    }


def _create_base_runtime(repository: Path, candidate_commit: str, root: Path,
                         woocommerce_archive: Path) -> tuple[Path, str, dict]:
    from bpr_qa_rehearsal import _git_blob

    base = root / "base-runtime"
    base.mkdir(mode=0o700)
    wc_report = _extract_verified_woocommerce(woocommerce_archive, base)
    mu_root = base / "mu-plugins"
    mu_root.mkdir(mode=0o700)
    for relative in MU_PLUGIN_PATHS:
        data = _git_blob(repository, candidate_commit, relative)
        _require(0 < len(data) <= 2 * 1024 * 1024, "qa-mu-plugin-size-invalid")
        destination = mu_root / Path(relative).name
        destination.write_bytes(data)
        destination.chmod(0o444)
    return base, tree_digest(base), wc_report


def _check_ancestor(repository: Path, previous: str, candidate: str) -> None:
    if not COMMIT.fullmatch(previous) or not COMMIT.fullmatch(candidate):
        raise RehearsalError("release-commit-invalid")
    if previous == candidate:
        raise RehearsalError("release-commits-identical")
    _run(
        ["git", "-C", str(repository), "merge-base", "--is-ancestor", previous, candidate],
        timeout=15,
    )


def _scope_names(scope: str) -> dict[str, list[str]]:
    return {
        "containers": [
            scope + "-wp",
            scope + "-db",
            scope + "-restore-wp",
            scope + "-restore-db",
        ],
        "networks": [scope + "-net", scope + "-restore-net"],
        "volumes": [
            scope + "-wpdata",
            scope + "-dbdata",
            scope + "-restore-wpdata",
            scope + "-restore-dbdata",
        ],
    }


def _assert_names_free(names: dict[str, list[str]]) -> None:
    for kind, objects in (
        ("container", names["containers"]),
        ("network", names["networks"]),
        ("volume", names["volumes"]),
    ):
        for name in objects:
            command = (
                ["docker", "inspect", "--type", "container", name]
                if kind == "container"
                else ["docker", kind, "inspect", name]
            )
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise RehearsalError("fixture-resource-preflight-failed") from None
            if result.returncode == 0:
                raise RehearsalError("fixture-resource-name-collision")
            error = result.stderr.lower()
            if b"not found" not in error and b"no such" not in error:
                raise RehearsalError("fixture-resource-preflight-failed")


def _inspect_resource(kind: str, name: str) -> dict:
    rows = json.loads(_docker(kind, "inspect", name).decode("utf-8", "strict"))
    _require(isinstance(rows, list) and len(rows) == 1, "fixture-resource-inspect-invalid")
    return rows[0]


def _assert_label(kind: str, name: str, scope: str) -> dict:
    item = _inspect_resource(kind, name)
    labels = (
        item.get("Config", {}).get("Labels", {})
        if kind == "container"
        else item.get("Labels", {})
    )
    _require(
        isinstance(labels, dict) and labels.get(LABEL) == scope,
        "fixture-resource-ownership-invalid",
    )
    return item


def _inspect_owned_if_present(kind: str, name: str, scope: str) -> dict | None:
    command = (
        ["docker", "inspect", "--type", "container", name]
        if kind == "container"
        else ["docker", kind, "inspect", name]
    )
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RehearsalError("fixture-cleanup-inspection-failed") from None
    if result.returncode != 0:
        error = result.stderr.lower()
        if b"not found" in error or b"no such" in error:
            return None
        raise RehearsalError("fixture-cleanup-inspection-failed")
    try:
        rows = json.loads(result.stdout.decode("utf-8", "strict"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RehearsalError("fixture-cleanup-inspection-invalid") from None
    _require(
        isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
        "fixture-cleanup-inspection-invalid",
    )
    item = rows[0]
    labels = (
        item.get("Config", {}).get("Labels", {})
        if kind == "container"
        else item.get("Labels", {})
    )
    _require(
        isinstance(labels, dict) and labels.get(LABEL) == scope,
        "fixture-cleanup-ownership-invalid",
    )
    return item


def _create_network(name: str, scope: str) -> None:
    _docker(
        "network", "create", "--internal", "--driver", "bridge",
        "--label", f"{LABEL}={scope}", name,
    )


def _create_volume(name: str, scope: str) -> None:
    _docker("volume", "create", "--label", f"{LABEL}={scope}", name)


def _start_database(
    *,
    name: str,
    network: str,
    volume: str,
    scope: str,
    database: str,
    user: str,
    password: str,
    root_password: str,
) -> None:
    _docker(
        "run", "-d", "--pull", "never", "--name", name,
        "--network", network, "--network-alias", "db",
        "--label", f"{LABEL}={scope}",
        "--security-opt", "no-new-privileges:true",
        "--pids-limit", "128", "--cpus", ".5",
        "--memory", "512m", "--memory-swap", "512m",
        "--mount", f"type=volume,src={volume},dst=/var/lib/mysql",
        "-e", f"MARIADB_DATABASE={database}",
        "-e", f"MARIADB_USER={user}",
        "-e", f"MARIADB_PASSWORD={password}",
        "-e", f"MARIADB_ROOT_PASSWORD={root_password}",
        DB_IMAGE,
        timeout=60,
    )
    _wait_healthy(name)


def _wait_healthy(name: str) -> None:
    for _ in range(90):
        state = _docker(
            "inspect", "--type", "container", "--format",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}",
            name,
        ).decode().strip()
        if state == "healthy":
            return
        if state in {"unhealthy", "no-healthcheck"}:
            raise RehearsalError("fixture-service-unhealthy")
        time.sleep(1)
    raise RehearsalError("fixture-service-health-timeout")


def _wait_wordpress_files(name: str) -> None:
    for _ in range(120):
        try:
            result = subprocess.run(
                [
                    "docker", "exec", name, "sh", "-ec",
                    "test -s /var/www/html/wp-load.php "
                    "&& test -s /var/www/html/wp-config.php",
                ],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RehearsalError("wordpress-bootstrap-unavailable") from None
        if result.returncode == 0:
            return
        state = _docker(
            "inspect", "--type", "container", "--format", "{{.State.Status}}", name
        ).decode().strip()
        if state != "running":
            raise RehearsalError("wordpress-bootstrap-stopped")
        time.sleep(1)
    raise RehearsalError("wordpress-bootstrap-timeout")


def _wordpress_args(
    *,
    name: str,
    network: str,
    volume: str,
    scope: str,
    database: str,
    user: str,
    password: str,
    runtime: Path | None,
    detach: bool,
) -> list[str]:
    args = [
        "run",
        "-d" if detach else "--rm",
        "--pull", "never",
        "--name", name,
        "--network", network,
        "--network-alias", "wordpress",
        "--label", f"{LABEL}={scope}",
        "--security-opt", "no-new-privileges:true",
        "--pids-limit", "128", "--cpus", ".5",
        "--memory", "512m", "--memory-swap", "512m",
        "-e", "WORDPRESS_DB_HOST=db:3306",
        "-e", f"WORDPRESS_DB_NAME={database}",
        "-e", f"WORDPRESS_DB_USER={user}",
        "-e", f"WORDPRESS_DB_PASSWORD={password}",
        "-e", "BQI_QA_MP_SANDBOX_APPROVED=0",
        "-e", f"WORDPRESS_CONFIG_EXTRA={CONFIG}",
        "--mount", f"type=volume,src={volume},dst=/var/www/html",
    ]
    if runtime is not None:
        for relative in PATHS:
            source = runtime.joinpath(*relative.split("/"))
            args += [
                "--mount",
                f"type=bind,src={source.resolve(strict=True)},"
                f"dst=/var/www/html/wp-content/{relative},readonly",
            ]
    args.append(IMAGE)
    return args


def _wp_cli(
    *,
    scope: str,
    network: str,
    volume: str,
    database: str,
    user: str,
    password: str,
    runtime: Path | None,
    admin_password: str,
    commands: list[str],
) -> str:
    name = scope + "-cli-" + uuid.uuid4().hex[:8]
    args = [
        "docker", "run", "--rm", "--pull", "never",
        "--name", name,
        "--network", network,
        "--label", f"{LABEL}={scope}",
        "--user", "33:33",
        "--cpus", ".5", "--memory", "320m", "--memory-swap", "320m",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "-e", "HOME=/tmp",
        "-e", "WP_CLI_DISABLE_AUTO_CHECK_UPDATE=1",
        "-e", "WP_CLI_CACHE_DIR=/tmp/wp-cli/cache",
        "-e", "WORDPRESS_DB_HOST=db:3306",
        "-e", f"WORDPRESS_DB_NAME={database}",
        "-e", f"WORDPRESS_DB_USER={user}",
        "-e", f"WORDPRESS_DB_PASSWORD={password}",
        "-e", "BQI_QA_MP_SANDBOX_APPROVED=0",
        "-e", f"WORDPRESS_CONFIG_EXTRA={CONFIG}",
        "--mount", f"type=volume,src={volume},dst=/var/www/html",
    ]
    if runtime is not None:
        for relative in PATHS:
            source = runtime.joinpath(*relative.split("/"))
            args += [
                "--mount",
                f"type=bind,src={source.resolve(strict=True)},"
                f"dst=/var/www/html/wp-content/{relative},readonly",
            ]
    args += ["--entrypoint", "wp", WP_CLI_IMAGE, "--path=/var/www/html", *commands]
    return _run(args, timeout=90).decode("utf-8", "replace").strip()


def _wp_smoke(**kwargs) -> dict:
    for command in (
        ["core", "is-installed"],
        ["plugin", "is-active", "woocommerce"],
        ["plugin", "is-active", "bakata-core"],
        ["theme", "is-active", "bakata"],
    ):
        _wp_cli(commands=command, **kwargs)
    code = (
        r"if (wp_get_environment_type() !== 'staging' "
        r"|| (string) get_option('blog_public') !== '0' "
        r"|| !class_exists(\WooCommerce::class) "
        r"|| !class_exists(\Bakata\Core\Payments\PreferenceRecovery::class) "
        r"|| get_stylesheet() !== 'bakata' "
        r"|| !$GLOBALS['wpdb']->get_var('SELECT VERSION()') "
        r"|| !function_exists('bqi_qa_mp_sandbox_enabled') "
        r"|| bqi_qa_mp_sandbox_enabled() !== false) { "
        r"throw new RuntimeException('fixture-smoke-failed'); } "
        r"echo 'runtime-smoke-pass';"
    )
    output = _wp_cli(commands=["eval", code], **kwargs)
    _require(output.endswith("runtime-smoke-pass"), "wordpress-runtime-smoke-failed")
    return {
        "wordpress": "pass",
        "woocommerce": "pass",
        "mariadb": "pass",
        "bakata_core": "pass",
        "staging_and_payments_blocked": "pass",
    }


def _db_query(name: str, password: str, sql: str) -> str:
    return _docker(
        "exec", "-e", f"MYSQL_PWD={password}", name,
        "mariadb", "--user=root", "--batch", "--skip-column-names",
        "--execute", sql,
    ).decode("utf-8", "strict").strip()


def _backup_restore_check(
    *,
    root: Path,
    scope: str,
    names: dict[str, list[str]],
    source_wp: str,
    source_db: str,
    database: str,
    user: str,
    password: str,
    root_password: str,
    runtime: Path,
    admin_password: str,
) -> dict:
    db_archive = root / "synthetic-database.sql"
    wp_archive = root / "synthetic-wordpress-volume.tar"
    sql = _docker(
        "exec", "-e", f"MYSQL_PWD={root_password}",
        source_db, "mariadb-dump", "--user=root", "--single-transaction",
        "--routines", "--triggers", "--databases", database,
        timeout=120,
    )
    _require(bool(sql), "database-backup-empty")
    db_archive.write_bytes(sql)
    db_archive.chmod(0o600)
    tar_result = _docker(
        "exec", source_wp, "tar", "-C", "/var/www/html", "-cf",
        "/tmp/bpr-synthetic-wordpress.tar", ".",
        timeout=120,
    )
    del tar_result
    copied = _run(
        ["docker", "cp", f"{source_wp}:/tmp/bpr-synthetic-wordpress.tar", str(wp_archive)],
        timeout=120,
    )
    del copied
    _require(wp_archive.is_file() and wp_archive.stat().st_size > 0,
             "wordpress-volume-backup-empty")
    wp_archive.chmod(0o600)

    source_tables = int(_db_query(
        source_db,
        root_password,
        "SELECT COUNT(*) FROM information_schema.tables "
        f"WHERE table_schema='{database}' AND table_type='BASE TABLE';",
    ))
    source_option = _db_query(
        source_db,
        root_password,
        f"SELECT option_value FROM {database}.wp_options "
        "WHERE option_name='bakata_cd_switch_fixture';",
    )
    _require(source_tables > 0 and source_option == scope,
             "database-backup-source-state-invalid")

    _create_network(names["networks"][1], scope)
    _create_volume(names["volumes"][2], scope)
    _create_volume(names["volumes"][3], scope)
    restore_db = names["containers"][3]
    _start_database(
        name=restore_db,
        network=names["networks"][1],
        volume=names["volumes"][3],
        scope=scope,
        database=database,
        user=user,
        password=password,
        root_password=root_password,
    )
    _docker(
        "exec", "-i", "-e", f"MYSQL_PWD={root_password}",
        restore_db, "mariadb", "--user=root",
        input_bytes=sql,
        timeout=120,
    )
    restore_tables = int(_db_query(
        restore_db,
        root_password,
        "SELECT COUNT(*) FROM information_schema.tables "
        f"WHERE table_schema='{database}' AND table_type='BASE TABLE';",
    ))
    restore_option = _db_query(
        restore_db,
        root_password,
        f"SELECT option_value FROM {database}.wp_options "
        "WHERE option_name='bakata_cd_switch_fixture';",
    )
    _require(
        restore_tables == source_tables and restore_option == source_option,
        "database-isolated-restore-mismatch",
    )

    _docker(
        "run", "--rm", "--pull", "never", "--network", "none",
        "--label", f"{LABEL}={scope}", "--user", "0:0",
        "--mount", f"type=volume,src={names['volumes'][0]},dst=/source,readonly",
        "--mount", f"type=volume,src={names['volumes'][2]},dst=/target",
        "--entrypoint", "sh", IMAGE, "-ec",
        "tar -C /source -cf - . | tar -C /target -xf -; chown -R 33:33 /target",
        timeout=120,
    )
    restore_wp = names["containers"][2]
    _docker(
        *_wordpress_args(
            name=restore_wp,
            network=names["networks"][1],
            volume=names["volumes"][2],
            scope=scope,
            database=database,
            user=user,
            password=password,
            runtime=runtime,
            detach=True,
        ),
        timeout=60,
    )
    _assert_label("container", restore_wp, scope)
    restore_smoke = _wp_smoke(
        scope=scope,
        network=names["networks"][1],
        volume=names["volumes"][2],
        database=database,
        user=user,
        password=password,
        runtime=runtime,
        admin_password=admin_password,
    )
    return {
        "database_tables_before": source_tables,
        "database_tables_after_isolated_restore": restore_tables,
        "database_option_preserved": True,
        "database_restore_target": "separate-volume-and-internal-network",
        "wordpress_volume_restore": "pass",
        "restored_application_smoke": restore_smoke,
        "database_backup_sha256": _sha256_file(db_archive),
        "wordpress_volume_backup_sha256": _sha256_file(wp_archive),
        "database_backup_bytes": len(sql),
        "wordpress_volume_backup_bytes": wp_archive.stat().st_size,
    }


def _cleanup_owned(scope: str, names: dict[str, list[str]]) -> None:
    for name in names["containers"]:
        item = _inspect_owned_if_present("container", name, scope)
        if item is not None:
            _docker("rm", "-f", item["Id"], timeout=30)
    for name in names["networks"]:
        item = _inspect_owned_if_present("network", name, scope)
        if item is not None:
            _docker("network", "rm", item["Id"])
    for name in names["volumes"]:
        item = _inspect_owned_if_present("volume", name, scope)
        if item is not None:
            _docker("volume", "rm", item["Name"])


def _remove_worktree(root: Path) -> None:
    if not root.exists() or root.is_symlink():
        return
    for path in root.rglob("*"):
        if not path.is_symlink():
            try:
                path.chmod(0o700 if path.is_dir() else 0o600)
            except OSError:
                pass
    try:
        root.chmod(0o700)
    except OSError:
        pass
    shutil.rmtree(root, ignore_errors=True)


def rehearse(
    repository: Path,
    previous_commit: str,
    candidate_commit: str,
    woocommerce_archive: Path,
    *,
    candidate_artifact_bytes: bytes | None = None,
    candidate_artifact_sha256: str | None = None,
) -> dict:
    global CURRENT_STAGE
    CURRENT_STAGE = "preflight"
    repository = Path(repository).resolve(strict=True)
    _check_ancestor(repository, previous_commit, candidate_commit)
    _verify_local_docker()
    image_ids = _verify_images()
    _require(
        Path(woocommerce_archive).is_file()
        and _sha256_file(Path(woocommerce_archive)) == REPOSITORY_WC_SHA256,
        "woocommerce-archive-digest-mismatch",
    )

    scope = "bakata-cd-" + uuid.uuid4().hex[:12]
    names = _scope_names(scope)
    _assert_names_free(names)
    work = Path(tempfile.mkdtemp(prefix=".cd-release-rehearsal-")).resolve()
    resources_may_exist = False
    try:
        CURRENT_STAGE = "package-verified-release"
        base_runtime, base_digest, wc_report = _create_base_runtime(
            repository,
            candidate_commit,
            work,
            Path(woocommerce_archive),
        )
        previous_archive = work / "previous.zip"
        candidate_archive = work / "candidate.zip"
        previous_report = build(repository, previous_archive, previous_commit)
        _, previous_files = read_verified(
            previous_archive, previous_report["artifact_sha256"], previous_commit
        )
        if candidate_artifact_bytes is None:
            _require(
                candidate_artifact_sha256 is None,
                "candidate-artifact-identity-incomplete",
            )
            candidate_report = build(repository, candidate_archive, candidate_commit)
            _, candidate_files = read_verified(
                candidate_archive,
                candidate_report["artifact_sha256"],
                candidate_commit,
            )
        else:
            _require(
                candidate_artifact_sha256 is not None,
                "candidate-artifact-identity-incomplete",
            )
            candidate_report, candidate_files = _stage_authenticated_candidate(
                candidate_archive,
                candidate_artifact_bytes,
                candidate_artifact_sha256,
                candidate_commit,
            )
        previous_runtime = work / "runtime"
        candidate_runtime = work / "runtime-next"
        previous_tree = stage_verified_release_tree(
            base_runtime,
            previous_runtime,
            previous_archive,
            previous_report["artifact_sha256"],
            previous_commit,
            expected_base_tree_sha256=base_digest,
            fixture_marker="previous",
        )
        candidate_tree = stage_verified_release_tree(
            base_runtime,
            candidate_runtime,
            candidate_archive,
            candidate_report["artifact_sha256"],
            candidate_commit,
            expected_base_tree_sha256=base_digest,
            fixture_marker="candidate",
        )
        previous_digest = previous_tree["runtime_tree_sha256"]
        candidate_digest = candidate_tree["runtime_tree_sha256"]
        _require(previous_digest != candidate_digest, "release-runtime-identities-identical")

        resources_may_exist = True
        CURRENT_STAGE = "database-start"
        _create_network(names["networks"][0], scope)
        _create_volume(names["volumes"][0], scope)
        _create_volume(names["volumes"][1], scope)
        password = uuid.uuid4().hex + uuid.uuid4().hex[:16]
        root_password = uuid.uuid4().hex + uuid.uuid4().hex[:16]
        admin_password = uuid.uuid4().hex + uuid.uuid4().hex[:16]
        database, user = "drill", "drill"
        source_db, source_wp = names["containers"][1], names["containers"][0]
        _start_database(
            name=source_db,
            network=names["networks"][0],
            volume=names["volumes"][1],
            scope=scope,
            database=database,
            user=user,
            password=password,
            root_password=root_password,
        )
        CURRENT_STAGE = "wordpress-start"
        _docker(
            *_wordpress_args(
                name=source_wp,
                network=names["networks"][0],
                volume=names["volumes"][0],
                scope=scope,
                database=database,
                user=user,
                password=password,
                runtime=previous_runtime,
                detach=True,
            ),
            timeout=60,
        )
        _assert_label("container", source_wp, scope)
        CURRENT_STAGE = "wordpress-bootstrap"
        _wait_wordpress_files(source_wp)
        CURRENT_STAGE = "wordpress-install"
        _wp_cli(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
            commands=[
                "core", "install",
                # The isolated `mp-preference-recovery.php` fixture loads the
                # Bakatá class only for the canonical QA URL. The network is
                # Docker-internal, no ports are published, and payments remain
                # unapproved, so no DNS/provider connection is possible.
                "--url=https://qa.bakata.store",
                "--title=BPR Disposable Fixture",
                "--admin_user=bpr-fixture",
                f"--admin_password={admin_password}",
                "--admin_email=bpr-fixture@example.invalid",
                "--skip-email",
            ],
        )
        CURRENT_STAGE = "wordpress-plugin-activation"
        _wp_cli(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
            commands=["plugin", "activate", "woocommerce", "bakata-core"],
        )
        _wp_cli(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
            commands=["theme", "activate", "bakata"],
        )
        _wp_cli(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
            commands=["option", "update", "blog_public", "0"],
        )
        _wp_cli(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
            commands=["option", "update", "bakata_cd_switch_fixture", scope],
        )
        marker_code = (
            f"wp_mkdir_p(WP_CONTENT_DIR . '/uploads'); "
            f"file_put_contents(WP_CONTENT_DIR . '/uploads/"
            f"bakata-cd-switch-fixture.txt', '{scope}');"
        )
        CURRENT_STAGE = "wordpress-fixture-state"
        _wp_cli(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
            commands=["eval", marker_code],
        )
        CURRENT_STAGE = "wordpress-smoke"
        initial_smoke = _wp_smoke(
            scope=scope,
            network=names["networks"][0],
            volume=names["volumes"][0],
            database=database,
            user=user,
            password=password,
            runtime=previous_runtime,
            admin_password=admin_password,
        )

        CURRENT_STAGE = "backup-isolated-restore"
        backup_restore = _backup_restore_check(
            root=work,
            scope=scope,
            names=names,
            source_wp=source_wp,
            source_db=source_db,
            database=database,
            user=user,
            password=password,
            root_password=root_password,
            runtime=previous_runtime,
            admin_password=admin_password,
        )

        # Use the production disposable adapter's inspect, identity and
        # recreation methods, but deliberately bypass only its Linux QA-host
        # workspace constructor guard for this Windows Docker Desktop fixture.
        adapter = object.__new__(DockerDisposableAdapter)
        adapter.scope = scope
        adapter.wp, adapter.db = source_wp, source_db
        adapter.net = names["networks"][0]
        adapter.wv, adapter.dv = names["volumes"][0], names["volumes"][1]
        adapter.work = work
        adapter.roots = {
            previous_digest: previous_runtime,
            candidate_digest: candidate_runtime,
        }
        adapter.markers = {previous_digest: "previous", candidate_digest: "candidate"}
        adapter.runner = DockerDisposableAdapter._run
        adapter.env = None
        adapter.anchor = None
        CURRENT_STAGE = "switch-rollback"
        switch = exercise(
            adapter,
            scope=scope,
            previous=previous_digest,
            candidate=candidate_digest,
        )
        final_runtime = adapter.observe()
        final_runtime.validate(scope, candidate_digest)
        _require(
            final_runtime.database_id == adapter.anchor[0]
            and final_runtime.wordpress_volume == names["volumes"][0]
            and final_runtime.database_volume == names["volumes"][1]
            and not final_runtime.published_ports,
            "persistent-state-or-network-postcheck-failed",
        )

        result = {
            "schema": "bakata-bpr-local-docker-rehearsal-v1",
            "status": "pass",
            "scope": scope,
            "docker_endpoint": "local",
            "images": image_ids,
            "woocommerce": wc_report,
            "previous_commit": previous_commit,
            "candidate_commit": candidate_commit,
            "previous_artifact_sha256": previous_report["artifact_sha256"],
            "candidate_artifact_sha256": candidate_report["artifact_sha256"],
            "first_party_code_changed": previous_files != candidate_files,
            "base_components_tree_sha256": base_digest,
            "previous_runtime_tree_sha256": previous_digest,
            "candidate_runtime_tree_sha256": candidate_digest,
            "initial_application_smoke": initial_smoke,
            "isolated_backup_restore": backup_restore,
            "switch_and_application_rollback": switch,
            "database_volume_preserved": True,
            "ports_published": False,
            "network_egress": "blocked-by-internal-docker-networks",
            "deployment_authorized": False,
            "deployment_performed": False,
            "active_qa_accessed": False,
            "production_accessed": False,
        }
        CURRENT_STAGE = "cleanup"
        _cleanup_owned(scope, names)
        resources_may_exist = False
        _remove_worktree(work)
        return result
    except Exception as failure:
        reason = (
            failure.args[0]
            if isinstance(failure, (RehearsalError, SwitchError, ValueError))
            and failure.args
            and isinstance(failure.args[0], str)
            else "unexpected-local-fixture-error"
        )
        if resources_may_exist:
            # Preserve only our own uniquely labelled disposable stack for
            # diagnosis; never issue wildcard cleanup after an ambiguity.
            reason = f"local-disposable-stack-preserved:{scope}:{work}:{reason}"
        else:
            _remove_worktree(work)
            reason = f"local-disposable-preflight-failed:{reason}"
        raise RehearsalError(
            reason
        ) from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--previous-commit", required=True)
    parser.add_argument("--candidate-commit", required=True)
    parser.add_argument("--woocommerce-archive", required=True, type=Path)
    parser.add_argument(
        "--confirm-local-disposable",
        action="store_true",
        help="acknowledge creation of uniquely labelled local Docker fixtures",
    )
    args = parser.parse_args(argv)
    if not args.confirm_local_disposable:
        print('{"status":"blocked","reason":"explicit-local-disposable-confirmation-required"}')
        return 2
    try:
        result = rehearse(
            args.repository_root,
            args.previous_commit,
            args.candidate_commit,
            args.woocommerce_archive,
        )
    except (OSError, RehearsalError, SwitchError, ValueError, zipfile.BadZipFile) as failure:
        reason = (
            failure.args[0]
            if failure.args and isinstance(failure.args[0], str)
            else "local-disposable-rehearsal-failed"
        )
        print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
