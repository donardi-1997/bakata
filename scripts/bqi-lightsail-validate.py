#!/usr/bin/env python3
"""Validate resolved Compose topology; no AWS calls, no runtime activation."""
import argparse
import json
from pathlib import Path
import sys

EXPECTED = {
    "db": "ghcr.io/dgcosenza/mariadb@sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7",
    "wordpress": "wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5",
    "cli": "bakata-lightsail-qa-wp-cli:7.1.5",
}

def require(condition, message):
    if not condition:
        raise ValueError(message)

def validate(cfg, root, fixture):
    require(cfg["name"] == "bakata-lightsail-qa", "wrong Compose project")
    require(set(cfg["services"]) == set(EXPECTED), "unexpected services")
    wp_environment = cfg["services"]["wordpress"].get("environment", {})
    require(
        wp_environment.get("BQI_QA_MP_SANDBOX_APPROVED") == "0",
        "first-install sandbox approval must default to disabled",
    )
    require(
        wp_environment.get("BQI_QA_MP_SANDBOX_POLICY_ID") == "bqi-mp-sandbox-v1",
        "WordPress must use the versioned sandbox policy identifier",
    )
    require(
        wp_environment.get("BQI_QA_MP_REFUND_APPROVED") == "0"
        and wp_environment.get("BQI_QA_MP_REFUND_POLICY_ID") == "bqi-mp-refund-v1"
        and wp_environment.get("BQI_QA_MP_REFUND_PAYMENT_IDS") == ""
        and wp_environment.get("BQI_QA_MP_REFUND_MAX_AMOUNT") == "0"
        and wp_environment.get("BQI_QA_MP_REFUND_EXPIRES_AT") == "0",
        "refund policy must be versioned, unapproved, and have no IDs/amount/window by default",
    )
    require(
        "BQI_QA_MP_SANDBOX_APPROVED" not in cfg["services"]["cli"].get("environment", {}),
        "bootstrap CLI must not inherit sandbox approval",
    )
    require(
        "BQI_QA_MP_SANDBOX_POLICY_ID" not in cfg["services"]["cli"].get("environment", {}),
        "bootstrap CLI must not inherit the sandbox policy identifier",
    )
    require(
        not {
            "BQI_QA_MP_REFUND_APPROVED",
            "BQI_QA_MP_REFUND_POLICY_ID",
            "BQI_QA_MP_REFUND_PAYMENT_IDS",
            "BQI_QA_MP_REFUND_MAX_AMOUNT",
            "BQI_QA_MP_REFUND_EXPIRES_AT",
        }.intersection(cfg["services"]["cli"].get("environment", {})),
        "bootstrap CLI must not inherit refund policy configuration",
    )
    wp_config = wp_environment.get("WORDPRESS_CONFIG_EXTRA", "")
    require(
        "define('WP_ENVIRONMENT_TYPE', 'staging');" in wp_config
        and "define('WP_HOME', 'https://qa.bakata.store');" in wp_config
        and "define('WP_SITEURL', 'https://qa.bakata.store');" in wp_config,
        "sandbox approval must be bound to the QA site and staging environment",
    )
    net = cfg["networks"]
    require(set(net) == {"qa_private", "qa_egress"}, "unexpected networks")
    n = net["qa_private"]
    require(n.get("internal") is True and n.get("driver") == "bridge" and not n.get("external"), "network is not internal")
    require(n["ipam"]["config"] == [{"subnet":"172.29.240.0/24"}], "wrong QA subnet")
    egress = net["qa_egress"]
    require(
        egress.get("external") is True
        and egress.get("name") == "bakata-qa-egress"
        and not egress.get("internal")
        and not egress.get("driver"),
        "sandbox egress must use the pre-existing external QA bridge",
    )
    require(set(cfg["volumes"]) == {"db_data","wp_data"}, "unexpected volume")
    for k,v in cfg["volumes"].items():
        require(v["name"] == "bakata-lightsail-qa_"+k and not v.get("external"), "volume scope")
    shared = {
        str(root/"infra/bqi-lightsail/mu-plugins"): "/var/www/html/wp-content/mu-plugins",
        str(root/"wp-content/themes/bakata"): "/var/www/html/wp-content/themes/bakata",
        str(root/"wp-content/plugins/bakata-core"): "/var/www/html/wp-content/plugins/bakata-core",
    }
    for name,s in cfg["services"].items():
        require(s["image"] == EXPECTED[name], "unexpected image "+name)
        require(s.get("platform") == "linux/amd64", "platform")
        expected_networks = {"qa_private", "qa_egress"} if name == "wordpress" else {"qa_private"}
        require(set(s["networks"]) == expected_networks, "extra network")
        if name == "wordpress":
            require(s["networks"]["qa_egress"].get("gw_priority") == 1, "sandbox egress is not the default route")
        require(not s.get("ports"), "published ports forbidden")
        require(not any(s.get(k) for k in ("privileged","network_mode","pid","ipc","devices","cap_add","container_name","volumes_from")), "unsafe service")
        require("no-new-privileges:true" in s.get("security_opt", []), "security option")
        expected = {} if name == "db" else dict(shared)
        if name == "cli":
            expected[str(fixture)] = "/fixtures"
            require(s.get("profiles") == ["bootstrap"] and s.get("user") == "33:33", "CLI profile/user")
            build = s.get("build", {})
            require(build.get("context") == str(root) and build.get("dockerfile") == "infra/bqi/Dockerfile.wp-cli", "unexpected build")
        else:
            require(not s.get("build"), "unexpected build")
        observed = {}
        named = []
        for v in s.get("volumes", []):
            if v["type"] == "bind":
                require(v.get("read_only") is True, "writable bind")
                observed[v["source"]] = v["target"]
            elif v["type"] == "volume":
                named.append((v["source"], v["target"]))
            else:
                raise ValueError("unsupported mount")
        require(observed == expected, "unexpected bind mount")
        require(named == ([("db_data","/var/lib/mysql")] if name=="db" else [("wp_data","/var/www/html")]), "wrong named mount")
    require(cfg["services"]["wordpress"]["networks"]["qa_private"]["ipv4_address"] == "172.29.240.10", "wrong upstream address")
    return {"topology":"validated","runtime":"NO-GO","reason":"image approval and live isolated tests required"}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--fixtures",type=Path,required=True)
    a=p.parse_args()
    try:
        print(json.dumps(validate(json.load(sys.stdin),a.root.resolve(),a.fixtures.resolve())))
    except (ValueError,KeyError,TypeError) as exc:
        print("BQI Lightsail rejected: "+str(exc),file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    sys.exit(main())
