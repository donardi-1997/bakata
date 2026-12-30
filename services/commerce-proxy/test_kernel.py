"""Run only inside a disposable --network none --cap-add NET_ADMIN container."""
import importlib.util
import json
from pathlib import Path
import pwd
import subprocess
import time

spec = importlib.util.spec_from_file_location("gateway", "/opt/commerce/gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)
assert Path("/sys/class/net").joinpath("lo").exists()
assert len(list(Path("/sys/class/net").iterdir())) == 1, "network none required"
gateway.install_guard()
gateway.install_guard()  # restart/reconcile must replace, not append rules

squid_uid = pwd.getpwnam("proxy").pw_uid


def chain(name):
    return subprocess.check_output(
        ["nft", "-n", "list", "chain", "inet", "commerce", name], text=True)


output = chain("output")
for name in gateway.PROVIDERS.values():
    assert (f"meta skuid {squid_uid} ip daddr @{name} "
            "tcp dport 443 accept") in output, name
squid_accepts = [line.strip() for line in output.splitlines()
                 if f"skuid {squid_uid}" in line and line.strip().endswith("accept")]
assert sorted(squid_accepts) == sorted(
    f"meta skuid {squid_uid} ip daddr @{name} tcp dport 443 accept"
    for name in gateway.PROVIDERS.values()), squid_accepts
input_rules = chain("input")
assert "policy drop" in input_rules
input_accepts = [line.strip().replace("ct state 0x2,0x4", "ct state established,related") for line in input_rules.splitlines()
                 if line.strip().endswith("accept")]
assert input_accepts == ['iifname "lo" accept',
                        "ct state established,related accept",
                        "ip saddr 172.30.246.3 tcp dport 8443 accept",
                        "ip saddr 172.30.246.3 tcp dport 465 accept"], input_accepts
relay_uid = pwd.getpwnam(gateway.MAIL_USER).pw_uid
relay_accepts = [line.strip() for line in output.splitlines()
                 if f"skuid {relay_uid}" in line]
assert relay_accepts == [
    f"meta skuid {relay_uid} ip daddr @spacemail tcp dport 465 accept"], relay_accepts


def addresses(host):
    table = json.loads(subprocess.check_output(
        ["nft", "-j", "list", "set", "inet", "commerce", gateway.SETS[host]]))
    return [item["set"].get("elem", []) for item in table["nftables"] if "set" in item][0]


dropi, mercado = gateway.HOSTS[:2]
gateway.replace_addresses(gateway.MAIL_HOST, ["1.1.1.1"], 1)
assert addresses(gateway.MAIL_HOST)
time.sleep(1.2)
assert not addresses(gateway.MAIL_HOST), "mail destination must expire"
gateway.replace_addresses(dropi, ["1.1.1.1"], 1)
gateway.replace_addresses(mercado, ["8.8.8.8"], 30)
assert addresses(dropi)
assert addresses(mercado)
time.sleep(1.2)
assert not addresses(dropi), "expired provider must lose kernel permission"
assert addresses(mercado), "one provider expiry must not affect the other"
gateway.replace_addresses(dropi, ["1.0.0.1"], 10)
try:
    gateway.replace_addresses(mercado, ["127.0.0.1"], 10)
except ValueError:
    pass
else:
    raise AssertionError("private address accepted")
assert addresses(mercado), "rejected replacement must not flush the other set"
try:
    gateway.replace_addresses("third-party.invalid.", ["1.1.1.1"], 10)
except ValueError:
    pass
else:
    raise AssertionError("unknown provider accepted")
for host in gateway.ALL_HOSTS:
    gateway.clear_addresses(host)
assert not addresses(dropi)
assert not addresses(mercado)
print(json.dumps({"status": "PASS", "network": "none", "mail_relay_rules": True,
                  "real_nft_guard": True, "chain_contract": True,
                  "kernel_timeout": True, "provider_isolation": True,
                  "atomic_replacement": True, "private_denied": True,
                  "third_party_denied": True, "fail_closed_empty_set": True}))
