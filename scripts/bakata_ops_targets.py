"""Single reviewed environment registry; not execution authority.

Every Python consumer derives account, region, target identity and
provisioning state from here. Host-side scripts that cannot import this
module (installed outside the repository) are verified against it by tests.

Only ``production`` is provisioned today (bakata-prod-4gb). ``qa`` has no
Lightsail instance, its static IP was released and its SSM node was retired;
it is reported as NOT PROVISIONED and is never synthesized. Historical
identities stay in Git history and in the dated operations documents.
"""
from dataclasses import dataclass, asdict
from types import MappingProxyType

ACCOUNT = "765761474007"
REGION = "us-east-1"
CONTROL_BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"


@dataclass(frozen=True)
class Destination:
    logical_instance: str
    lightsail_name: str
    lightsail_arn: str
    private_ip: str
    managed_instance: str
    hostname: str
    preflight_role: str
    activation: str
    public_url: str | None
    static_ip_names: tuple[str, ...]
    expected_tag: str | None


# Observed read-only on 2026-12-15 with STS, Lightsail GetInstances and SSM
# DescribeInstanceInformation. The static IP keeps its historical resource
# name ``bakata-dev-ip``; the name does not identify the host.
PRODUCTION = Destination(
    logical_instance="bakata-prod-4gb",
    lightsail_name="bakata-prod-4gb",
    lightsail_arn="arn:aws:lightsail:us-east-1:765761474007:Instance/fa908313-c55c-4283-9b07-30ef3c125155",
    private_ip="172.26.7.217",
    managed_instance="mi-00a0a0f9c8820db5c",
    hostname="ip-172-26-7-217",
    preflight_role="BakataReleaseProductionPreflight",
    activation="not-configured",
    public_url="https://bakata.store",
    static_ip_names=("bakata-prod-ip", "bakata-dev-ip"),
    expected_tag="production",
)

DESTINATIONS = MappingProxyType({"production": PRODUCTION})
ENVIRONMENT_ORDER = ("production", "qa")
# A missing host is an explicit state, never an empty identity or a match.
UNPROVISIONED = MappingProxyType({
    "qa": "no-lightsail-instance; static-ip-released; ssm-node-retired",
})


def destination(target):
    if not isinstance(target, str) or target in UNPROVISIONED:
        raise ValueError("target-not-provisioned")
    if target not in DESTINATIONS:
        raise ValueError("unsupported-release-target")
    return DESTINATIONS[target]


def provisioned(target):
    return isinstance(target, str) and target in DESTINATIONS


def candidate_binding(target):
    d = asdict(destination(target))
    d.pop("preflight_role")
    d.pop("logical_instance")
    d.pop("static_ip_names")
    d.pop("expected_tag")
    d.pop("public_url")
    return dict(d, account=ACCOUNT, region=REGION, environment=target)


def validate_inventory(target, *, account, region, lightsail, ssm):
    """Correlate raw AWS inventory observations; not a host attestation.

    A trusted caller must fetch complete fresh data itself. Never accept
    remote client observations as proof of identity or execution authority.
    No API calls, credentials, role assumption or SSM execution here.
    """
    d = destination(target)
    if account != ACCOUNT or region != REGION:
        raise ValueError("target-account-region-mismatch")
    if type(lightsail) is not list or type(ssm) is not list:
        raise ValueError("invalid-target-inventory")
    instances = [r for r in lightsail if isinstance(r, dict) and (
        r.get("arn") == d.lightsail_arn or r.get("name") == d.lightsail_name
        or r.get("privateIpAddress") == d.private_ip)]
    nodes = [r for r in ssm if isinstance(r, dict) and (
        r.get("InstanceId") == d.managed_instance or r.get("IPAddress") == d.private_ip)]
    if len(instances) != 1 or len(nodes) != 1:
        raise ValueError("target-inventory-missing-or-ambiguous")
    host, node = instances[0], nodes[0]
    if (host.get("arn") != d.lightsail_arn or host.get("name") != d.lightsail_name
            or host.get("privateIpAddress") != d.private_ip
            or host.get("location", {}).get("regionName") != REGION
            or host.get("state", {}).get("name") != "running"
            or node.get("InstanceId") != d.managed_instance
            or node.get("IPAddress") != d.private_ip
            or node.get("ResourceType") != "ManagedInstance"
            or node.get("PlatformType") != "Linux" or node.get("PingStatus") != "Online"):
        raise ValueError("target-inventory-drift")
    return {"target":target,"inventory_correlation":"matched",
            "host_identity_verified":False,"deployment_authorized":False,
            "execution_enabled":False,"binding":candidate_binding(target)}
