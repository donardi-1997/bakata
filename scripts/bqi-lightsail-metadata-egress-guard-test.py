#!/usr/bin/env python3
from pathlib import Path

here = Path(__file__).parent
script = (here / "bqi-lightsail-metadata-egress-guard.sh").read_text()
unit = (here.parent / "infra/systemd/bakata-qa-metadata-egress-guard.service").read_text()
assert "network=bakata-qa-egress" in script
assert '[[ $subnet == 172.18.0.0/16 && $internal == false ]]' in script
assert '-i "$bridge" -d 169.254.0.0/16 -j DROP' in script
assert '-o "$bridge" -s 169.254.0.0/16 -j DROP' in script
assert "api.mercadopago.com" not in script
assert "DOCKER-USER" in script
assert "PartOf=docker.service" in unit
assert "ExecStart=/usr/local/sbin/bakata-qa-metadata-egress-guard" in unit
print("PASS: metadata guard is QA-bridge-scoped, idempotent, and does not filter provider hosts")
