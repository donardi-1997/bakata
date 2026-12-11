#!/usr/bin/env bash
# Dedicated ephemeral GitHub runner only. Never execute on an operator host.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "$(ps -p 1 -o comm=)" = systemd
candidate=b1220f8d244dd864b6d47d41d677c03155580f7c
root=/opt/bakata/commerce-proxy
state=/etc/bakata-commerce
unit=/etc/systemd/system/bakata-commerce-proxy.service
service=bakata-commerce-proxy.service
fixture="$(mktemp -d)"
prefix="c1-install-proof-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
base="$prefix:base"
image="$prefix:fixture"
client="$prefix-client"
net="$prefix-client-net"
test ! -e "$root" && test ! -e "$state" && test ! -e "$unit"
test -z "$(docker ps -aq --filter label=com.docker.compose.project=bakata-commerce-proxy)"
test -z "$(docker network ls --filter name=^bakata-commerce-app$ -q)"
test -z "$(docker network ls --filter name=^bakata-commerce-outbound$ -q)"
receipt() { printf 'C1_INSTALL_PROOF %s\n' "$1"; }
cleanup() {
  rc=$?
  trap - EXIT
  set +e
  if test "$rc" != 0; then
    sudo systemctl show "$service" -p LoadState -p ActiveState -p SubState --no-pager
    sudo journalctl -u "$service" -n 40 --no-pager
    docker ps -a --filter label=com.docker.compose.project=bakata-commerce-proxy --format '{{.Names}} {{.Status}}'
  fi
  if sudo test -f "$state/installation.json" && sudo test -f "$root/services/commerce-proxy/install_gateway.py"; then
    sudo python3 "$root/services/commerce-proxy/install_gateway.py" rollback || rc=1
  fi
  docker rm -f "$client" >/dev/null 2>&1
  docker network rm "$net" >/dev/null 2>&1
  docker image rm "$image" "$base" >/dev/null 2>&1
  if sudo test -e "$unit" || test -n "$(docker ps -aq --filter label=com.docker.compose.project=bakata-commerce-proxy)" ||
     test -n "$(docker network ls --filter name=^bakata-commerce-app$ -q)" ||
     test -n "$(docker network ls --filter name=^bakata-commerce-outbound$ -q)"; then
    receipt cleanup_failed
    rc=1
  else
    # Test-only generated keys and local checkout. Never print or export them.
    sudo rm -rf -- "$state" "$root"
    receipt cleanup_pass
  fi
  rm -rf -- "$fixture"
  exit "$rc"
}
trap cleanup EXIT
# GitHub-hosted disposable runner ships /opt world-writable. Reproduce
# production custody rather than weakening the installer's ancestor check.
test "$(stat -c %u /opt)" = 0
test ! -L /opt
sudo chmod go-w /opt
sudo install -d -o root -g root -m 0755 /opt/bakata
test ! -L /opt/bakata
test "$(stat -c %u /opt/bakata)" = 0
sudo chmod go-w /opt/bakata
receipt fixture_custody_hardened
sudo git -c safe.directory="$GITHUB_WORKSPACE" clone --no-hardlinks --local "$GITHUB_WORKSPACE" "$root"
sudo git -C "$root" checkout --detach "$candidate"
test "$(sudo git -C "$root" rev-parse HEAD)" = "$candidate"
sudo chmod -R go-w "$root"
sudo python3 -m unittest discover -s "$root/scripts" -p test_bci_commerce_installer.py -v
receipt offline_contracts_pass
docker build --pull=false -t "$base" "$root/services/commerce-proxy"
receipt exact_candidate_build_pass
# Only the fixture resolver config differs; production resolver and upstream
# connectivity are deliberately not tested. No provider HTTP request is made.
cat > "$fixture/unbound.conf" <<'CONF'
server:
  interface: 127.0.0.1
  port: 5353
  do-ip6: no
  username: unbound
  chroot: ""
  directory: /tmp
  pidfile: /run/unbound.pid
  use-syslog: no
  logfile: ""
  serve-expired: no
  cache-min-ttl: 0
  cache-max-ttl: 10
  access-control: 127.0.0.0/8 allow
  module-config: "iterator"
  local-zone: "api.dropi.co." static
  local-data: "api.dropi.co. 10 IN A 93.184.216.2"
  local-zone: "." refuse
