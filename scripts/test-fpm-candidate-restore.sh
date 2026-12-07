#!/usr/bin/env bash
# CI-only database + files restore rehearsal on the exact scanned FPM images.
set -euo pipefail
umask 077
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]]
[[ -z ${DOCKER_HOST:-} && -z ${DOCKER_CONTEXT:-} ]]
[[ "$(docker context inspect --format '{{.Endpoints.docker.Host}}' "$(docker context show)")" == unix://* ]]
[[ "$COMPOSE_PROJECT_NAME" == "bci-$GITHUB_RUN_ID-$GITHUB_JOB" ]]
[[ "$COMPOSE_FILE" == "$GITHUB_WORKSPACE/compose.yaml:$RUNNER_TEMP/fpm-compose.yaml" ]]
source_project="$COMPOSE_PROJECT_NAME"
target_project="$source_project-restore"
rollback_project="$source_project-rollback"
candidate_compose="$COMPOSE_FILE"
rollback_compose="$GITHUB_WORKSPACE/compose.yaml"
mkdir -p "$RUNNER_TEMP/fpm-restore-evidence"
for project in "$target_project" "$rollback_project"; do
  if [[ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ||
        -n "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")" ]]; then
    echo "Refusing to reuse pre-existing disposable resources for $project" >&2
    exit 1
  fi
done
work="$(mktemp -d "$RUNNER_TEMP/fpm-restore.XXXXXXXX")"
cleanup() {
  local rc=$?
  trap - EXIT
  COMPOSE_PROJECT_NAME="$rollback_project" COMPOSE_FILE="$rollback_compose" \
    docker compose --profile tools down -v --remove-orphans || rc=1
  COMPOSE_PROJECT_NAME="$target_project" COMPOSE_FILE="$candidate_compose" \
    docker compose down -v --remove-orphans || rc=1
  COMPOSE_PROJECT_NAME="$source_project" COMPOSE_FILE="$candidate_compose" \
    docker compose down -v --remove-orphans || rc=1
  for project in "$source_project" "$target_project" "$rollback_project"; do
    if [[ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ||
          -n "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")" ]]; then
      echo "Disposable resources remain for $project" >&2
      rc=1
    fi
  done
  rm -rf -- "$work"
  exit "$rc"
}
trap cleanup EXIT
db_check() {
  docker compose exec -T db sh -ec 'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-check -uroot --all-databases'
}
docker compose exec -T db mariadb --version | grep -F '11.4.'
docker compose up -d http
curl --fail --silent --show-error --retry 10 --retry-all-errors --max-time 20 http://localhost:8080/ > "$work/source.html"
grep -qi 'bakata\|bakatá' "$work/source.html"
marker="fpm-restore-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
export BAKATA_RESTORE_MARKER="$marker"
docker compose run --rm -T -e BAKATA_RESTORE_MARKER cli wp eval '
  $marker = getenv("BAKATA_RESTORE_MARKER");
  $order = wc_create_order();
  $order->set_status("pending");
  $order->add_meta_data("_bakata_restore_drill_marker", $marker, true);
  $order->save();
  update_option("bakata_restore_drill_marker", $marker);
  update_option("bakata_restore_drill_order_id", $order->get_id());
'
docker compose exec -T --user 82:82 -e BAKATA_RESTORE_MARKER wordpress sh -ec '
  mkdir -p /var/www/html/wp-content/uploads
  printf "%s" "$BAKATA_RESTORE_MARKER" > /var/www/html/wp-content/uploads/restore-drill.marker
'
db_check
# Stop the HTTP gateway before the shared snapshot helper quiesces the FPM writer.
docker compose stop http
mkdir "$work/snapshot"
bash scripts/consistent-compose-snapshot.sh "$work/snapshot"
(
  cd "$work/snapshot"
  sha256sum database.sql.gz wordpress.tar.gz > "$work/SHA256SUMS"
  sha256sum -c "$work/SHA256SUMS"
)
docker compose stop
export COMPOSE_PROJECT_NAME="$target_project"
docker compose up -d --wait --wait-timeout 180 db
docker compose run --rm -T --no-deps --user 0:0 --entrypoint tar wordpress \
  -C /var/www/html -xzf - < "$work/snapshot/wordpress.tar.gz"
gzip -dc "$work/snapshot/database.sql.gz" | docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb -uroot
'
db_check
docker compose up -d --wait --wait-timeout 180 wordpress
docker compose up -d http
docker compose run --rm -T cli wp core is-installed
docker compose run --rm -T cli wp plugin is-active woocommerce
docker compose run --rm -T cli wp plugin is-active bakata-core
docker compose run --rm -T cli wp theme is-active bakata
docker compose run --rm -T -e BAKATA_RESTORE_MARKER cli wp eval '
  $marker = getenv("BAKATA_RESTORE_MARKER");
  $order = wc_get_order((int) get_option("bakata_restore_drill_order_id"));
  if (get_option("bakata_restore_drill_marker") !== $marker || !$order ||
      $order->get_status() !== "pending" || $order->get_meta("_bakata_restore_drill_marker") !== $marker ||
      get_option("woocommerce_currency") !== "COP") {
    throw new RuntimeException("Restored database or synthetic order mismatch");
  }
'
[[ "$(docker compose exec -T wordpress cat /var/www/html/wp-content/uploads/restore-drill.marker)" == "$marker" ]]
[[ "$(curl --fail --silent --show-error --retry 10 --retry-all-errors --max-time 20 http://localhost:8080/wp-content/uploads/restore-drill.marker)" == "$marker" ]]
curl --fail --silent --show-error --max-time 20 http://localhost:8080/wp-json/ | python3 -c 'import json,sys; assert "wc/store/v1" in json.load(sys.stdin)["namespaces"]'
# Roll back the isolated snapshot to the original Apache + MariaDB Compose stack.
# This proves the candidate backup can restore onto the pre-migration runtime.
docker compose stop
export COMPOSE_PROJECT_NAME="$rollback_project"
export COMPOSE_FILE="$rollback_compose"
docker compose --profile tools up -d --wait --wait-timeout 180 db
docker compose run --rm -T --no-deps --user 0:0 --entrypoint tar wordpress \
  -C /var/www/html -xzf - < "$work/snapshot/wordpress.tar.gz"
gzip -dc "$work/snapshot/database.sql.gz" | docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb -uroot
'
docker compose exec -T db mariadb --version | grep -F '11.4.'
db_check
docker compose up -d --wait --wait-timeout 180 wordpress
docker compose run --rm -T cli wp core is-installed
docker compose run --rm -T cli wp plugin is-active woocommerce
docker compose run --rm -T cli wp plugin is-active bakata-core
docker compose run --rm -T cli wp theme is-active bakata
docker compose run --rm -T -e BAKATA_RESTORE_MARKER cli wp eval '
  $marker = getenv("BAKATA_RESTORE_MARKER");
  $order = wc_get_order((int) get_option("bakata_restore_drill_order_id"));
  if (get_option("bakata_restore_drill_marker") !== $marker || !$order ||
      $order->get_status() !== "pending" || $order->get_meta("_bakata_restore_drill_marker") !== $marker ||
      get_option("woocommerce_currency") !== "COP") {
    throw new RuntimeException("Rollback database or synthetic order mismatch");
  }
'
[[ "$(docker compose exec -T wordpress cat /var/www/html/wp-content/uploads/restore-drill.marker)" == "$marker" ]]
curl --fail --silent --show-error --retry 10 --retry-all-errors --max-time 20 \
  http://localhost:8080/wp-content/uploads/restore-drill.marker | grep -qx "$marker"
curl --fail --silent --show-error --max-time 20 http://localhost:8080/wp-json/ \
  | python3 -c 'import json,sys; assert "wc/store/v1" in json.load(sys.stdin)["namespaces"]'
echo 'Snapshot rollback from candidate FPM stack to original Apache stack passed.'
# Publish only checksums and synthetic success markers, never database/files/.env.
cp "$work/SHA256SUMS" "$RUNNER_TEMP/fpm-restore-evidence/snapshot-sha256.txt"
printf 'source_commit=%s\nrun_id=%s\nrun_attempt=%s\nrollback_runtime=original-compose-apache-mariadb-11.4\nstatus=isolated-11.4-db-files-order-http-restore-and-apache-rollback-passed\n' \
  "$GITHUB_SHA" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" > "$RUNNER_TEMP/fpm-restore-evidence/restore.txt"
