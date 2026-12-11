#!/usr/bin/env bash
# GitHub-hosted disposable smoke. No credentials of Dropi, no live calls.
set -Eeuo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
prebuilt=""
if [[ ${1:-} == --prebuilt ]]; then
  [[ $# == 3 ]]
  prebuilt="$2"
  db_image="$3"
else
  [[ $# == 3 && -f $1 && -f $2 && -f $3 ]]
fi
repo=$(cd "$(dirname "$0")/.." && pwd)
tag="bk-live-candidate-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
[[ $tag =~ ^bk-live-candidate-[0-9]+-[0-9]+$ ]]
temp=$(mktemp -d)
image="$tag:smoke"; db="$tag-db"; net="$tag-net"; vol="$tag-data"
if docker inspect "$db" >/dev/null 2>&1; then exit 1; fi
if docker image inspect "$image" >/dev/null 2>&1 || docker network inspect "$net" >/dev/null 2>&1 || docker volume inspect "$vol" >/dev/null 2>&1; then exit 1; fi
cleanup(){
  docker rm -fv "$db" >/dev/null 2>&1 || true
  docker volume rm "$vol" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  rm -rf "$temp"
}
trap cleanup EXIT
if [[ -n "$prebuilt" ]]; then
  docker image inspect "$prebuilt" >/dev/null
  docker image inspect "$db_image" >/dev/null
  docker tag "$prebuilt" "$image"
else
  python3 "$repo/scripts/prepare-dropify-research-context.py" "$1" "$2" "$3" "$temp/context" --variant live --candidate-sha256 "$(sha256sum "$2"|cut -d' ' -f1)" --woo-sha256 "$(sha256sum "$3"|cut -d' ' -f1)"
  test ! -e "$temp/context/sandbox-fixture.php"
  test ! -e "$temp/context/run-fixture.sh"
  docker build --network none --tag "$image" "$temp/context"
fi
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = 33:33
if docker run --rm --network none "$image" doctor; then exit 1; fi
if [[ -z "$prebuilt" ]]; then
  db_image='mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5'
  docker pull "$db_image" >/dev/null
fi
docker network create --internal "$net" >/dev/null
test "$(docker network inspect --format '{{.Internal}}' "$net")" = true
docker volume create "$vol" >/dev/null
# Synthetic DB-only password; never a provider credential.
password=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
printf '%s' "$password" > "$temp/db-password"
sudo -n chown 33:33 "$temp/db-password"
chmod_status=0
sudo -n chmod 0400 "$temp/db-password" || chmod_status=$?
test "$chmod_status" = 0
docker run -d --pull=never --name "$db" --network "$net" --memory 512m --cpus .5 -e MARIADB_DATABASE=research -e MARIADB_USER=research -e MARIADB_PASSWORD="$password" -e MARIADB_ROOT_PASSWORD=ci-live-root-only -v "$vol:/var/lib/mysql" "$db_image" >/dev/null
unset password
for i in $(seq 1 60); do
  if docker exec "$db" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1; then break; fi
  test "$i" -lt 60; sleep 2
done
tmpfs_mount=/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777
common=(--rm --pull=never --network "container:$db" --read-only --tmpfs "$tmpfs_mount" --memory 768m --cpus .75 --pids-limit 64 --cap-drop ALL --security-opt no-new-privileges -e BAKATA_RESEARCH_LIVE_PILOT=1 -v "$temp/db-password:/run/bakata-private/db-password:ro")
timeout 90 docker run "${common[@]}" "$image" bootstrap
test "$(timeout 30 docker run "${common[@]}" "$image" doctor)" = LIVE_CANDIDATE_BOOT_PASS
if timeout 20 docker run "${common[@]}" "$image" bootstrap >/dev/null 2>&1; then exit 1; fi
if timeout 20 docker run "${common[@]}" -e BAKATA_RESEARCH_FIXTURE=1 "$image" doctor >/dev/null 2>&1; then exit 1; fi
if timeout 20 docker run "${common[@]}" -e BAKATA_PILOT_RUN=pilot-ci -e BAKATA_PILOT_STORE=7 "$image" page pilot-ci 7 1 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa >/dev/null 2>&1; then exit 1; fi
test -z "$(docker port "$db")"
docker image inspect --format 'LIVE_CANDIDATE_IMAGE_ID={{.Id}}' "$image"
echo 'Live image offline bootstrap, modules, activation, default deny and missing ledger: PASS.'
# Reuse the exact built live-reader image; the nested TLS lab has its own internal network.
sudo -n env GITHUB_ACTIONS=true RUNNER_ENVIRONMENT=github-hosted \
  BAKATA_EXPORT_READER_BUNDLE="${BAKATA_EXPORT_READER_BUNDLE:-0}" \
  GITHUB_SHA="${GITHUB_SHA:-}" GITHUB_EVENT_PATH="${GITHUB_EVENT_PATH:-}" \
  GITHUB_RUN_ID="${GITHUB_RUN_ID:-}" GITHUB_RUN_ATTEMPT="${GITHUB_RUN_ATTEMPT:-}" \
  PYTHONPATH="$repo/services/intelligence" /usr/bin/python3 "$repo/scripts/test-dropify-live-proxy.py" "$image" "$db_image"
