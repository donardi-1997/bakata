#!/usr/bin/env python3
"""Validate the three isolated FPM/Nginx Compose overlays without starting services."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
OVERLAYS = {
    "root": ("compose.yaml", "infra/security-candidates/compose-root-fpm.override.yaml"),
    "bqi": ("infra/bqi/compose.yaml", "infra/security-candidates/compose-bqi-fpm.override.yaml"),
    "lightsail": (
        "infra/bqi-lightsail/compose.yaml",
        "infra/security-candidates/compose-bqi-lightsail-fpm.override.yaml",
    ),
}
PROFILES = {"root": "tools", "bqi": "bootstrap", "lightsail": "bootstrap"}


def compose_config(name):
    base, overlay = OVERLAYS[name]
    env = os.environ.copy()
    env.update({
        "BAKATA_CANDIDATE_MARIADB_IMAGE": "bakata-candidate-mariadb:local",
        "BAKATA_CANDIDATE_WP_FPM_IMAGE": "bakata-candidate-wordpress-fpm:local",
        "BAKATA_CANDIDATE_WP_CLI_IMAGE": "bakata-candidate-wordpress-cli:local",
        "BAKATA_CANDIDATE_BQI_WP_CLI_IMAGE": "bakata-derived-bqi-wp-cli:local",
        "BAKATA_CANDIDATE_NGINX_IMAGE": "bakata-candidate-nginx:local",
        "DB_NAME": "bakata_ci",
        "DB_USER": "bakata_ci",
        "DB_PASSWORD": "synthetic-db-password",
        "DB_ROOT_PASSWORD": "synthetic-root-password",
        "WP_URL": "http://127.0.0.1:8080",
        "WP_TITLE": "Bakata synthetic CI",
        "WP_ADMIN_USER": "synthetic-admin",
        "WP_ADMIN_EMAIL": "ci@example.invalid",
        "WP_ADMIN_PASSWORD": "synthetic-admin-password",
        "QA_FIXTURES_DIR": str(ROOT / "qa"),
    })
    output = subprocess.check_output(
        [
            "docker", "compose", "--profile", PROFILES[name],
            "-f", base, "-f", overlay, "config", "--format", "json",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        stderr=subprocess.PIPE,
    )
    return json.loads(output)


def check():
    root = compose_config("root")
    services = root["services"]
    assert set(services) == {"db", "wordpress", "cli", "http"}
    assert services["wordpress"]["image"] == "bakata-candidate-wordpress-fpm:local"
    assert services["wordpress"].get("ports") in (None, [])
    assert services["cli"]["user"] == "82:82"
    assert services["db"].get("ports") is None
    assert services["http"]["ports"][0]["host_ip"] == "127.0.0.1"
    assert services["http"]["ports"][0]["published"] == "8080"
    assert any(
        mount["type"] == "volume" and mount["source"] == "wp_data" and mount["read_only"]
        for mount in services["http"]["volumes"]
    )

    bqi = compose_config("bqi")
    services = bqi["services"]
    assert set(services) == {"db", "wordpress", "cli", "http"}
    assert services["wordpress"]["networks"] == {"qa_private": None}
    assert set(services["cli"]["networks"]) == {
        "qa_private",
        "qa_bootstrap_egress",
    }
    assert services["http"]["networks"] == {"qa_private": None}
    assert services["db"].get("ports") is None
    assert services["wordpress"]["mem_limit"] == str(768 * 1024 * 1024)
    assert services["db"]["mem_limit"] == str(768 * 1024 * 1024)
    assert services["cli"].get("mem_limit") is None

    lightsail = compose_config("lightsail")
    services = lightsail["services"]
    assert set(services) == {"db", "wordpress", "cli", "http"}
    assert services["wordpress"]["networks"] == {"qa_private": None}
    assert services["cli"]["networks"] == {"qa_private": None}
    http_networks = services["http"]["networks"]
    assert set(http_networks) == {
        "qa_private",
        "qa_egress",
    }
    assert http_networks["qa_private"]["ipv4_address"] == "172.29.240.10"
    assert http_networks["qa_egress"]["gw_priority"] == 1
    assert services["db"]["mem_limit"] == str(768 * 1024 * 1024)
    assert services["wordpress"]["mem_limit"] == str(768 * 1024 * 1024)
    assert services["cli"]["mem_limit"] == str(512 * 1024 * 1024)
    assert services["http"]["mem_limit"] == str(128 * 1024 * 1024)
    assert services["db"].get("ports") is None
    assert services["wordpress"].get("ports") is None
    print("Three candidate Compose overlays resolve with synthetic inputs; network, storage, UID/GID, ports and resource contracts passed.")


if __name__ == "__main__":
    check()
