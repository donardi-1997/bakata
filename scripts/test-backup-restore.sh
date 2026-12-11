#!/usr/bin/env bash
# End-to-end full restore rehearsal using only disposable synthetic data.
set -euo pipefail
umask 077
[[ ${BAKATA_BACKUP_RESTORE_DRILL:-} == 1 ]] || {
  echo 'Set BAKATA_BACKUP_RESTORE_DRILL=1 to authorize disposable Docker volumes.' >&2
  exit 1
}
if [[ ${OSTYPE:-} == msys* || ${OSTYPE:-} == cygwin* ]]; then
  echo 'Restore drill requires Linux; Windows ACL permissions and flock are not verified.' >&2
  exit 78
fi
[[ -z ${DOCKER_HOST:-} && -z ${DOCKER_CONTEXT:-} ]] || {
  echo 'Restore drill refuses Docker endpoint overrides.' >&2
  exit 78
}
docker_endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}' \
  "$(docker context show)")
case "$docker_endpoint" in
  unix://*) ;;
  *)
    echo 'Restore drill requires a local Docker endpoint.' >&2
    exit 78
    ;;
esac

source_repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
commit=$(git -C "$source_repo" rev-parse --verify HEAD)
if ! git -C "$source_repo" diff --quiet "$commit" --; then
  echo 'Refusing restore drill with tracked source changes; use an immutable commit.' >&2
  exit 1
fi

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
trap 'rm -rf -- "$work"' EXIT
[[ "$work" == "${TMPDIR:-/tmp}"/bakata-restore-drill.* ]] || {
  echo 'Unexpected temporary restore path.' >&2
  exit 1
}
work=$(cd -- "$work" && pwd -P)
chmod 700 "$work"
repo="$work/source-release"
mkdir -p "$repo"
git -C "$source_repo" archive --format=tar "$commit" | gzip -n > "$work/application.tar.gz"
tar -tzf "$work/application.tar.gz" >/dev/null
tar -xzf "$work/application.tar.gz" -C "$repo"
git -C "$repo" init --quiet
# umask 077 protects the package workspace; restore read/search access on the
# application tree so container UID 33 can read the bind-mounted source.
chmod -R a+rX "$repo"
cat > "$work/.env" <<EOF
WP_VERSION=$WP_VERSION
WC_VERSION=$WC_VERSION
DB_NAME=$DB_NAME
DB_USER=$DB_USER
DB_PASSWORD=$DB_PASSWORD
DB_ROOT_PASSWORD=$DB_ROOT_PASSWORD
WP_ADMIN_USER=$WP_ADMIN_USER
WP_ADMIN_EMAIL=$WP_ADMIN_EMAIL
WP_ADMIN_PASSWORD=$WP_ADMIN_PASSWORD
WP_TITLE=$WP_TITLE
WP_PORT=$WP_PORT
WP_URL=$WP_URL
EOF
chmod 600 "$work/.env"
cp "$work/.env" "$repo/.env"
chmod 600 "$repo/.env"
source_compose="$repo/compose.yaml:$repo/scripts/compose.backup-drill.yaml"
export COMPOSE_FILE="$source_compose"
cd "$repo"
target_root="$work/restore-release"
cleanup_projects() {
  local failed=0 project
  if ! COMPOSE_FILE="$source_compose" COMPOSE_PROJECT_NAME="$target_project" \
      docker compose down --volumes --remove-orphans >/dev/null; then
    failed=1
  fi
  if ! COMPOSE_FILE="$source_compose" COMPOSE_PROJECT_NAME="$source_project" \
      docker compose down --volumes --remove-orphans >/dev/null; then
    failed=1
  fi
  for project in "$target_project" "$source_project"; do
    if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$project") \
       || -n $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]]; then
      echo "Disposable Compose resources remain for $project." >&2
      failed=1
    fi
  done
  return "$failed"
}
cleanup() {
  local rc=$?
  trap - EXIT
  cleanup_projects || rc=1
  rm -rf -- "$work"
  exit "$rc"
}
trap cleanup EXIT

