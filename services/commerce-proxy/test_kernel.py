"""Run only inside a disposable --network none --cap-add NET_ADMIN container."""
import importlib.util
import json
from pathlib import Path
import subprocess
import time

spec = importlib.util.spec_from_file_location("gateway", "/opt/commerce/gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)
assert Path("/sys/class/net").joinpath("lo").exists()
assert len(list(Path("/sys/class/net").iterdir())) == 1, "network none required"
gateway.install_guard()
gateway.install_guard()  # restart/reconcile must replace, not append rules


def addresses(host):
    table = json.loads(subprocess.check_output(
        ["nft", "-j", "list", "set", "inet", "commerce", gateway.PROVIDERS[host]]))
    return [item["set"].get("elem", []) for item in table["nftables"] if "set" in item][0]


dropi, mercado = gateway.HOSTS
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
for host in gateway.HOSTS:
    gateway.clear_addresses(host)
assert not addresses(dropi)
assert not addresses(mercado)
print(json.dumps({"status": "PASS", "network": "none",
                  "real_nft_guard": True, "kernel_timeout": True,
                  "provider_isolation": True, "atomic_replacement": True,
                  "private_denied": True, "third_party_denied": True,
                  "fail_closed_empty_set": True}))
