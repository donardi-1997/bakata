#!/usr/bin/env python3
"""Offline BQI security/architecture contracts and negative mutation tests."""

from copy import deepcopy
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = json.loads((ROOT / "infra/bqi/qa-stack.json").read_text(encoding="utf-8"))
OIDC = json.loads((ROOT / "infra/bqi/github-oidc-trust.json").read_text(encoding="utf-8"))
COMPOSE = (ROOT / "infra/bqi/compose.yaml").read_text(encoding="utf-8")
HTTPS = (ROOT / "infra/bqi/nginx-qa-https.conf").read_text(encoding="utf-8")
HTTP = (ROOT / "infra/bqi/nginx-qa-http.conf").read_text(encoding="utf-8")
NGINX_LIMITS = (ROOT / "infra/bqi/nginx-qa-limits.conf").read_text(encoding="utf-8")
DNS_SCRIPT = ROOT / "scripts/bqi-check-dns.py"
OPS_LIB = (ROOT / "scripts/bqi-qa-ops-lib.sh").read_text(encoding="utf-8")
BACKUP_SCRIPT = (ROOT / "scripts/bqi-qa-backup.sh").read_text(encoding="utf-8")
STOP_SCRIPT = (ROOT / "scripts/bqi-qa-safe-stop.sh").read_text(encoding="utf-8")
DEPLOY_SCRIPT = (ROOT / "scripts/bqi-qa-deploy.sh").read_text(encoding="utf-8")
HOST_BOOTSTRAP = (ROOT / "scripts/bqi-bootstrap-host.sh").read_text(encoding="utf-8")
ALLOWED_PORTS = {80, 443}
FORBIDDEN_TYPES = {
    "AWS::EC2::NatGateway",
    "AWS::EC2::EIP",
    "AWS::RDS::DBInstance",
    "AWS::ECS::Cluster",
    "AWS::ElasticLoadBalancingV2::LoadBalancer",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def validate_template(template: dict) -> None:
    resources = template["Resources"]
    resource_types = {item["Type"] for item in resources.values()}
    require(not (resource_types & FORBIDDEN_TYPES), "forbidden billable/network architecture resource")
    require("AWS::EC2::Instance" in resource_types, "QA instance missing")
    require("AWS::EC2::InternetGateway" in resource_types, "public IPv4 route requires explicit IGW")
    require("AWS::Budgets::Budget" in resource_types, "budget alarm missing (not a hard cap)")
    approval = template["Rules"]["MariaDbSecurityReviewRequired"]["Assertions"][0]["Assert"]["Fn::Equals"]
    require(approval[0]["Ref"] == "ReviewedMariaDbDigest", "MariaDB Security review gate is required")
    require(approval[1] == "sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7",
            "Security review must cover the actual pinned MariaDB digest")

    instance = resources["QaInstance"]["Properties"]
    require(instance["InstanceType"]["Ref"] == "InstanceType", "instance type must be parameterized")
    require(template["Parameters"]["InstanceType"]["Default"] == "t3a.small", "instance class drift")
    require(instance["CreditSpecification"]["CPUCredits"] == "standard", "CPU credits must be Standard")
    require(instance["MetadataOptions"]["HttpTokens"] == "required", "IMDSv2 must be mandatory")
    require(instance["MetadataOptions"]["HttpEndpoint"] == "enabled", "SSM requires instance metadata")
    ebs = instance["BlockDeviceMappings"][0]["Ebs"]
    require(ebs["VolumeType"] == "gp3" and ebs["VolumeSize"] == 30, "root EBS must be 30 GiB gp3")
    require(ebs["Encrypted"] is True, "root EBS must be encrypted")

    ingress = resources["QaSecurityGroup"]["Properties"]["SecurityGroupIngress"]
    ports = {rule["FromPort"] for rule in ingress}
    require(ports == ALLOWED_PORTS, "public ingress may only be HTTP/HTTPS; no SSH or DB")
    require(all(rule["CidrIp"] == "0.0.0.0/0" for rule in ingress), "unexpected ingress source form")
    require(not any("Lightsail" in str(item.get("Type", "")) for item in resources.values()),
            "template must not create or bind Lightsail resources")
    require("lightsail:" not in json.dumps(template).lower(), "QA IAM may not grant Lightsail permissions")

    bucket = resources["QaBackupBucket"]
    require(bucket["DeletionPolicy"] == "Retain", "destroy must retain QA recovery points")
    require(bucket["Properties"]["VersioningConfiguration"]["Status"] == "Enabled", "QA backups need S3 versioning")
    require(bucket["Properties"]["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }, "QA backup bucket must block all public access")

    for key in ("QaBootstrapDocument", "QaBackupDocument", "QaStopDocument", "QaDeployDocument"):
        content = resources[key]["Properties"]["Content"]
        require(content["schemaVersion"] == "2.2", f"{key}: unsupported SSM document schema")
        commands = content["mainSteps"][0]["inputs"]["runCommand"]
        joined = "\n".join(commands)
        if key == "QaBootstrapDocument":
            require("https://github.com/donardi-1997/bakata.git" in joined
                    and "'{{ Sha }}'" in joined and "bqi-bootstrap-host.sh" in joined,
                    "bootstrap must checkout only the SHA-validated repository")
            require("^[0-9a-f]{40}$" == content["parameters"]["Sha"]["allowedPattern"],
                    "bootstrap SHA must be a full hash")
        else:
            require(commands[0].startswith("sudo /usr/local/sbin/bqi-qa-"),
                    f"{key}: must invoke a fixed QA wrapper")
        require("AWS-RunShellScript" not in joined, f"{key}: generic SSM document is prohibited")
    deploy_parameter = resources["QaDeployDocument"]["Properties"]["Content"]["parameters"]["Sha"]
    require(deploy_parameter["allowedPattern"] == "^[0-9a-f]{40}$", "deploy SHA must be a full hash")

    instance_role = resources["QaInstanceRole"]["Properties"]
    require(instance_role["RoleName"] == "bakata-bqi-qa-instance"
            and instance_role["Path"] == "/bqi/qa/",
            "CloudFormation execution role needs a stable path-scoped QA instance role")
    watchdog_role = resources["QaWatchdogRole"]["Properties"]
    require(watchdog_role["RoleName"] == "bakata-bqi-qa-watchdog"
            and watchdog_role["Path"] == "/bqi/qa/",
            "CloudFormation execution role needs a stable path-scoped QA watchdog role")
    profile = resources["QaInstanceProfile"]["Properties"]
    require(profile["InstanceProfileName"] == "bakata-bqi-qa-instance-profile"
            and profile["Path"] == "/bqi/qa/",
            "CloudFormation execution role needs a stable path-scoped QA instance profile")
    role_statements = [
        statement
        for policy in instance_role["Policies"]
        for statement in policy["PolicyDocument"]["Statement"]
    ]
    role_actions = [action for statement in role_statements for action in statement["Action"]]
    require("ssm:SendCommand" not in role_actions, "instance profile may not issue SSM commands")
    require(not any(action.endswith(":*") or action == "*" for action in role_actions),
            "instance role may not receive wildcard actions")
    require("s3:DeleteObject" not in role_actions and "s3:DeleteBucket" not in role_actions,
            "host role must not delete recovery points")
    require(any("parameter/bqi/qa/*" in json.dumps(statement["Resource"])
                for statement in role_statements if "ssm:PutParameter" in statement["Action"]),
            "synthetic QA secrets must be namespace restricted")

    watchdog = resources["QaWatchdogFunction"]["Properties"]["Code"]["ZipFile"]
    require("MAX_HOURS = 4" in watchdog, "external watchdog maximum TTL missing")
    require("expires > maximum" in watchdog and "expires = maximum" in watchdog,
            "watchdog must clamp a malformed/extended expiry to the four-hour maximum")
    require("ec2.stop_instances" not in watchdog, "watchdog must not bypass backup/SSM safe-stop")
    require("BQI-QA-SafeStop" in watchdog and "ssm.send_command" in watchdog,
            "watchdog must use only the custom safe-stop")
    require("recent_success" in watchdog and "reported success but the instance is still running" in watchdog,
            "watchdog must not repeat safe-stop backups after a recent successful command")
    require("'RequestedDateTime', now) >= started" in watchdog,
            "watchdog safe-stop reconciliation must be scoped to the current TTL session")
    log_group = resources["QaWatchdogLogGroup"]
    require(log_group["Properties"]["RetentionInDays"] == 14
            and log_group["DeletionPolicy"] == "Delete",
            "watchdog logs must have bounded retention and stack cleanup")
    require(resources["QaWatchdogSchedule"]["Properties"]["ScheduleExpression"] == "rate(5 minutes)",
            "watchdog must run outside the host every five minutes")
    thresholds = {
        item["Notification"]["Threshold"]
        for item in resources["QaBudget"]["Properties"]["NotificationsWithSubscribers"]
    }
    require(thresholds == {40, 50}, "USD 40 early warning and USD 50 monthly budget notice required")
    budget = resources["QaBudget"]["Properties"]["Budget"]
    require(budget["BudgetLimit"]["Amount"] == {"Ref": "MaxMonthlyBudgetUSD"},
            "monthly budget must remain fixed to the approved parameter")
    require(template["Parameters"]["MaxMonthlyBudgetUSD"]["Default"] == 50
            and template["Parameters"]["MaxMonthlyBudgetUSD"]["MinValue"] == 50
            and template["Parameters"]["MaxMonthlyBudgetUSD"]["MaxValue"] == 50,
            "BQI budget must be fixed at the approved USD 50/month")


def validate_oidc() -> None:
    roles = OIDC["Roles"]
    expected = {
        "bqi-qa-provision",
        "bqi-qa-start",
        "bqi-qa-deploy",
        "bqi-qa-backup",
        "bqi-qa-stop",
        "bqi-qa-destroy",
    }
    require({role["RoleName"] for role in roles} == expected, "workflow roles must be QA-operation exclusive")
    require(all(role["RoleName"] == role["Environment"] for role in roles),
            "each OIDC role trust must bind to its exact protected environment")
    require(OIDC["Audience"] == "sts.amazonaws.com", "OIDC audience mismatch")
    require("306037785/bakata@1472601840" in OIDC["RepositorySubjectPrefix"],
            "trust must use immutable repository identity")
    trust = json.dumps(OIDC["TrustPolicyTemplate"])
    require("refs/heads/*" not in trust and "repo:donardi-1997/bakata:*" not in trust,
            "OIDC trust must not use broad branch/repository subjects")
    require("AWS_ACCOUNT_ID" in trust and "REPLACE_WITH_EXACT_ENVIRONMENT" in trust,
            "trust example must remain unconfigured pending owner review")


def validate_compose(compose: str) -> None:
    require("internal: true" in compose, "runtime database/site network must be isolated from Internet egress")
    require("127.0.0.1:8080:80" in compose, "WordPress must bind only to loopback")
    require("wordpress@" in compose and "@sha256:" in compose, "WordPress runtime must be digest pinned")
    require("mariadb@" in compose and "@sha256:" in compose, "MariaDB must be digest pinned")
    require("WORDPRESS_CONFIG_EXTRA" in compose and "'staging'" in compose, "WP_ENVIRONMENT_TYPE=staging required")
    require("'DISALLOW_FILE_MODS', true" in compose, "runtime plugin/theme modifications must be disabled")
    require('profiles: ["bootstrap"]' in compose, "networked bootstrap CLI must be opt-in")
    require("qa_bootstrap_egress" in compose, "only one-shot CLI may have outbound bootstrap network")
    require("ports:" not in compose.split("  db:", 1)[1].split("  wordpress:", 1)[0], "MariaDB port must not be published")


def validate_nginx(config: str) -> None:
    route = re.search(
        r"location = /wp-json/bakata/v1/mercadopago/payment\s*\{(?P<body>.*?)\n\s*\}",
        config,
        re.S,
    )
    require(
        'auth_basic "Bakata QA (private)";' in config
        and "auth_basic_user_file" in config
        and route is not None
        and config.count("auth_basic off;") == 1
        and "auth_basic off;" in route.group("body"),
        "HTTPS requires global Basic Auth and only the exact signed-ingress exception",
    )
    route_body = route.group("body") if route is not None else ""
    require(
        "client_max_body_size 16k;" in route_body
        and "if ($request_method != POST) { return 405; }" in route_body
        and "limit_req zone=bqi_per_ip" in route_body
        and "limit_conn bqi_conn_per_ip" in route_body
        and 'proxy_set_header Authorization "";' in route_body
        and "Do not install this location" in config,
        "signed-ingress candidate must remain exact, bounded and uninstalled pending approval",
    )
    require("X-Robots-Tag" in config and "noindex" in config, "QA site must be noindex")
    require("proxy_set_header Authorization \"\"" in config, "Basic Auth credential must not reach WordPress")
    require("return 404" in config, "sandbox webhooks must remain disabled by default")
    require("webhooks?)(/|$)" in config, "webhook deny rule missing")
    require("dev.bakata.store" not in config and "www.bakata.store" not in config,
            "Nginx must not route to other environments")
    require("limit_req zone=bqi_per_ip" in config and "limit_conn bqi_conn_per_ip" in config,
            "HTTPS needs per-IP abuse limits")
    require("bqi_qa_min" in config, "access logs must omit query strings and user-agent")


def validate_http_nginx(config: str, limits: str) -> None:
    require("qa.bakata.store" in config and "return 301 https://qa.bakata.store" in config,
            "HTTP may only redirect the QA hostname")
    require("acme-challenge" in config and "try_files $uri =404" in config,
            "HTTP may serve only the ACME challenge exception")
    require("proxy_pass" not in config, "unencrypted HTTP must not expose WordPress")
    require("limit_req zone=bqi_per_ip" in config, "HTTP redirect must also have a rate limit")
    require("limit_req_zone" in limits and "limit_conn_zone" in limits and "bqi_qa_min" in limits,
            "Nginx shared zones/log format must be defined in http context")


def validate_workflows() -> None:
    names = [
        "qa-provision.yml",
        "qa-start.yml",
        "qa-deploy.yml",
        "qa-backup.yml",
        "qa-stop.yml",
        "qa-destroy.yml",
    ]
    for name in names:
        path = ROOT / ".github/workflows" / name
        text = path.read_text(encoding="utf-8")
        require("workflow_dispatch:" in text, f"{name}: only explicit manual dispatch is allowed")
        require("bqi-qa-lifecycle" in text and "cancel-in-progress: false" in text, f"{name}: lifecycle lock missing")
        require("github.ref == 'refs/heads/main'" in text, f"{name}: only main may mutate QA")
        require("environment: bqi-qa-" in text, f"{name}: protected environment gate missing")
        require("vars.BQI_AWS_ACCOUNT_ID" in text, f"{name}: configured account ID must be explicit")
        require("aws-actions/configure-aws-credentials@" in text, f"{name}: no GitHub OIDC AWS credentials action")
        require("00943011d9042930efac3dcd3a170e4273319bc8" in text, f"{name}: AWS action must be immutable-pinned")
    for path in (ROOT / ".github/workflows").glob("qa-*.yml"):
        text = path.read_text(encoding="utf-8")
        require(all(trigger not in text for trigger in (
                    "workflow_run:", "push:", "pull_request:", "pull_request_target:", "schedule:", "workflow_call:", "repository_dispatch:",
                )),
                f"{path.name}: QA mutations may not run automatically")
        require("aws-region: us-east-1" in text,
                f"{path.name}: AWS region must be explicit and BQI-scoped")

    provision = (ROOT / ".github/workflows/qa-provision.yml").read_text(encoding="utf-8")
    for input_name in ("ubuntu_ami_id", "budget_alert_email", "reviewed_mariadb_digest"):
        require(input_name in provision, f"provision: required approval input {input_name} missing")
    require("099720109477" in provision and '"x86_64"' in provision
            and "ubuntu-noble-24.04-amd64-server" in provision,
            "provision must verify the official Ubuntu owner, architecture, and release")
    reviewed_digest = (
        "sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7"
    )
    require(reviewed_digest in provision and '[[ "$MARIADB_DIGEST" ==' in provision,
            "provision must fail closed on the exact Security-reviewed MariaDB digest")

    for name in ("qa-start.yml", "qa-deploy.yml"):
        text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        require("^[0-9a-f]{40}$" in text, f"{name}: full immutable SHA must be required")
        require("git merge-base --is-ancestor" in text,
                f"{name}: requested SHA must be reachable from main")
        require("ci.yml" in text and "dropify-catalog-validation.yml" in text,
                f"{name}: both required CI workflows must pass for requested SHA")
    start = (ROOT / ".github/workflows/qa-start.yml").read_text(encoding="utf-8")
    require('[[ "$TTL_HOURS" =~ ^[1-4]$ ]]' in start,
            "start must enforce the 1-4 hour TTL range")

    stop = (ROOT / ".github/workflows/qa-stop.yml").read_text(encoding="utf-8")
    require("--document-name BQI-QA-SafeStop" in stop and "instance-stopped" in stop,
            "safe stop must invoke the custom backup-first document and wait for EC2 stop")
    destroy = (ROOT / ".github/workflows/qa-destroy.yml").read_text(encoding="utf-8")
    require('[[ "$state" == stopped ]]' in destroy,
            "destroy must fail closed unless the QA instance is stopped")
    require(destroy.index('[[ "$state" == stopped ]]') < destroy.index(
        "aws cloudformation delete-stack"
    ), "destroy must check stopped state before deleting the stack")
    require("qa-backup.yml" in (
        ROOT / "docs/bqi-qa-infrastructure.md"
    ).read_text(encoding="utf-8"), "approval runbook must retain the backup workflow")


def validate_host_operations() -> None:
    require("exec 9>" in OPS_LIB and 'flock -n 9' in OPS_LIB, "backup/deploy/stop need one nonblocking shared lock")
    require("sha256sum -c SHA256SUMS" in OPS_LIB, "restore must verify backup checksums before use")
    require("gzip -t database.sql.gz" in OPS_LIB and "tar -tzf wordpress.tar.gz" in OPS_LIB,
            "restore must validate both archive formats")
    require("bqi_backup_locked" in BACKUP_SCRIPT, "backup entry point missing")
    ready_path = STOP_SCRIPT.index("bqi_backup_locked")
    stop_path = STOP_SCRIPT.index("systemctl poweroff", ready_path)
    require("bqi_backup_locked" in STOP_SCRIPT and ready_path < stop_path,
            "ready QA site must complete backup before powering off")
    require("bqi_backup_locked" in DEPLOY_SCRIPT and "bqi_restore_locked \"$backup\"" in DEPLOY_SCRIPT,
            "deploy failure must restore the pre-deploy QA snapshot")
    require("BQI_LAST_BACKUP=" in OPS_LIB and "BQI_LAST_BACKUP_PREFIX=" in OPS_LIB,
            "deploy rollback must use the exact fresh snapshot")
    require("systemctl poweroff" not in DEPLOY_SCRIPT and "ec2 stop-instances" not in DEPLOY_SCRIPT,
            "deploy must not stop/terminate infrastructure")
    require("20261202T000000Z" in HOST_BOOTSTRAP and "snapshot.ubuntu.com" in (
        ROOT / "infra/bqi/ubuntu-snapshot.sources"
    ).read_text(encoding="utf-8"), "host packages must use a dated Ubuntu snapshot")
    require("fallocate -l 2G /swapfile" in HOST_BOOTSTRAP and "vm.swappiness=10" in HOST_BOOTSTRAP,
            "host bootstrap must provide persistent 2 GiB swap")
    require("ufw default deny incoming" in HOST_BOOTSTRAP and "ufw allow 80/tcp" in HOST_BOOTSTRAP
            and "ufw allow 443/tcp" in HOST_BOOTSTRAP and "disable --now ssh.service" in HOST_BOOTSTRAP,
            "host firewall/SSH hardening contract missing")
    require("/bqi/qa/" in HOST_BOOTSTRAP and "SecureString" in HOST_BOOTSTRAP,
            "generated synthetic secrets must be isolated in SSM SecureString")
    require("get-parameter" in HOST_BOOTSTRAP and "--overwrite" not in HOST_BOOTSTRAP,
            "bootstrap must be repeat-safe and not rotate/overwrite existing credentials")
    require("certbot renew --dry-run" in HOST_BOOTSTRAP, "certificate renewal must be rehearsed")
    require("bqi_compose stop --timeout 30 wordpress db" in STOP_SCRIPT,
            "safe-stop must gracefully stop only the QA app/database")


def test_dns_contract() -> None:
    spec = importlib.util.spec_from_file_location("bqi_check_dns", DNS_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    def call(lookup_result, arg="203.0.113.10", ipv6=()):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", [str(DNS_SCRIPT), arg]), \
             mock.patch.object(module.socket, "gethostbyname_ex", return_value=lookup_result), \
             mock.patch.object(module.socket, "getaddrinfo", return_value=list(ipv6)), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            return module.main(), output.getvalue()

    code, output = call(("qa.bakata.store", [], ["203.0.113.10"]))
    require(code == 0 and "No DNS was changed" in output, "correct DNS should pass read-only check")
    code, _ = call(("qa.bakata.store", [], ["203.0.113.11"]))
    require(code == 1, "wrong DNS address must fail closed")
    code, _ = call(("qa.bakata.store", [], ["203.0.113.10", "203.0.113.11"]))
    require(code == 1, "mixed old/new DNS addresses must fail closed")
    code, _ = call(("qa.bakata.store", ["old.example"], ["203.0.113.10"]))
    require(code == 1, "unexpected alias must fail closed")
    code, _ = call(("qa.bakata.store", [], ["203.0.113.10"]), ipv6=[("::1",)])
    require(code == 1, "unexpected AAAA record must fail closed")
    code, _ = call(("qa.bakata.store", [], ["203.0.113.10"]), "not-an-ip")
    require(code == 2, "invalid expected IPv4 must be rejected")


def test_negative_mutations() -> None:
    mutations = [
        ("SSH ingress", lambda t: t["Resources"]["QaSecurityGroup"]["Properties"]["SecurityGroupIngress"].append(
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "CidrIp": "0.0.0.0/0"})),
        ("IMDSv1", lambda t: t["Resources"]["QaInstance"]["Properties"]["MetadataOptions"].update(HttpTokens="optional")),
        ("unencrypted EBS", lambda t: t["Resources"]["QaInstance"]["Properties"]["BlockDeviceMappings"][0]["Ebs"].update(Encrypted=False)),
        ("NAT Gateway", lambda t: t["Resources"].update(BadNat={"Type": "AWS::EC2::NatGateway", "Properties": {}})),
        ("unbounded watchdog TTL", lambda t: t["Resources"]["QaWatchdogFunction"]["Properties"]["Code"].update(
            ZipFile=t["Resources"]["QaWatchdogFunction"]["Properties"]["Code"]["ZipFile"].replace(
                "expires > maximum", "expires > started"
            ))),
    ]
    for label, mutate in mutations:
        mutant = deepcopy(TEMPLATE)
        mutate(mutant)
        try:
            validate_template(mutant)
        except (AssertionError, KeyError, TypeError):
            continue
        raise AssertionError(f"negative mutation was not rejected: {label}")

    for label, mutation in (
        ("public WordPress binding", lambda s: s.replace("127.0.0.1:8080:80", "8080:80")),
        ("runtime egress", lambda s: s.replace("internal: true", "internal: false")),
    ):
        try:
            validate_compose(mutation(COMPOSE))
        except (AssertionError, ValueError):
            continue
        raise AssertionError(f"negative mutation was not rejected: {label}")

    for label, mutation in (
        ("stop before backup", lambda s: s.replace("bqi_backup_locked\n", "systemctl poweroff\n", 1)),
        ("deploy without rollback", lambda s: s.replace('bqi_restore_locked "$backup"', "true")),
    ):
        candidate = mutation(STOP_SCRIPT if label == "stop before backup" else DEPLOY_SCRIPT)
        try:
            if label == "stop before backup":
                require("bqi_backup_locked" in candidate, "safe-stop backup missing")
                ready_path = candidate.index("bqi_backup_locked")
                require(ready_path < candidate.index("systemctl poweroff", ready_path),
                        "safe-stop backup ordering violated")
            else:
                require('bqi_restore_locked "$backup"' in candidate, "rollback restore call missing")
        except (AssertionError, ValueError):
            continue
        raise AssertionError(f"negative mutation was not rejected: {label}")

    for label, mutation in (
        ("removed auth", lambda s: s.replace("auth_basic \"Bakata QA (private)\";", "auth_basic off;")),
        ("open webhook route", lambda s: s.replace("return 404;", "proxy_pass http://127.0.0.1:8080;")),
        ("widen signed ingress", lambda s: s.replace(
            "location = /wp-json/bakata/v1/mercadopago/payment",
            "location ^~ /wp-json/bakata/v1/mercadopago",
        )),
        ("remove ingress rate limit", lambda s: s.replace(
            "limit_req zone=bqi_per_ip burst=30 nodelay;",
            "limit_req zone=unbounded;",
        )),
    ):
        try:
            validate_nginx(mutation(HTTPS))
        except AssertionError:
            continue
        raise AssertionError(f"negative mutation was not rejected: {label}")


def main() -> int:
    validate_template(TEMPLATE)
    validate_oidc()
    validate_compose(COMPOSE)
    validate_nginx(HTTPS)
    validate_http_nginx(HTTP, NGINX_LIMITS)
    validate_workflows()
    validate_host_operations()
    test_dns_contract()
    test_negative_mutations()
    print(
        "BQI offline architecture, least-exposure, activation/rollback gates, "
        "DNS, and negative mutation contracts passed."
    )
    print("No AWS APIs, DNS writes, secrets, public endpoints, or billable resources were used.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