now_ms() {
  python3 -c 'import time; print(time.time_ns() // 1_000_000)'
}
database_check() {
  docker compose exec -T db sh -ec '
    export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
    exec mariadb-check --user=root --check --all-databases
  '
}

export COMPOSE_PROJECT_NAME="$source_project"
echo "Starting isolated source project: $source_project (commit $commit)"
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
database_check
last_synthetic_write_ms=$(now_ms)

snapshot_started_ms=$(now_ms)
snapshot_dir="$work/snapshot"
mkdir "$snapshot_dir"
bash scripts/consistent-compose-snapshot.sh "$snapshot_dir"
snapshot_finished_ms=$(now_ms)
snapshot_ms=$((snapshot_finished_ms - snapshot_started_ms))
synthetic_write_to_snapshot_ms=$((snapshot_started_ms - last_synthetic_write_ms))
mv "$snapshot_dir/database.sql.gz" "$work/"
mv "$snapshot_dir/wordpress.tar.gz" "$work/"
rmdir "$snapshot_dir"
if tar -tzf "$work/wordpress.tar.gz" | grep -Eq '^\./\.maintenance$|^\./wp-content/(themes/bakata|plugins/bakata-core)(/|$)'; then
  echo 'Snapshot unexpectedly contains maintenance marker or read-only code mounts' >&2
  exit 1
fi
docker compose run --rm -T --no-deps --entrypoint sh wordpress \
  -ec 'test ! -e /var/www/html/.maintenance'
database_check

# Bind the checksummed synthetic config to the commit artifact.
printf '%s\n' "$commit" > "$work/git-commit"
docker compose ps -q | xargs -r docker inspect \
  --format '{{.Name}} {{.Config.Image}} {{.Image}}' | sed 's#^/##' | sort > "$work/image-ids"
tar -czf "$work/host-config.tar.gz" \
  -C "$repo" compose.yaml scripts/compose.backup-drill.yaml \
  -C "$work" .env
(
  cd "$work"
  sha256sum application.tar.gz database.sql.gz wordpress.tar.gz host-config.tar.gz \
    git-commit image-ids > SHA256SUMS
  sha256sum -c SHA256SUMS
)

# Keep the QA host within its memory budget while the separate restore target runs.
COMPOSE_FILE="$source_compose" COMPOSE_PROJECT_NAME="$source_project" \
  docker compose stop --timeout 30

target_root="$work/restore-release"
mkdir -p "$target_root"
tar -xzf "$work/application.tar.gz" -C "$target_root"
chmod -R a+rX "$target_root"
tar -xzf "$work/host-config.tar.gz" -C "$target_root"
[[ $(<"$work/git-commit") == "$commit" ]] || {
  echo 'Restored release commit identity mismatch.' >&2
  exit 1
}
[[ -f "$target_root/.env" && -f "$target_root/scripts/compose.backup-drill.yaml" ]] || {
  echo 'Restored runtime configuration is incomplete.' >&2
  exit 1
}
cmp -s "$work/.env" "$target_root/.env" || {
  echo 'Restored synthetic runtime configuration does not match its backup.' >&2
  exit 1
}
target_compose="$target_root/compose.yaml:$target_root/scripts/compose.backup-drill.yaml"

export COMPOSE_FILE="$target_compose"
export COMPOSE_PROJECT_NAME="$target_project"
docker compose config --quiet
echo "Starting disposable restore target: $target_project"
restore_started_ms=$(now_ms)
docker compose up -d --wait --wait-timeout 180 db
docker compose run --rm -T --no-deps --user 0:0 --entrypoint tar wordpress \
  -C /var/www/html -xzf - . < "$work/wordpress.tar.gz"
