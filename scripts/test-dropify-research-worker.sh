#!/usr/bin/env bash
# Disposable hosted CI only. No AWS actions or supplier credentials.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
prebuilt=""
if [[ ${1:-} == --prebuilt ]]; then
  [[ $# == 3 || $# == 4 ]]
  prebuilt="$2"
  db_image="$3"
  shard=${4:-normal}
else
  [[ ( $# == 3 || $# == 4 ) && -f $1 && -f $2 && -f $3 ]]
  shard=${4:-all}
fi
# Each shard runs on a separate disposable hosted runner. Keep related
# windows in the same shard: their durable ledger must never be exported.
case "$shard" in
  all) scenarios=(normal crash window1 window2 window1-recovery window2-crash window1-missing window2-missing) ;;
  normal) scenarios=(normal) ;;
  container-smoke) scenarios=() ;;
  crash) scenarios=(crash) ;;
  windows) scenarios=(window1 window2) ;;
  recovery) scenarios=(window1-recovery window2-crash) ;;
  missing) scenarios=(window1-missing window2-missing) ;;
  *) echo 'Unknown research test shard' >&2; exit 1 ;;
esac
repo=$(cd "$(dirname "$0")/.." && pwd)
tag="bk-research-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
[[ $tag =~ ^bk-research-[0-9]+-[0-9]+$ ]]
temp=$(mktemp -d)
net="$tag-net"
db="$tag-db"
worker="$tag-worker"
image="$tag:fixture"
for name in "$db" "$worker"; do if docker inspect "$name" >/dev/null 2>&1; then exit 1; fi; done
if docker network inspect "$net" >/dev/null 2>&1; then exit 1; fi
if docker image inspect "$image" >/dev/null 2>&1; then exit 1; fi
cleanup() {
  docker rm -fv "$worker" "$db" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  # The fixture coordinator runs as UID 33, so remove its private exchange as root.
  for private in "$temp/exchange" "$temp/receipts"; do
    if [[ -d "$private" ]]; then sudo -n rm -rf -- "$private"; fi
  done
  rm -rf -- "$temp"
}
trap cleanup EXIT
if [[ -n "$prebuilt" ]]; then
  docker image inspect "$prebuilt" >/dev/null
  docker image inspect "$db_image" >/dev/null
  docker tag "$prebuilt" "$image"
else
  sha=$(sha256sum "$2" | cut -d ' ' -f 1)
  python3 "$repo/scripts/prepare-dropify-research-context.py" "$1" "$2" "$3" "$temp/context" --candidate-sha256 "$sha"
  for base in mariadb:11.4 wordpress:php8.3-apache wordpress:cli-php8.3; do
    docker pull "$base" >/dev/null
  done
  db_image=mariadb:11.4
  docker build --network none --tag "$image" "$temp/context"
fi
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = 33:33
# No runtime flag => no WordPress bootstrap.
if docker run --rm --network none "$image"; then echo 'Expected disabled worker'; exit 1; fi
docker network create --internal --subnet 172.30.254.0/28 "$net" >/dev/null
test "$(docker network inspect --format '{{.Internal}}' "$net")" = true
# The normal shard owns the standalone CLI smoke. All mode retains legacy coverage.
if [[ "$shard" == all || "$shard" == normal || "$shard" == container-smoke ]]; then
docker run -d --pull=never --name "$db" --network "$net" --ip 172.30.254.3 --memory 512m --cpus .5 \
  -e MARIADB_DATABASE=fixture -e MARIADB_USER=fixture -e MARIADB_PASSWORD=ci-research-only \
  -e MARIADB_ROOT_PASSWORD=ci-research-root-only "$db_image" >/dev/null
for i in $(seq 1 60); do
  if docker exec "$db" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1; then break; fi
  test "$i" -lt 60
  sleep 2
done
# Shared network namespace models Fargate task-local localhost communication.
# No published ports, production mounts, external routes or Docker socket.
tmpfs_mount=/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777
common=(--pull=never --network "container:$db" --read-only --tmpfs "$tmpfs_mount" \
  --memory 768m --cpus .75 --pids-limit 64 --cap-drop ALL --security-opt no-new-privileges \
  -e BAKATA_RESEARCH_FIXTURE=1)
