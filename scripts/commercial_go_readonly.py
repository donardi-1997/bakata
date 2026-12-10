#!/usr/bin/env python3
"""Fixed PROD read-only preflight; no WP bootstrap, secret values or order SQL.

Run only through an independently authorized read-only SSM operation.
It is NOT a deployment/recovery command or an approval.
"""
import ast
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys

HOST = "ip-172-26-0-229"
WP = "bakata-recovery-wp-v3-20261208"
DB = "bakata-recovery-db-v3-20261208"
SQL = """
SET SESSION TRANSACTION READ ONLY;
START TRANSACTION;
SELECT 'catalogue',post_type,
 CASE WHEN post_status IN ('publish','draft','pending','private','trash','auto-draft','inherit','future')
 THEN post_status ELSE 'other' END AS safe_status,COUNT(*) FROM wp_posts
 WHERE post_type IN ('product','product_variation') GROUP BY post_type,safe_status;
SELECT 'settings',option_name,
 CASE
 WHEN option_name='woocommerce_currency' AND option_value REGEXP '^[A-Z]{3}$' THEN option_value
 WHEN option_name='woocommerce_default_country' AND option_value REGEXP '^[A-Z]{2}(:[A-Z0-9-]{1,12})?$'
 THEN option_value
 WHEN option_name IN ('woocommerce_calc_taxes','woocommerce_prices_include_tax')
 AND option_value IN ('yes','no') THEN option_value
 WHEN option_name='woocommerce_ship_to_countries' AND option_value IN ('','all','specific','disabled')
 THEN option_value
 WHEN option_name IN ('woocommerce_cart_page_id','woocommerce_checkout_page_id',
 'woocommerce_terms_page_id','wp_page_for_privacy_policy')
 AND option_value REGEXP '^[0-9]{1,12}$' THEN option_value
 ELSE 'invalid-or-unverified' END FROM wp_options
 WHERE option_name IN ('woocommerce_currency','woocommerce_default_country',
 'woocommerce_calc_taxes','woocommerce_prices_include_tax','woocommerce_ship_to_countries',
 'woocommerce_cart_page_id','woocommerce_checkout_page_id',
 'woocommerce_terms_page_id','wp_page_for_privacy_policy') ORDER BY option_name;
SELECT 'shipping_zones',COUNT(*) FROM wp_woocommerce_shipping_zones;
SELECT 'shipping_methods',zone_id,
 CASE WHEN method_id IN ('flat_rate','free_shipping','local_pickup') THEN method_id ELSE 'other' END AS safe_method,
 CASE WHEN is_enabled=1 THEN 'enabled' ELSE 'disabled' END AS safe_enabled,COUNT(*)
 FROM wp_woocommerce_shipping_zone_methods GROUP BY zone_id,safe_method,safe_enabled;
SELECT 'legal_pages',o.option_name,
 CASE WHEN p.post_status='publish' THEN 'publish'
 WHEN p.ID IS NULL THEN 'missing' ELSE 'not-published' END
 FROM wp_options o LEFT JOIN wp_posts p ON p.ID=CAST(o.option_value AS UNSIGNED)
 WHERE o.option_name IN ('woocommerce_terms_page_id','wp_page_for_privacy_policy');
ROLLBACK;
"""
PATHS = (
    "/usr/local/sbin/bakata-prod-release", "/usr/local/lib/bakata/release_executor.py",
    "/usr/local/lib/bakata/scripts/bakata_prod_release_executor.py",
    "/usr/local/lib/bakata/services/intelligence/intelligence/composite_runtime.py",
    "/srv/bakata/current", "/etc/bakata/runtime-consumes-current",
    "/var/lib/bakata/production/installation-in-progress",
    "/var/lib/bakata/production/release-journal.json", "/run/lock/bakata-candidate-ops.lock",
)


def inspect_source(raw):
    tree = ast.parse(raw)
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    return {
        "features": {name: any(node.name == name for node in functions) for name in
                     ("journal_block", "_sync_directory", "assess_data_recovery")},
        "transaction_arguments": {
            node.name: [arg.arg for arg in node.args.kwonlyargs] for node in functions
            if node.name in ("install", "recover", "cli_install")},
    }


def require_host():
    if (os.name != "posix" or os.geteuid() != 0
            or Path("/proc/sys/kernel/hostname").read_text().strip() != HOST):
        raise ValueError("host-identity-mismatch")


def database_binding():
    # Recovery DB containers need not retain MARIADB_DATABASE after import.
    # Use the application's existing database binding, never enumerate tenants.
    raw = subprocess.check_output(
        ["docker", "exec", WP, "sh", "-c", 'printf "%s" "${WORDPRESS_DB_NAME:-}"'],
        timeout=10, stderr=subprocess.PIPE)
    name = raw.decode("ascii")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
        raise ValueError("application-database-binding-unavailable")
    return name


def collect():
    require_host()
    result = {"scope": "read-only-go-preflight", "go_authorized": False,
              "paths": {}, "runtime": []}
    for name in PATHS:
        path = Path(name)
        value = {"exists": path.exists(), "symlink": path.is_symlink()}
        if path.exists() or path.is_symlink():
            info = path.lstat()
            value.update(uid=info.st_uid, gid=info.st_gid, mode=oct(info.st_mode & 0o777))
        if path.is_symlink():
            value["target"] = os.readlink(path)
        if (path.is_file() and not path.is_symlink()
                and name.endswith(("release_executor.py", "bakata-prod-release"))):
            raw = path.read_bytes()
            if len(raw) > 256 * 1024:
                raise ValueError("executor-source-too-large")
            value["sha256"] = hashlib.sha256(raw).hexdigest()
            if name.endswith(".py"):
                value.update(inspect_source(raw))
        result["paths"][name] = value
    for name in (WP, DB):
        info = json.loads(subprocess.check_output(["docker", "inspect", name], timeout=20))[0]
        result["runtime"].append({
            "name": name, "id": info["Id"], "image": info["Image"], "state": info["State"]["Status"],
            "mounts": [{key: mount[key] for key in ("Type", "Source", "Destination", "RW")}
                       for mount in info["Mounts"]],
            "networks": sorted(info["NetworkSettings"]["Networks"]),
        })
    database = database_binding()
    command = ["docker", "exec", "-i", DB, "sh", "-c",
               'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" --batch --skip-column-names --database="$1"',
               "read-only-preflight", database]
    query = subprocess.run(command, input=SQL.encode(), capture_output=True, timeout=30)
    result["commercial"] = {
        "exit_code": query.returncode,
        "database_binding_source": "wordpress-container-env",
        "aggregates": query.stdout.decode() if query.returncode == 0 else None,
        "error": "aggregate-query-failed" if query.returncode else None,
    }
    return result


def main():
    try:
        result = collect()
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        # Never print raw command stderr, credentials, option dumps or stack data.
        print(json.dumps({"scope": "read-only-go-preflight", "status": "blocked",
                          "reason": "identity-or-read-failed"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["commercial"]["exit_code"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
