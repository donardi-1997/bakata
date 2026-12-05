#!/usr/bin/env bash
# Quiesce the Compose WordPress writer while capturing its database and files.
# Install root-owned beside bakata-backup-dev; invoked only from its locked job.
set -euo pipefail

out=${1:?Usage: consistent-compose-snapshot.sh EMPTY_OUTPUT_DIRECTORY}
[[ -d "$out" && -z $(find "$out" -mindepth 1 -maxdepth 1 -print -quit) ]] || {
  echo 'Output directory must exist and be empty' >&2
  exit 1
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
