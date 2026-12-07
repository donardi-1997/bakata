#!/usr/bin/env bash
# Destructive to Docker lifecycle on this disposable CI runner ONLY.
# No image pulls, provider calls, AWS identity, credentials, or reboot.
set -euo pipefail
[[ $EUID == 0 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ -d /run/systemd/system && -x /usr/sbin/nft ]]
root=/opt/bakata/research
state=/var/lib/bakata-research
units=/etc/systemd/system
source="$PWD/infra/research-worker/systemd"
names=(bakata-guarded-boot-stop.service bakata-guarded-boot-recovery.service bakata-live-egress-stop.service bakata-live-pilot-recovery.service bakata-guarded-rehearsal.service)
guards=(bakata-guarded-boot-stop.service bakata-live-egress-stop.service)
[[ ! -e "$root" && ! -L "$root" && ! -e "$state" && ! -L "$state" ]]
for name in "${names[@]}"; do
  [[ $(systemctl show "$name" -p LoadState --value) == not-found ]]
done
[[ ! -e "$units/docker.service.d/99-bakata-ci-admission.conf" ]]
[[ ! -e "$units/docker.socket.d/99-bakata-ci-admission.conf" ]]
[[ -z $(docker ps -aq) ]]
echo REAL_DOCKER_DISPOSABLE_RUNNER_CONFIRMED

cleanup() {
  local rc=$?
  trap - EXIT
  if ((rc)); then
    journalctl --no-pager -n 100 -u docker.service -u "${guards[0]}" -u "${guards[1]}" -u bakata-guarded-boot-recovery.service || true
  fi
  systemctl stop docker.socket || true
  systemctl stop docker.service || true
  systemctl disable "${guards[@]}" || true
  rm -f "$units/docker.service.d/99-bakata-ci-admission.conf" "$units/docker.socket.d/99-bakata-ci-admission.conf"
  for name in "${names[@]}"; do rm -f "$units/$name"; done
  systemctl daemon-reload || true
  systemctl reset-failed docker.service docker.socket "${guards[@]}" || true
  # State and exact drop tables deliberately retained until runner destruction.
  exit "$rc"
}
trap cleanup EXIT
systemctl stop docker.socket docker.service
install -d -m 0700 "$root/services/intelligence" "$root/scripts" "$state"
cp -a services/intelligence/intelligence "$root/services/intelligence/"
install -m 0700 scripts/research_live_guarded_service.py scripts/research_live_staged_service.py scripts/research_live_pki.py scripts/test-research-postboot-recovery.py "$root/scripts/"
install -d -m 0700 "$state/guarded-rehearsal" "$state/guarded-rehearsal/stop" "$state/live-egress"
for name in "${names[@]}"; do install -m 0644 "$source/$name" "$units/$name"; done
export PYTHONPATH="$root/services/intelligence" PYTHONDONTWRITEBYTECODE=1
/usr/bin/python3 - <<'PY'
from pathlib import Path
from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_stop import persist_intent
state=Path("/var/lib/bakata-research")
# The public-looking provider address is only a syntactic sentinel; no traffic.
for scope,run,subnet in (
    ("guarded-rehearsal/stop","pilot-1122334455667788","10.231.71.0/24"),
    ("live-egress","pilot-8877665544332211","10.231.72.0/24")):
    persist_intent(state/scope,EgressBinding("bk-e"+run[-8:],"eth0",subnet,
                  subnet.rsplit(".",1)[0]+".2","8.8.8.8",run))
PY
# Independent pre-daemon assertion: do not restore or modify any rule here.
cat > "$root/scripts/verify-ci-guards.py" <<'PY'
from pathlib import Path
from intelligence.research_live_stop import EmergencyStop,load_intent
state=Path("/var/lib/bakata-research")
for scope in ("guarded-rehearsal/stop","live-egress"):
    assert EmergencyStop(load_intent(state/scope)).verify()
print("EXACT_SCOPED_GUARDS_BEFORE_DOCKER_PASS",flush=True)
PY
install -d -m 0755 "$units/docker.service.d"
cat > "$units/docker.service.d/99-bakata-ci-admission.conf" <<'UNIT'
[Service]
ExecStartPre=/usr/bin/env PYTHONPATH=/opt/bakata/research/services/intelligence PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 /opt/bakata/research/scripts/verify-ci-guards.py
UNIT
# Bound repeated activation of the same pending socket connection in the
# fault fixture. This is CI-only, not a production tuning change.
install -d -m 0755 "$units/docker.socket.d"
cat > "$units/docker.socket.d/99-bakata-ci-admission.conf" <<'UNIT'
[Socket]
TriggerLimitIntervalSec=2s
TriggerLimitBurst=1
UNIT
systemctl daemon-reload
systemctl enable "${guards[@]}"
systemd-analyze verify "${names[@]/#/$units/}" docker.service docker.socket
for guard in "${guards[@]}"; do
  systemctl show docker.service -p Requires --value | tr ' ' '\n' | grep -Fx "$guard"
  systemctl show docker.service -p After --value | tr ' ' '\n' | grep -Fx "$guard"
done
echo REAL_UNIT_GRAPH_PASS

