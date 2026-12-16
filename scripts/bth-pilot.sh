#!/usr/bin/env bash
# CI-only synthetic test harness. Never run on a persistent or production host.
set -Eeuo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && ${BTH_FIXTURE:-} == 1 ]]
[[ ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]]
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"
[[ ! -e .env && ! -L .env && -z ${DOCKER_HOST:-} && -z ${DOCKER_CONTEXT:-} ]]
[[ $(docker context show) == default ]]
[[ $(docker context inspect default --format '{{.Endpoints.docker.Host}}') == unix:///var/run/docker.sock ]]
prefix="bth-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
work=$(mktemp -d "${RUNNER_TEMP:?}/bth.XXXXXXXX")
chmod 700 "$work"
mkdir "$work/snapshot" "$work/phases"
BTH_MODE=${BTH_MODE:-parallel}
[[ $BTH_MODE == parallel || $BTH_MODE == sequential ]]
report_path="$RUNNER_TEMP/bth-report-$BTH_MODE.json"
relay_pids=()
source scripts/bth-workers.sh
set -m
started=$SECONDS
export DB_NAME=bakata DB_USER=bakata
export DB_PASSWORD="$(openssl rand -hex 24)" DB_ROOT_PASSWORD="$(openssl rand -hex 24)"
export WP_ADMIN_USER=bth_admin WP_ADMIN_EMAIL=bth@example.test
export WP_ADMIN_PASSWORD="$(openssl rand -hex 24)"
export WP_TITLE='BTH synthetic store' WP_VERSION=7.1.5 WC_VERSION=11.3.1
export WP_PORT=18081 WP_URL=http://127.0.0.1:18081
export COMPOSE_PROJECT_NAME="$prefix-src" COMPOSE_FILE="$repo/compose.yaml"
export BTH_INTELLIGENCE_IMAGE="bth-intelligence:$(git rev-parse HEAD)"
# Explicitly avoid loading credentials from any existing local config.
printf '# BTH ephemeral; values supplied by environment\n' > .env
cleanup() {
  rc=$?
  trap - EXIT ERR TERM INT
  set +e
  worker_abort
  python3 scripts/bth_report.py "$work/phases" "$report_path" --mode "$BTH_MODE" --wall-seconds "$((SECONDS-started))" --sha "$(git rev-parse HEAD)"
  report_rc=$?
  for role in src a b; do
    if [[ $role == src ]]; then
      docker compose -f "$repo/compose.yaml" -p "$prefix-$role" --profile tools down -v --remove-orphans >/dev/null 2>&1 || rc=1
    else
      docker compose -f "$repo/compose.yaml" -f "$repo/infra/bth/compose.isolated.yaml" -p "$prefix-$role" --profile tools down -v --remove-orphans >/dev/null 2>&1 || rc=1
    fi
  done
  docker compose -f services/intelligence/compose.yaml -f infra/bth/compose.intelligence.yaml -p "$prefix-intel" --profile jobs down -v --remove-orphans >/dev/null 2>&1 || rc=1
  docker image rm "$BTH_INTELLIGENCE_IMAGE" >/dev/null 2>&1 || true
  rm -f -- .env
  rm -rf -- "$work"
  (( rc == 0 && report_rc == 0 )) || exit 1
  exit 0
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
# Do not disable errexit inside a tested function. ERR trap records failed phase.
current_phase=
phase_start=0
on_error() {
  rc=$?
  if [[ -n $current_phase ]]; then
    printf '%s\t%s\tfailure\n' "$current_phase" "$((SECONDS-phase_start))" > "$work/phases/$current_phase.tsv"
    current_phase=
  fi
  exit "$rc"
}
trap on_error ERR
phase() {
  current_phase=$1; shift
  phase_start=$SECONDS
  "$@"
  printf '%s\t%s\tsuccess\n' "$current_phase" "$((SECONDS-phase_start))" > "$work/phases/$current_phase.tsv"
  current_phase=
}
ic() {
  docker compose -f services/intelligence/compose.yaml -f infra/bth/compose.intelligence.yaml -p "$prefix-intel" --profile jobs "$@"
}
build_intelligence() {
  # fixture-ci (not the default runtime target) carries the hash-locked test
  # wheels the reused fixture image needs; its pip layer requires network.
  docker build --target fixture-ci --tag "$BTH_INTELLIGENCE_IMAGE" services/intelligence
}
reuse_intelligence() {
  ic config --quiet
  ic run --rm -T fixture python -m unittest discover -s tests -v
  ic run --rm -T fixture
  ic run --rm -T scheduler enqueue bth-fixture --due 0
  ic run --rm -T scheduler run-once
  ic run --rm -T scheduler list | python3 -c 'import sys,json; rows=json.load(sys.stdin); assert len(rows)==1 and rows[0]["status"]=="succeeded"'
}
store() {
  docker compose "$@"
}
wp() {
  store run --rm -T cli wp "$@"
}
check_scope() {
  store --profile tools config --format json | python3 scripts/bth_guard.py "$COMPOSE_PROJECT_NAME" "$repo" "$1"
}
assert_clone() {
  store run --rm -T -e BTH_FIXTURE=1 -e "BTH_EXPECTED_MARKER=$1" cli wp eval "$(tail -n +2 qa/bth/assert-clone.php)"
}
bootstrap() {
  check_scope source
  bash scripts/bootstrap.sh
  store exec -T wordpress sh -ec 'mkdir -p /var/www/html/wp-content/mu-plugins; cat > /var/www/html/wp-content/mu-plugins/bth-offline.php; chmod 0444 /var/www/html/wp-content/mu-plugins/bth-offline.php' < qa/bth/offline-mu.php
  wp option update woocommerce_currency COP
  wp option update woocommerce_coming_soon no
  wp option update bth_fixture_marker "$prefix-base"
  assert_clone "$prefix-base"
}
snapshot() {
  bash scripts/consistent-compose-snapshot.sh "$work/snapshot"
  (cd "$work/snapshot" && sha256sum database.sql.gz wordpress.tar.gz > SHA256SUMS)
  # Stop source so port 18081 can be reused. Never publish snapshot contents.
  store down -v
}
select_clone() {
  export COMPOSE_PROJECT_NAME="$prefix-$1"
  export COMPOSE_FILE="$repo/compose.yaml:$repo/infra/bth/compose.isolated.yaml"
  if [[ $1 == a ]]; then export WP_PORT=18081; else export WP_PORT=18082; fi
  export WP_URL="http://127.0.0.1:$WP_PORT"
}
start_relay() {
  local cid pid
  cid=$(store ps -q wordpress)
  [[ $cid =~ ^[a-f0-9]{64}$ ]]
  [[ $(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cid") == "$COMPOSE_PROJECT_NAME" ]]
  [[ $(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$cid") == wordpress ]]
  [[ $(docker network inspect --format '{{.Internal}}' "${COMPOSE_PROJECT_NAME}_default") == true ]]
  node qa/bth/relay.mjs "$WP_PORT" "$cid" > "$work/relay-$WP_PORT.log" 2>&1 &
  pid=$!
  relay_pids+=("$pid")
  for attempt in $(seq 1 30); do
    kill -0 "$pid"
    if grep -qx "BTH relay ready $WP_PORT" "$work/relay-$WP_PORT.log"; then return 0; fi
    sleep 0.2
  done
  echo "BTH loopback relay not ready" >&2
  return 1
}
restore_clone() {
  select_clone "$1"
  check_scope clone
  (cd "$work/snapshot" && sha256sum -c SHA256SUMS)
  store up -d --wait --wait-timeout 180 db
  store run --rm -T --no-deps --user 0:0 --entrypoint tar wordpress \
    -C /var/www/html -xzf - . < "$work/snapshot/wordpress.tar.gz"
  gzip -dc "$work/snapshot/database.sql.gz" | store exec -T db sh -ec 'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb --user=root'
  store up -d --wait --wait-timeout 180 wordpress
  wp option update home "$WP_URL"
  wp option update siteurl "$WP_URL"
  wp core is-installed
  wp plugin is-active woocommerce
  wp plugin is-active bakata-core
  wp theme is-active bakata
  assert_clone "$prefix-base"
  wp option update bth_fixture_marker "$prefix-$1"
  assert_clone "$prefix-$1"
  start_relay
  curl --fail --silent --show-error --retry 3 --retry-all-errors --max-time 20 "$WP_URL/" -o /dev/null
}
browser_smoke() {
  select_clone "$1"
  node qa/bth/smoke.mjs "$WP_URL/"
}
isolation() {
  select_clone a; assert_clone "$prefix-a"
  select_clone b; assert_clone "$prefix-b"
}
intelligence_lane() {
  phase intelligence_image build_intelligence
  phase intelligence_reuse reuse_intelligence
}
source_lane() {
  phase clean_bootstrap bootstrap
  phase snapshot snapshot
}
clone_a_lane() {
  phase restore_a restore_clone a
  phase browser_a browser_smoke a
}
clone_b_lane() {
  phase restore_b restore_clone b
  phase browser_b browser_smoke b
}
pair intelligence_lane source_lane
pair clone_a_lane clone_b_lane
phase isolation isolation
