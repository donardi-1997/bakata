#!/usr/bin/env bash
# End-to-end consistency and restore test using only disposable synthetic data.
set -euo pipefail
[[ ${BAKATA_BACKUP_RESTORE_DRILL:-} == 1 ]] || {
  echo 'Set BAKATA_BACKUP_RESTORE_DRILL=1 to authorize disposable Docker volumes.' >&2
  exit 1
}

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -W 2>/dev/null || pwd)
separator=':'
[[ ${OSTYPE:-} == msys* || ${OSTYPE:-} == cygwin* ]] && separator=';'
export COMPOSE_FILE="$repo/compose.yaml${separator}$repo/scripts/compose.backup-drill.yaml"
export COMPOSE_PROJECT_NAME=
export WP_VERSION=7.1.5 WC_VERSION=11.3.1
export DB_NAME=bakata DB_USER=bakata
export DB_PASSWORD="$(openssl rand -hex 24)"
export DB_ROOT_PASSWORD="$(openssl rand -hex 24)"
export WP_ADMIN_USER=bakata_restore_drill
export WP_ADMIN_EMAIL=restore-drill@example.test
export WP_ADMIN_PASSWORD="$(openssl rand -hex 24)"
export WP_TITLE='Bakata disposable restore drill'
export WP_PORT=8080 WP_URL=http://localhost:8080

suffix="$(date -u +%Y%m%d%H%M%S)-$$"
source_project="bakata-drill-src-$suffix"
target_project="bakata-drill-restore-$suffix"
work=$(mktemp -d "${TMPDIR:-/tmp}/bakata-restore-drill.XXXXXXXX")
chmod 700 "$work"
cleanup() {
  local rc=$?
  trap - EXIT
  COMPOSE_PROJECT_NAME="$target_project" docker compose down --volumes --remove-orphans >/dev/null 2>&1 || true
  COMPOSE_PROJECT_NAME="$source_project" docker compose down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf -- "$work"
  exit "$rc"
}
trap cleanup EXIT

export COMPOSE_PROJECT_NAME="$source_project"
echo "Starting disposable source project: $source_project"
bash scripts/bootstrap.sh
marker="restore-drill-$suffix"
export BAKATA_RESTORE_MARKER="$marker"
order_id=$(docker compose run --rm -T -e "BAKATA_RESTORE_MARKER=$marker" cli wp eval '
  $marker = getenv("BAKATA_RESTORE_MARKER");
  update_option("bakata_restore_drill_marker", $marker);
  $order = wc_create_order();
  $order->set_status("pending");
  $order->add_meta_data("_bakata_restore_drill_marker", $marker, true);
  $order->save();
  update_option("bakata_restore_drill_order_id", $order->get_id());
  echo $order->get_id();
')
[[ $order_id =~ ^[0-9]+$ && $order_id -gt 0 ]] || {
  echo "Could not create synthetic pending order: $order_id" >&2
  exit 1
}
docker compose run --rm -T --no-deps --user 33:33 -e "BAKATA_RESTORE_MARKER=$marker" \
  --entrypoint sh wordpress -ec \
  'mkdir -p /var/www/html/wp-content/uploads && printf "%s" "$BAKATA_RESTORE_MARKER" > /var/www/html/wp-content/uploads/restore-drill.marker'

snapshot_started=$SECONDS
bash scripts/consistent-compose-snapshot.sh "$work"
snapshot_seconds=$((SECONDS - snapshot_started))
if tar -tzf "$work/wordpress.tar.gz" | grep -Eq '^\./\.maintenance$|^\./wp-content/(themes/bakata|plugins/bakata-core)(/|$)'; then
  echo 'Snapshot unexpectedly contains maintenance marker or read-only code mounts' >&2
  exit 1
fi
docker compose run --rm -T --no-deps --entrypoint sh wordpress \
  -ec 'test ! -e /var/www/html/.maintenance'

export COMPOSE_PROJECT_NAME="$target_project"
echo "Starting isolated restore target: $target_project"
restore_started=$SECONDS
docker compose up -d --wait --wait-timeout 180 db
docker compose run --rm -T --no-deps --user 0:0 --entrypoint tar wordpress \
  -C /var/www/html -xzf - . < "$work/wordpress.tar.gz"
gzip -dc "$work/database.sql.gz" | docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb --user=root
'
docker compose up -d --wait --wait-timeout 180 wordpress
docker compose run --rm -T cli wp core is-installed
docker compose run --rm -T -e "BAKATA_RESTORE_MARKER=$marker" cli wp eval '
  $marker = get_option("bakata_restore_drill_marker");
  $id = (int) get_option("bakata_restore_drill_order_id");
  $order = wc_get_order($id);
  if ($marker !== getenv("BAKATA_RESTORE_MARKER")
      || !$order
      || $order->get_status() !== "pending"
      || $order->get_meta("_bakata_restore_drill_marker") !== $marker) {
    throw new RuntimeException("Restored DB/order marker mismatch");
  }
  echo "Restored synthetic pending order ", $id, " with DB marker.\n";
'
file_marker=$(docker compose run --rm -T --no-deps --entrypoint cat wordpress \
  /var/www/html/wp-content/uploads/restore-drill.marker)
[[ "$file_marker" == "$marker" ]] || {
  echo 'Restored uploads marker mismatch' >&2
  exit 1
}
restore_seconds=$((SECONDS - restore_started))
docker compose run --rm -T cli wp core version
docker compose run --rm -T cli wp plugin get woocommerce --field=version
echo "Restored uploads marker: $file_marker"
echo "Disposable drill timings: snapshot=${snapshot_seconds}s restore=${restore_seconds}s"
