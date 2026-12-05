#!/usr/bin/env python3
"""Static safety contract for the Lightsail QA cron runner and systemd units."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
runner = (ROOT / "scripts/bqi-lightsail-wp-cron.sh").read_text(encoding="utf-8")
service = (ROOT / "infra/systemd/bakata-lightsail-qa-wp-cron.service").read_text(encoding="utf-8")
timer = (ROOT / "infra/systemd/bakata-lightsail-qa-wp-cron.timer").read_text(encoding="utf-8")

required_runner_fragments = (
    "label=com.docker.compose.project=bakata-lightsail-qa",
    "label=com.docker.compose.service=wordpress",
    "Expected exactly one running Bakatá Lightsail QA WordPress container.",
    "--user 33:33",
    'wp_get_environment_type() !== "staging"',
    'get_option("siteurl") !== "https://qa.bakata.store"',
    "php -f /var/www/html/wp-cron.php",
)
assert all(fragment in runner for fragment in required_runner_fragments)
assert "docker compose" not in runner
assert "curl " not in runner

assert "User=root" in service
assert "UMask=0077" in service
assert "ExecStart=/usr/local/sbin/bqi-lightsail-wp-cron" in service
assert "TimeoutStartSec=300" in service
assert "OnActiveSec=2min" in timer
assert "OnUnitActiveSec=5min" in timer
assert "bakata-lightsail-qa-wp-cron.service" in timer

print("QA WP-Cron runner safety contract: PASS")