gzip -dc "$work/database.sql.gz" | docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb --user=root
'
database_check
docker compose up -d --wait --wait-timeout 180 wordpress
# Run the same four independent WP-CLI checks in one disposable CLI container.
# Each wp invocation is still a separate process; sh -e stops on any failure.
# Read the helper from the checksum-verified restored release, not a live mount.
restore_checks_started_ms=$(now_ms)
docker compose run --rm -T cli sh -eu -s < "$target_root/scripts/restore-drill-verify-state.sh"
echo "BCI_TIMING restore_state_checks_ms=$(( $(now_ms) - restore_checks_started_ms ))"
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
  if (get_option("woocommerce_currency") !== "COP") {
    throw new RuntimeException("Restored WooCommerce configuration mismatch");
  }
  echo "Restored synthetic pending order ", $id, " with DB/WooCommerce markers.\n";
'
file_marker=$(docker compose run --rm -T --no-deps --entrypoint cat wordpress \
  /var/www/html/wp-content/uploads/restore-drill.marker)
[[ "$file_marker" == "$marker" ]] || {
  echo 'Restored uploads marker mismatch' >&2
  exit 1
}
http_smoke=$(docker compose run --rm -T --no-deps --entrypoint php cli -r '
  $context = stream_context_create(["http" => [
    "ignore_errors" => true,
    "header" => "Host: localhost:8080\r\n",
  ]]);
  $body = @file_get_contents("http://wordpress/", false, $context);
  $status = $http_response_header[0] ?? "";
  if (!is_string($body) || !str_contains($body, "Bakata disposable restore drill")
      || !preg_match("/^HTTP\\/\\d(?:\\.\\d)? 200\\b/", $status)) {
    fwrite(STDERR, "Restored HTTP smoke failed: " . $status . "\n");
    exit(1);
  }
  echo $status;
')
restore_finished_ms=$(now_ms)
restore_ms=$((restore_finished_ms - restore_started_ms))
rpo_observed_ms=0
[[ $synthetic_write_to_snapshot_ms -ge 0 ]] || {
  echo 'Synthetic write timestamp is later than the snapshot start.' >&2
  exit 1
}
wp_version=$(docker compose run --rm -T cli wp core version)
wc_version=$(docker compose run --rm -T cli wp plugin get woocommerce --field=version)
echo "Restored uploads marker: $file_marker"
echo "Restored release commit: $commit"
echo "Restored WordPress/WooCommerce: $wp_version / $wc_version"
echo "Restored functional HTTP smoke: $http_smoke"
echo "Observed isolated backup/restore: snapshot=${snapshot_ms}ms RTO=${restore_ms}ms RPO_data_loss=0ms (synthetic writes included)"

cleanup_projects
if [[ -n ${BAKATA_BACKUP_DRILL_EVIDENCE_PATH:-} ]]; then
  case "$BAKATA_BACKUP_DRILL_EVIDENCE_PATH" in
    "$source_repo"/docs/evidence/*.json) ;;
    *) echo 'Evidence path must be under docs/evidence/*.json in this worktree.' >&2; exit 1 ;;
  esac
  export BAKATA_DRILL_COMMIT="$commit"
  export BAKATA_DRILL_CAPTURED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  export BAKATA_DRILL_SOURCE_PROJECT="$source_project"
  export BAKATA_DRILL_TARGET_PROJECT="$target_project"
  export BAKATA_DRILL_ORDER_ID="$order_id"
  export BAKATA_DRILL_WP_VERSION="$wp_version"
  export BAKATA_DRILL_WC_VERSION="$wc_version"
  export BAKATA_DRILL_HTTP_STATUS="$http_smoke"
  export BAKATA_DRILL_SNAPSHOT_MS="$snapshot_ms"
  export BAKATA_DRILL_RTO_MS="$restore_ms"
  export BAKATA_DRILL_RPO_OBSERVED_MS="$rpo_observed_ms"
  export BAKATA_DRILL_WRITE_TO_SNAPSHOT_MS="$synthetic_write_to_snapshot_ms"
  export BAKATA_DRILL_PROJECT_CLEANUP_OK=true
  python3 - "$work" "$BAKATA_BACKUP_DRILL_EVIDENCE_PATH" <<'PY'
import hashlib
import json
import os
import sys
from pathlib import Path

work = Path(sys.argv[1])
destination = Path(sys.argv[2])
checksums = {}
for row in (work / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
    checksum, name = row.split(maxsplit=1)
    checksums[name.lstrip("*")] = checksum
manifest_sha256 = hashlib.sha256((work / "SHA256SUMS").read_bytes()).hexdigest()
record = {
    "schema": "bakata-bpr-full-restore-drill-v1",
    "captured_at": os.environ["BAKATA_DRILL_CAPTURED_AT"],
    "environment": "isolated disposable QA Compose projects; synthetic fixture only",
    "application": {
        "commit": os.environ["BAKATA_DRILL_COMMIT"],
        "artifact": "application.tar.gz",
        "sha256": checksums["application.tar.gz"],
    },
    "backup": {
        "database_sha256": checksums["database.sql.gz"],
        "wordpress_files_sha256": checksums["wordpress.tar.gz"],
        "runtime_config_sha256": checksums["host-config.tar.gz"],
        "source_image_manifest_sha256": checksums["image-ids"],
        "release_commit_file_sha256": checksums["git-commit"],
        "sha256_manifest_sha256": manifest_sha256,
        "checksum_verification": "PASS",
        "database_dump_integrity": "PASS (gzip test and restored mariadb-check)",
        "synthetic_wp_order_id": os.environ["BAKATA_DRILL_ORDER_ID"],
    },
    "restore": {
        "destination_project": os.environ["BAKATA_DRILL_TARGET_PROJECT"],
        "wordpress_version": os.environ["BAKATA_DRILL_WP_VERSION"],
        "woocommerce_version": os.environ["BAKATA_DRILL_WC_VERSION"],
        "woocommerce_pending_order_and_options": "PASS",
        "uploads_marker": "PASS",
        "woocommerce_and_bakata_plugins_active": "PASS",
        "theme_active": "PASS",
        "functional_http_status": os.environ["BAKATA_DRILL_HTTP_STATUS"],
        "candidate_or_active_application_modified": False,
        "temporary_projects_and_volumes_removed": (
            os.environ["BAKATA_DRILL_PROJECT_CLEANUP_OK"] == "true"
        ),
    },
    "recovery_metrics": {
        "observed_isolated_restore_rto_ms": int(os.environ["BAKATA_DRILL_RTO_MS"]),
        "observed_isolated_snapshot_duration_ms": int(os.environ["BAKATA_DRILL_SNAPSHOT_MS"]),
        "observed_synthetic_data_loss_ms": int(os.environ["BAKATA_DRILL_RPO_OBSERVED_MS"]),
        "synthetic_last_write_to_snapshot_start_ms": int(
            os.environ["BAKATA_DRILL_WRITE_TO_SNAPSHOT_MS"]
        ),
        "interpretation": (
            "Latest synthetic DB/file mutations were present after restore; zero observed "
            "fixture loss in this drill. These are observations, not a live-service RTO/RPO "
            "or a service-level objective."
        ),
        "theoretical_rto_target_ms": None,
        "theoretical_rpo_target_ms": None,
    },
    "resources": {
        "source_project": os.environ["BAKATA_DRILL_SOURCE_PROJECT"],
        "restore_project": os.environ["BAKATA_DRILL_TARGET_PROJECT"],
        "cleanup": "PASS",
    },
    "scope_limit": (
        "No active QA candidate, WordPress instance, real order/customer database, "
        "production, Dev, DNS, host TLS/Basic Auth or commerce workflow was modified."
    ),
}
destination.parent.mkdir(parents=True, exist_ok=True)
destination.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(f"QA restore evidence: {destination}")
print(f"QA restore evidence SHA-256: {hashlib.sha256(destination.read_bytes()).hexdigest()}")
PY
fi