start_cold() {
  systemctl stop docker.socket
  systemctl stop docker.service
  systemctl stop "${guards[@]}"
  systemctl reset-failed docker.service docker.socket "${guards[@]}"
  sleep 2
  # Only delete the exact synthetic fixture tables while daemon is stopped.
  for table in bk_stop_1122334455667788 bk_stop_8877665544332211; do
    if /usr/sbin/nft list table inet "$table" >/dev/null 2>&1; then
      /usr/sbin/nft delete table inet "$table"
    fi
  done
}
# Validate the real unit sandbox and valid fixtures independently first.
systemctl start "${guards[@]}"
/usr/bin/python3 "$root/scripts/verify-ci-guards.py"
echo REAL_GUARD_UNIT_SANDBOX_PASS
for scope in guarded-rehearsal/stop live-egress; do
  start_cold
  intent="$state/$scope/current.json"
  mv "$intent" "$intent.good"
  printf 'invalid fixture\n' > "$intent"
  chmod 0600 "$intent"
  if [[ $scope == live-egress ]]; then
    guard=${guards[1]}
    expected="Emergency egress closure unconfirmed"
  else
    guard=${guards[0]}
    expected="Guarded boot stop unconfirmed"
  fi
  cursor=$(journalctl -n 1 --show-cursor --no-pager | sed -n 's/^-- cursor: //p')
  [[ -n "$cursor" ]]
  systemctl start docker.socket
  # One real client; close the socket after the bounded attempt so a queued
  # connection cannot keep retriggering dependency failures during reset.
  if timeout 12 docker info >/dev/null 2>&1; then
    echo "Unexpected Docker admission" >&2
    exit 1
  fi
  # The dependency failure can return to the socket client before the
  # sibling oneshot finishes its nft transaction. Do not stop/reset the
  # transaction or inspect its table until that exact invocation finishes.
  if [[ $scope == live-egress ]]; then
    other=guarded-rehearsal/stop
    sibling=${guards[0]}
    run=pilot-1122334455667788
  else
    other=live-egress
    sibling=${guards[1]}
    run=pilot-8877665544332211
  fi
  deadline=$((SECONDS+15))
  until journalctl --after-cursor="$cursor" -u "$sibling" --no-pager -o cat | grep -F "$run" | grep -F 'emergency-drop-verified' >/dev/null &&
        [[ $(systemctl show "$sibling" -p ActiveState --value) == inactive ]] &&
        [[ $(systemctl show "$sibling" -p Result --value) == success ]]; do
    if ((SECONDS >= deadline)); then
      echo "Valid sibling guard did not finish successfully: $sibling" >&2
      exit 1
    fi
    sleep 0.2
  done
  journalctl --after-cursor="$cursor" -u "$guard" --no-pager | grep -F "$expected"
  journalctl --after-cursor="$cursor" -u docker.service --no-pager | grep -F "Job docker.service/start failed with result 'dependency'"
  if systemctl is-active --quiet docker.service; then exit 1; fi
  # Read only: never recreate the table to make the assertion pass.
  /usr/bin/python3 - "$other" <<'PY'
import sys
from pathlib import Path
from intelligence.research_live_stop import EmergencyStop,load_intent
assert EmergencyStop(load_intent(Path("/var/lib/bakata-research")/sys.argv[1])).verify()
PY
  systemctl stop docker.socket
  systemctl stop docker.service
  if systemctl is-active --quiet docker.service; then exit 1; fi
  echo "REAL_DOCKER_SOCKET_BLOCKED_$scope"
  mv -f "$intent.good" "$intent"
done
start_cold
systemctl start docker.socket
timeout 40 docker info >/dev/null
systemctl is-active --quiet docker.service
/usr/bin/python3 "$root/scripts/verify-ci-guards.py"
journalctl -b -u docker.service --no-pager | grep -F EXACT_SCOPED_GUARDS_BEFORE_DOCKER_PASS
echo REAL_DOCKER_SOCKET_BOTH_GUARDS_PASS

start_cold
systemctl start docker.service
timeout 20 docker info >/dev/null
/usr/bin/python3 "$root/scripts/verify-ci-guards.py"
echo REAL_DOCKER_DIRECT_BOTH_GUARDS_PASS
echo REAL_DOCKER_ADMISSION_REHEARSAL_PASS

# Exact published resources, all inert and stopped; restart daemon with durable
# state retained, then exercise the actual post-Docker recovery unit.
fixture="$root/scripts/test-research-postboot-recovery.py"
recovery=bakata-guarded-boot-recovery.service
/usr/bin/python3 "$fixture" seed
start_cold
systemctl start docker.service
timeout 20 docker info >/dev/null
/usr/bin/python3 "$fixture" bad
systemctl reset-failed "$recovery" "${guards[@]}"
if systemctl start "$recovery"; then
  echo "Unexpected recovery of mismatched network ID" >&2
  exit 1
fi
/usr/bin/python3 "$fixture" present
/usr/bin/python3 "$fixture" good
systemctl reset-failed "$recovery" "${guards[@]}"
systemctl start "$recovery"
/usr/bin/python3 "$fixture" verify
systemctl reset-failed "$recovery" "${guards[@]}"
systemctl start "$recovery"
/usr/bin/python3 "$fixture" verify
echo POSTBOOT_RECOVERY_IDEMPOTENT_PASS
echo REAL_DOCKER_POSTBOOT_RECOVERY_PASS