CONF
printf 'FROM %s\nCOPY unbound.conf /etc/commerce/unbound.conf\n' "$base" > "$fixture/Dockerfile"
docker build --pull=false -t "$image" "$fixture"
image_id="$(docker image inspect "$image" --format '{{.Id}}')"
docker network create --internal --subnet 10.233.240.0/28 "$net"
docker run -d --name "$client" --network "$net" --entrypoint /bin/sleep "$base" 900
before="$(docker inspect "$client" --format '{{.Id}} {{json .NetworkSettings.Networks}}')"
installer="$root/services/commerce-proxy/install_gateway.py"
args=(--sha "$candidate" --image "$image_id" --wordpress "$client")
# Preflight diagnostics are safe here: synthetic fixture, no generated PKI.
# Exercise the exact candidate's checks individually if CLI returns a generic error.
if ! sudo python3 "$installer" plan "${args[@]}"; then
  sudo env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 python3 - "$installer" "$candidate" "$image_id" "$client" <<'PY'
import importlib.util
from pathlib import Path
import sys
path, sha, image, client = sys.argv[1:]
sys.path.insert(0, str(Path(path).parent))
spec = importlib.util.spec_from_file_location("c1_installer", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
for directory in (module.HERE, *module.HERE.parents):
    st = directory.stat()
    print("custody", str(directory), "uid", st.st_uid, "mode", oct(st.st_mode & 0o777), flush=True)
for name, check in [
    ("checkout", lambda: module.checked_checkout(sha)),
    ("image", lambda: module.local_image(image)),
    ("client", lambda: module.manage.validate_wp(client)),
    ("preflight", lambda: module.preflight(sha, image, client)),
]:
    try:
        check()
        print("preflight_diagnostic", name, "PASS", flush=True)
    except Exception as error:
        print("preflight_diagnostic", name, type(error).__name__, str(error)[:200], flush=True)
        raise SystemExit(1)
PY
  exit 1
fi
sudo test ! -e "$state"
sudo test ! -e "$unit"
receipt plan_pass
sudo python3 "$installer" install "${args[@]}" --ca-days 365 --leaf-days 90
test "$(sudo systemctl is-active "$service")" = active
test "$(sudo systemctl is-enabled "$service")" = enabled
test "$before" = "$(docker inspect "$client" --format '{{.Id}} {{json .NetworkSettings.Networks}}')"
gateway="$(docker ps -q --filter label=com.docker.compose.project=bakata-commerce-proxy --filter label=com.docker.compose.service=gateway)"
test -n "$gateway"
test "$(docker inspect "$gateway" --format '{{.Image}}')" = "$image_id"
docker exec "$gateway" /usr/bin/python3 /opt/commerce/gateway.py --health
docker exec "$gateway" nft list table inet commerce >/dev/null
docker exec -u proxy "$gateway" /bin/sh -c 'test -r /run/commerce-secrets/proxy.key && test -r /run/commerce-secrets/proxy-users && test ! -e /run/commerce-secrets/ca.key'
sudo test -f "$state/pki/authority/ca.key"
receipt install_pass
if sudo python3 "$installer" install "${args[@]}" --ca-days 365 --leaf-days 90; then
  echo "Unexpected second installation" >&2; exit 1
fi
receipt repeat_install_refused
sudo systemctl restart "$service"
for i in $(seq 1 45); do
  gateway="$(docker ps -q --filter label=com.docker.compose.project=bakata-commerce-proxy --filter label=com.docker.compose.service=gateway)"
  if test -n "$gateway" && docker exec "$gateway" /usr/bin/python3 /opt/commerce/gateway.py --health >/dev/null 2>&1; then break; fi
  sleep 2
done
docker exec "$gateway" /usr/bin/python3 /opt/commerce/gateway.py --health
test "$(sudo systemctl is-active "$service")" = active
test "$before" = "$(docker inspect "$client" --format '{{.Id}} {{json .NetworkSettings.Networks}}')"
receipt systemd_restart_pass
# Only this ephemeral hosted runner: verify the unit follows docker.service.
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${GITHUB_ACTIONS:-}" = true
# Compare stable network properties, not EndpointID/SandboxID or dynamic IP.
client_topology() {
  docker inspect "$client" | python3 -c 'import json,sys; w=json.load(sys.stdin)[0]; print(json.dumps({"id":w["Id"],"image":w["Image"],"restart":w["HostConfig"]["RestartPolicy"]["Name"],"networks":{k:{"id":v["NetworkID"],"aliases":sorted(v.get("Aliases") or [])} for k,v in w["NetworkSettings"]["Networks"].items()}},sort_keys=True))'
}
stable_before="$(client_topology)"
docker_before="$(sudo systemctl show docker.service -p InvocationID --value)"
gateway_started_before="$(docker inspect "$gateway" --format '{{.State.StartedAt}}')"
sudo systemctl restart docker.service
test "$(sudo systemctl is-active docker.service)" = active
docker_after="$(sudo systemctl show docker.service -p InvocationID --value)"
printf 'daemon invocation before=%s after=%s\n' "$docker_before" "$docker_after"
test -n "$docker_before" && test -n "$docker_after" && test "$docker_before" != "$docker_after"
receipt docker_daemon_invocation_changed
for i in $(seq 1 60); do
  gateway="$(docker ps -q --filter label=com.docker.compose.project=bakata-commerce-proxy --filter label=com.docker.compose.service=gateway)"
  if test -n "$gateway" && docker exec "$gateway" /usr/bin/python3 /opt/commerce/gateway.py --health >/dev/null 2>&1 &&
     test "$(docker inspect "$gateway" --format '{{.State.Health.Status}}')" = healthy; then break; fi
  sleep 2
done
test "$(sudo systemctl is-active "$service")" = active
test -n "$gateway"
test "$(docker inspect "$gateway" --format '{{.State.Health.Status}}')" = healthy
docker exec "$gateway" /usr/bin/python3 /opt/commerce/gateway.py --health
docker exec "$gateway" nft list table inet commerce >/dev/null
test "$(docker inspect "$gateway" --format '{{.Image}}')" = "$image_id"
test "$(docker inspect "$gateway" --format '{{.HostConfig.RestartPolicy.Name}}')" = no
test "$gateway_started_before" != "$(docker inspect "$gateway" --format '{{.State.StartedAt}}')"
receipt gateway_recovered_after_daemon
# Fixture has restart=no, so explicitly restore the same container if stopped.
# This does not prove the PROD WordPress boot coordinator.
if test "$(docker inspect "$client" --format '{{.State.Running}}')" != true; then
  docker start "$client" >/dev/null
fi
stable_after="$(client_topology)"
printf 'client topology before=%s\nafter=%s\n' "$stable_before" "$stable_after"
test "$stable_before" = "$stable_after"
test "$(docker network inspect "$net" --format '{{.Internal}}')" = true
test "$(docker inspect "$client" --format '{{.State.Running}}')" = true
# Update only the ephemeral full snapshot used by the subsequent rollback test.
before="$(docker inspect "$client" --format '{{.Id}} {{json .NetworkSettings.Networks}}')"
receipt client_isolation_preserved_after_daemon
receipt docker_daemon_restart_pass
sudo python3 "$installer" rollback
sudo test -f "$state/rollback.json"
sudo test -f "$state/pki/authority/ca.key"
sudo test ! -e "$unit"
test -z "$(docker ps -aq --filter label=com.docker.compose.project=bakata-commerce-proxy)"
test -z "$(docker network ls --filter name=^bakata-commerce-app$ -q)"
test -z "$(docker network ls --filter name=^bakata-commerce-outbound$ -q)"
test "$before" = "$(docker inspect "$client" --format '{{.Id}} {{json .NetworkSettings.Networks}}')"
receipt rollback_pass
sudo python3 "$installer" rollback
receipt repeated_rollback_pass
receipt PASS
