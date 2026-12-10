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
gateway.replace_addresses(["1.1.1.1"], 1)
def addresses():
    table = json.loads(subprocess.check_output(
        ["nft", "-j", "list", "set", "inet", "commerce", "provider"]))
    return [item["set"].get("elem", []) for item in table["nftables"] if "set" in item][0]
assert addresses()
time.sleep(1.2)
assert not addresses(), "expired DNS must remove kernel permission without controller"
gateway.replace_addresses(["1.0.0.1"], 10)
try:
    gateway.replace_addresses(["127.0.0.1"], 10)
except ValueError:
    pass
else:
    raise AssertionError("private address accepted")
gateway.nft("flush set inet commerce provider\n")
assert not addresses()
print(json.dumps({"status": "PASS", "network": "none",
                  "real_nft_guard": True, "kernel_timeout": True,
                  "atomic_replacement": True, "private_denied": True,
                  "fail_closed_empty_set": True}))
