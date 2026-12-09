"""BCO-11b: reviewed target inventory, not execution authority."""
from dataclasses import dataclass, asdict
from types import MappingProxyType

ACCOUNT = "765761474007"
REGION = "us-east-1"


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


DESTINATIONS = MappingProxyType({
    "production": Destination(
        "bakata-prod-2gb", "bakata-prod-2gb",
        "arn:aws:lightsail:us-east-1:765761474007:Instance/217479b8-64a9-4899-bc8e-15972f14a381",
        "172.26.0.229", "mi-071156ed6317fad48", "ip-172-26-0-229",
        "BakataReleaseProductionPreflight", "not-configured"),
    "qa": Destination(
        "bakata-qa-2gb", "bakata-qa-2gb",
        "arn:aws:lightsail:us-east-1:765761474007:Instance/4c881f7d-098e-4b71-898d-0c2c817d3c82",
        "172.26.4.126", "mi-0a10430256ad6f22d", "ip-172-26-4-126",
        "BakataReleaseQaPreflight", "paused"),
})


def destination(target):
    if not isinstance(target, str) or target not in DESTINATIONS:
        raise ValueError("unsupported-release-target")
    return DESTINATIONS[target]


def candidate_binding(target):
    d = asdict(destination(target))
    d.pop("preflight_role")
    d.pop("logical_instance")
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
