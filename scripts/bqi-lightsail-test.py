#!/usr/bin/env python3
import copy
import importlib.util
import json
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location("guard", Path(__file__).with_name("bqi-lightsail-validate.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
cfg = json.loads(Path(sys.argv[1]).read_text())
root = Path(sys.argv[2]).resolve()
fixtures = Path(sys.argv[3]).resolve()
assert guard.validate(cfg, root, fixtures)["runtime"] == "NO-GO"
mutations = [
    lambda x: x.update(name="bakata"),
    lambda x: x["services"]["wordpress"].update(ports=[{"published":"8080"}]),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_SANDBOX_POLICY_ID="unversioned"),
    lambda x: x["networks"]["qa_private"].update(internal=False),
    lambda x: x["networks"]["qa_egress"].update(name="bakata-unapproved-egress"),
    lambda x: x["networks"]["qa_egress"].update(internal=True),
    lambda x: x["services"]["wordpress"]["networks"].pop("qa_egress"),
    lambda x: x["services"]["db"]["networks"].update(qa_egress=None),
    lambda x: x["services"]["wordpress"]["networks"]["qa_egress"].update(gw_priority=0),
    lambda x: x["services"]["wordpress"].update(privileged=True),
    lambda x: x["services"]["db"].update(image="mariadb:latest"),
    lambda x: x["services"]["cli"]["networks"].update(qa_egress={}),
    lambda x: x["volumes"]["db_data"].update(name="production_db"),
    lambda x: x["services"]["cli"]["build"].update(dockerfile="Dockerfile"),
    lambda x: x["services"]["wordpress"]["networks"]["qa_private"].update(ipv4_address="172.29.240.11"),
    lambda x: x["services"]["wordpress"]["volumes"].append({"type":"bind","source":"/etc","target":"/host","read_only":True}),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_SANDBOX_APPROVED="1"),
    lambda x: x["services"]["cli"]["environment"].update(BQI_QA_MP_SANDBOX_APPROVED="1"),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_REFUND_APPROVED="1"),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_REFUND_PAYMENT_IDS="123456789001"),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_REFUND_MAX_AMOUNT="1000"),
    lambda x: x["services"]["wordpress"]["environment"].update(WORDPRESS_CONFIG_EXTRA=x["services"]["wordpress"]["environment"]["WORDPRESS_CONFIG_EXTRA"].replace("staging", "production")),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_WEBHOOK_APPROVED="1"),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_WEBHOOK_POLICY_ID="unversioned"),
    lambda x: x["services"]["wordpress"]["environment"].update(BQI_QA_MP_WEBHOOK_SECRET="fixture-not-a-real-secret"),
    lambda x: x["services"]["cli"]["environment"].update(BQI_QA_MP_WEBHOOK_APPROVED="1"),
]
for mutate in mutations:
    candidate = copy.deepcopy(cfg)
    mutate(candidate)
    try:
        guard.validate(candidate,root,fixtures)
    except ValueError:
        continue
    raise AssertionError("unsafe mutation accepted")
print(f"PASS: baseline and {len(mutations)} negative mutations")

lifecycle = copy.deepcopy(cfg)
lifecycle_env = lifecycle["services"]["wordpress"]["environment"]
lifecycle_env.update(
    BQI_QA_MP_SANDBOX_APPROVED="1",
    BQI_QA_MP_WEBHOOK_APPROVED="1",
    BQI_QA_MP_WEBHOOK_SECRET="x" * 32,
)
assert guard.validate(lifecycle, root, fixtures, lifecycle=True)["runtime"] == "NO-GO"
assert guard.validate(
    lifecycle, root, fixtures, lifecycle=True, expected_webhook_approval="1"
)["runtime"] == "NO-GO"
try:
    guard.validate(
        lifecycle, root, fixtures, lifecycle=True, expected_webhook_approval="0"
    )
except ValueError:
    pass
else:
    raise AssertionError("lifecycle validation must bind to the requested webhook approval")

legacy_rollback = copy.deepcopy(cfg)
legacy_wp_environment = legacy_rollback["services"]["wordpress"]["environment"]
for key in (
    "BQI_QA_MP_WEBHOOK_APPROVED",
    "BQI_QA_MP_WEBHOOK_POLICY_ID",
    "BQI_QA_MP_WEBHOOK_SECRET",
):
    legacy_wp_environment.pop(key)
assert guard.validate(
    legacy_rollback, root, fixtures, lifecycle=True, expected_webhook_approval="0"
)["runtime"] == "NO-GO"
try:
    guard.validate(
        legacy_rollback, root, fixtures, lifecycle=True, expected_webhook_approval="1"
    )
except ValueError:
    pass
else:
    raise AssertionError("legacy rollback Compose must not enable the webhook")

lifecycle_mutations = [
    lambda x: x["services"]["wordpress"]["environment"].update(
        BQI_QA_MP_WEBHOOK_APPROVED="maybe"
    ),
    lambda x: x["services"]["wordpress"]["environment"].update(
        BQI_QA_MP_WEBHOOK_APPROVED="1", BQI_QA_MP_WEBHOOK_SECRET="short"
    ),
    lambda x: x["services"]["wordpress"]["environment"].update(
        BQI_QA_MP_WEBHOOK_APPROVED="1", BQI_QA_MP_WEBHOOK_SECRET=""
    ),
    lambda x: x["services"]["wordpress"]["environment"].update(
        BQI_QA_MP_WEBHOOK_APPROVED="0", BQI_QA_MP_WEBHOOK_SECRET="x" * 32
    ),
    lambda x: x["services"]["wordpress"]["environment"].update(
        BQI_QA_MP_WEBHOOK_POLICY_ID="unversioned"
    ),
    lambda x: x["services"]["wordpress"]["environment"].update(
        BQI_QA_MP_REFUND_APPROVED="1"
    ),
    lambda x: x["services"]["cli"]["environment"].update(
        BQI_QA_MP_WEBHOOK_APPROVED="1"
    ),
]
for mutate in lifecycle_mutations:
    candidate = copy.deepcopy(lifecycle)
    mutate(candidate)
    try:
        guard.validate(
            candidate, root, fixtures, lifecycle=True, expected_webhook_approval="1"
        )
    except ValueError:
        continue
    raise AssertionError("unsafe lifecycle mutation accepted")
print(f"PASS: explicit lifecycle mode, legacy rollback, and {len(lifecycle_mutations)} negative mutations")
