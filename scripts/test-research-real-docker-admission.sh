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
[[ -z $(docker ps -aq) ]]
echo REAL_DOCKER_DISPOSABLE_RUNNER_CONFIRMED

cleanup() {
  local rc=$?
  trap - EXIT
  if ((rc)); then
    journalctl --no-pager -n 100 -u docker.service -u "${guards[0]}" -u "${guards[1]}" || true
  fi
  systemctl stop docker.socket docker.service || true
  systemctl disable "${guards[@]}" || true
  rm -f "$units/docker.service.d/99-bakata-ci-admission.conf"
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
install -m 0700 scripts/research_live_guarded_service.py "$root/scripts/"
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
systemctl daemon-reload
systemctl enable "${guards[@]}"
systemd-analyze verify "${names[@]/#/$units/}" docker.service docker.socket
for guard in "${guards[@]}"; do
  systemctl show docker.service -p Requires --value | tr ' ' '\n' | grep -Fx "$guard"
  systemctl show docker.service -p After --value | tr ' ' '\n' | grep -Fx "$guard"
done
echo REAL_UNIT_GRAPH_PASS

start_cold() {
  systemctl stop docker.socket docker.service
  systemctl reset-failed docker.service docker.socket "${guards[@]}" || true
  # Only delete the exact synthetic fixture tables while daemon is stopped.
  for table in bk_stop_1122334455667788 bk_stop_8877665544332211; do
    if /usr/sbin/nft list table inet "$table" >/dev/null 2>&1; then
      /usr/sbin/nft delete table inet "$table"
    fi
  done
}
for scope in guarded-rehearsal/stop live-egress; do
  start_cold
  intent="$state/$scope/current.json"
  mv "$intent" "$intent.good"
  printf 'invalid fixture\n' > "$intent"
  chmod 0600 "$intent"
  systemctl start docker.socket
  # Actual Docker client connects to actual systemd socket; no external network.
  if timeout 12 docker info >/dev/null 2>&1; then
    echo "Unexpected Docker admission" >&2
    exit 1
  fi
  # The client can fail for unrelated reasons; require explicit guard failure.
  if [[ $scope == live-egress ]]; then guard=${guards[1]}; else guard=${guards[0]}; fi
  systemctl is-failed "$guard"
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