timeout 180 docker run --name "$worker" "${common[@]}" "$image" > "$temp/pages.jsonl"
test "$(docker inspect --format '{{.State.ExitCode}}' "$worker")" = 0
test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$worker")" = true
test "$(docker inspect --format '{{.HostConfig.Memory}}' "$worker")" = 805306368
test -z "$(docker port "$db")"
# The ephemeral DB is not a durable authorization ledger. Reusing it is denied.
set +e
timeout 30 docker run --rm "${common[@]}" "$image" >/dev/null 2>&1
repeat_status=$?
set -e
test "$repeat_status" = 1
PYTHONPATH="$repo/services/intelligence" python3 - "$temp/pages.jsonl" "$temp/catalog.sqlite" <<'PY'
from datetime import datetime,timezone
from pathlib import Path
import sqlite3,sys
from intelligence.dropify_bridge import BridgeArchive,decode
from intelligence.dropify_pagination import compare
raw=Path(sys.argv[1]).read_bytes().splitlines()
assert len(raw)==2
now=datetime.now(timezone.utc)
assert all(b"canary" not in x for x in raw)
assert [len(decode(x,now)[1]["rows"]) for x in raw]==[10,3]
summary=compare(raw,now=now)
assert summary["status"]=="no-observed-anomaly" and summary["unique_ids"]==13
with sqlite3.connect(sys.argv[2]) as db:
    archive=BridgeArchive(db)
    assert sum(archive.ingest(x,"ci-research",now)["inserted"] for x in raw)==13
    assert len(archive.candidates(store="7",in_stock=True))==13
    assert sum(archive.ingest(x,"ci-research",now)["inserted"] for x in raw)==0
print("CLI-only research worker: 13 distinct synthetic products, localhost DB, immutable root and no commercial mutations.")
PY
fi

# Legacy and multiventana scenarios with fresh database, PKI and private IPC.
# Separate normal and recovery censuses; keep only the ledger between windows.
# The ledger lives on the runner, not in the worker's mounted exchange.
chmod 0711 "$temp"
mkdir "$temp/coordinator-test"
chmod 0755 "$temp/coordinator-test"
cp -R "$repo/services/intelligence/intelligence" "$temp/coordinator-test/intelligence"
cp "$repo/scripts/test-research-worker-local.py" "$temp/coordinator-test/local.py"
cp "$repo/scripts/test-research-worker-window.py" "$temp/coordinator-test/window.py"
chmod -R a+rX "$temp/coordinator-test"
for scenario in "${scenarios[@]}"; do
  echo "Research shard $shard: $scenario"
  docker rm -fv "$worker" "$db" >/dev/null 2>&1 || true
  if [[ -d "$temp/exchange" ]]; then sudo -n rm -rf -- "$temp/exchange"; fi
  if [[ $scenario != window2 && $scenario != window2-crash && $scenario != window2-missing && -d "$temp/receipts" ]]; then sudo -n rm -rf -- "$temp/receipts"; fi
  mkdir "$temp/exchange"
  if [[ $scenario != window2 && $scenario != window2-crash && $scenario != window2-missing ]]; then mkdir "$temp/receipts"; else sleep 10; fi
  sudo -n chown 33:33 "$temp/exchange" "$temp/receipts"
  sudo -n chmod 0700 "$temp/exchange" "$temp/receipts"
  docker run -d --pull=never --name "$db" --network "$net" --ip 172.30.254.3 --memory 512m --cpus .5 \
    -e MARIADB_DATABASE=fixture -e MARIADB_USER=fixture -e MARIADB_PASSWORD=ci-research-only \
    -e MARIADB_ROOT_PASSWORD=ci-research-root-only "$db_image" >/dev/null
  for i in $(seq 1 60); do
    if docker exec "$db" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1; then break; fi
    test "$i" -lt 60
    sleep 2
  done
  sudo -n env GITHUB_ACTIONS=true RUNNER_ENVIRONMENT=github-hosted /usr/bin/python3 \
    "$repo/scripts/run-research-catalog-mtls.py" "$tag" "$temp" \
    "${BAKATA_RESEARCH_TEST_PYTHON:?Test-only emulator Python required}" "$scenario"
done
