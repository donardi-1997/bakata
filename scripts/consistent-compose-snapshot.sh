#!/usr/bin/env bash
# Quiesce the Compose WordPress writer while capturing its database and files.
# Install root-owned beside bakata-backup-dev; acquires or verifies its operation lock.
set -euo pipefail

out=${1:?Usage: consistent-compose-snapshot.sh EMPTY_OUTPUT_DIRECTORY}
[[ -d "$out" && -z $(find "$out" -mindepth 1 -maxdepth 1 -print -quit) ]] || {
  echo 'Output directory must exist and be empty' >&2
  exit 1
}

lock_path=/run/lock/bakata-deploy.lock
if [[ ${COMPOSE_PROJECT_NAME:-} == bakata-bqi-qa ]]; then
  [[ ${COMPOSE_FILE:-} == /opt/bqi/qa/repo/infra/bqi/compose.yaml \
     && ${COMPOSE_ENV_FILES:-} == /etc/bqi/qa.env \
     && -r /var/lib/bqi/stack.env ]] \
    && grep -qx 'environment=qa' /var/lib/bqi/stack.env || {
    echo 'Unrecognized BQI QA snapshot context.' >&2
    exit 78
  }
  lock_path=/run/lock/bqi-qa-ops.lock
elif [[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted \
        && -n ${RUNNER_TEMP:-} && -d ${RUNNER_TEMP:-} \
        && ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]]; then
  if [[ ${BTH_FIXTURE:-} == 1 \
        && ${COMPOSE_PROJECT_NAME:-} == "bth-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-src" ]]; then
    lock_path="$RUNNER_TEMP/bakata-bth-snapshot-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT.lock"
  elif [[ ${BAKATA_BACKUP_RESTORE_DRILL:-} == 1 \
          && ${COMPOSE_PROJECT_NAME:-} =~ ^bakata-drill-src-[0-9]{14}-[0-9]+$ ]]; then
    lock_path="$RUNNER_TEMP/bakata-restore-snapshot-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT.lock"
  fi
fi
if [[ -e /proc/self/fd/9 ]]; then
  lock_target=$(readlink /proc/self/fd/9) || {
    echo 'Could not verify snapshot operation lock.' >&2
    exit 75
  }
  [[ $lock_target == "$lock_path" ]] || {
    echo 'Snapshot invoked without its expected operation lock.' >&2
    exit 75
  }
else
  exec 9>"$lock_path"
fi
flock -n 9 || {
  echo 'Another operation owns the snapshot lock.' >&2
  exit 75
}

# A prior production release with uncertain recovery blocks every snapshot
# entrypoint after it has acquired or inherited its operation lock.
release_marker=/var/lib/bakata-production-release/in-progress
[[ ! -e "$release_marker" && ! -L "$release_marker" ]] || {
  echo 'Producción requiere reconciliación del release; snapshot bloqueado.' >&2
  exit 78
}

# Never remove a maintenance marker that predates this backup.
docker compose run --rm -T --no-deps --entrypoint sh wordpress \
  -ec 'test ! -e /var/www/html/.maintenance' || {
  echo 'WordPress is already in maintenance mode; refusing backup' >&2
  exit 1
}

maintenance=0
stopped=0
cleanup() {
  local rc=$?
  trap - EXIT
  if (( maintenance )); then
    docker compose run --rm -T --no-deps --entrypoint sh wordpress \
      -ec 'rm -f /var/www/html/.maintenance' || rc=1
  fi
  if (( stopped )); then
    docker compose up -d --wait --wait-timeout 180 wordpress || rc=1
    docker compose run --rm -T cli wp core is-installed || rc=1
  elif (( maintenance )); then
    docker compose run --rm -T cli wp core is-installed || rc=1
  fi
  exit "$rc"
}
trap cleanup EXIT

docker compose run --rm -T cli wp maintenance-mode activate
maintenance=1
# Drain requests and stop the only application writer before either snapshot.
docker compose stop --timeout 30 wordpress
stopped=1
# Exclude the temporary maintenance sentinel from the recoverable file set.
docker compose run --rm -T --no-deps --entrypoint sh wordpress \
  -ec 'rm -f /var/www/html/.maintenance'
maintenance=0

docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb-dump --user=root --single-transaction --quick \
    --routines --events --triggers --databases "$MARIADB_DATABASE"
' | gzip -c > "$out/database.sql.gz"

# Read the same named volume without restarting the application container.
docker compose run --rm -T --no-deps --user 0:0 --entrypoint tar wordpress \
  -C /var/www/html -czf - \
  --exclude=./wp-content/themes/bakata \
  --exclude=./wp-content/plugins/bakata-core \
  . > "$out/wordpress.tar.gz"

gzip -t "$out/database.sql.gz"
tar -tzf "$out/wordpress.tar.gz" >/dev/null
echo 'Consistent Compose snapshot captured with WordPress quiesced.'
