#!/usr/bin/env bash
# BBA-only, fail-closed QA plugin deploy/rollback wrapper. Run as root.
set -Eeuo pipefail
umask 077

readonly QA_HOST='ip-172-26-4-126'
readonly QA_URL='https://qa.bakata.store/wp-admin/'
readonly AWS_ACCOUNT='765761474007'
readonly BBA_DATA_BUCKET='bakata-bba-qa-data-765761474007-us-east-1'
readonly WP_CONTAINER='bakata-lightsail-qa-wordpress-1'
readonly DB_CONTAINER='bakata-lightsail-qa-db-1'
readonly WP_IMAGE='wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5'
readonly WP_VOLUME='bakata-lightsail-qa_wp_data'
readonly PLUGIN_SLUG='bakata-agent-dashboard'
readonly REPORT_OPTION='bakata_bba_latest_report_v1'
readonly REVIEW_OPTION='bakata_bba_latest_review_v1'
readonly HISTORY_OPTION='bakata_bba_report_history_v1'
readonly RELEASE_ROOT='/opt/bakata-qa/bba/releases'
readonly BACKUP_ROOT='/var/backups/bba-qa'
readonly LOCK_FILE='/run/lock/bba-qa-deploy.lock'
readonly TARGET_CONTAINER_PLUGIN="/var/www/html/wp-content/plugins/${PLUGIN_SLUG}"

WORK_DIR=
BACKUP_DIR=
BACKUP_ID=
PLUGIN_PARENT=
MUTATED=0

usage() {
  cat <<'EOF'
Usage:
  bba-qa-deploy.sh deploy <plugin.tar.gz> <archive-sha256> [synthetic-report.json]
  bba-qa-deploy.sh import-s3 <run-id> <result-version-id>
  bba-qa-deploy.sh rollback <backup-id>
  bba-qa-deploy.sh status

Only the BBA dashboard plugin and its two option records are changed. The
candidate checkout, BQI files, WordPress core, WooCommerce and other plugins
are not deployment targets. `import-s3` reads one immutable result version
from the existing BBA QA bucket; it never accepts an arbitrary bucket or key.
EOF
}

fail() {
  printf 'BBA QA wrapper blocked: %s\n' "$1" >&2
  exit 1
}

require_root() {
  [[ "${EUID}" -eq 0 ]] || fail 'must run as root'
}

make_work_dir() {
  WORK_DIR=$(mktemp -d /run/lock/bba-qa-wrapper.XXXXXX)
  chmod 0700 "$WORK_DIR"
}

cleanup() {
  [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]] || return 0
  [[ "$WORK_DIR" == /run/lock/bba-qa-wrapper.* ]] || return 1
  rm -rf -- "$WORK_DIR"
  if command -v docker >/dev/null 2>&1; then
    docker exec "$WP_CONTAINER" rm -rf \
      "/tmp/bba-plugin-stage-$$" "/tmp/bba-qa-helpers-$$" \
      "/tmp/bba-report-validator-$$.php" \
      "/tmp/bba-state-export-$$.php" "/tmp/bba-state-restore-$$.php" \
      "/tmp/bba-plugin-apply-$$.php" "/tmp/bba-plugin-postflight-$$.php" \
      >/dev/null 2>&1 || true
  fi
}

check_preflight() {
  local image state volume db_health site_host http_status
  [[ "$(hostname -s)" == "$QA_HOST" ]] || fail 'hostname is not the authorized QA host'
  command -v docker >/dev/null || fail 'docker is unavailable'
  command -v python3 >/dev/null || fail 'python3 is unavailable'
  command -v curl >/dev/null || fail 'curl is unavailable'
  command -v flock >/dev/null || fail 'flock is unavailable'
  [[ -d /opt/bakata-qa/candidate/.git ]] || fail 'QA candidate checkout is missing'
  docker inspect "$WP_CONTAINER" >/dev/null 2>&1 || fail 'QA WordPress container is missing'
  docker inspect "$DB_CONTAINER" >/dev/null 2>&1 || fail 'QA database container is missing'

  image=$(docker inspect --format '{{.Config.Image}}' "$WP_CONTAINER")
  state=$(docker inspect --format '{{.State.Status}}' "$WP_CONTAINER")
  volume=$(docker inspect "$WP_CONTAINER" | python3 -c '
import json,sys
mounts=json.load(sys.stdin)[0]["Mounts"]
found=[m.get("Name", "") for m in mounts if m.get("Destination")=="/var/www/html"]
print(found[0] if len(found)==1 else "")
')
  db_health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$DB_CONTAINER")
  [[ "$image" == "$WP_IMAGE" ]] || fail 'WordPress image digest differs from the reviewed QA image'
  [[ "$state" == 'running' ]] || fail 'WordPress container is not running'
  [[ "$volume" == "$WP_VOLUME" ]] || fail 'WordPress data volume differs from the reviewed QA volume'
  [[ "$db_health" == 'healthy' ]] || fail 'QA database is not healthy'

  site_host=$(docker exec "$WP_CONTAINER" php -d display_errors=0 -r '
error_reporting(0);
require "/var/www/html/wp-load.php";
echo wp_parse_url(home_url(), PHP_URL_HOST);
' 2>/dev/null) || fail 'WordPress QA identity could not be verified'
  [[ "$site_host" == 'qa.bakata.store' ]] || fail 'WordPress home URL is not QA'

  http_status=$(curl --connect-timeout 5 --max-time 15 --silent --show-error \
    --output /dev/null --write-out '%{http_code}' "$QA_URL") || fail 'QA Basic Auth preflight request failed'
  [[ "$http_status" == '401' || "$http_status" == '403' ]] \
    || fail 'QA Basic Auth no longer returns an authentication challenge'
}

candidate_snapshot() {
  local commit dirty_count
  commit=$(git -C /opt/bakata-qa/candidate rev-parse HEAD 2>/dev/null) \
    || fail 'QA candidate commit could not be recorded'
  dirty_count=$(git -C /opt/bakata-qa/candidate status --porcelain 2>/dev/null | wc -l)
  printf '%s %s\n' "$commit" "$dirty_count"
}

validate_archive() {
  local archive=$1 expected_sha=$2
  [[ "$expected_sha" =~ ^[0-9a-f]{64}$ ]] || fail 'archive SHA-256 must be lowercase hex'
  [[ -f "$archive" && ! -L "$archive" ]] || fail 'plugin archive must be a regular non-symlink file'
  [[ "$(sha256sum "$archive" | awk '{print $1}')" == "$expected_sha" ]] \
    || fail 'plugin archive SHA-256 mismatch'
  python3 - "$archive" "$PLUGIN_SLUG" <<'PY'
import pathlib, sys, tarfile
archive, slug = sys.argv[1:]
seen = set()
with tarfile.open(archive, "r:gz") as bundle:
    members = bundle.getmembers()
    if not members or len(members) > 64:
        raise SystemExit("invalid archive member count")
    total = 0
    for member in members:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != slug:
            raise SystemExit("unsafe archive path")
        if member.name in seen or not (member.isfile() or member.isdir()):
            raise SystemExit("duplicate or unsupported archive member")
        seen.add(member.name)
        total += max(member.size, 0)
        if total > 2 * 1024 * 1024:
            raise SystemExit("archive is larger than the plugin limit")
    if f"{slug}/{slug}.php" not in seen or f"{slug}/includes/Dashboard.php" not in seen:
        raise SystemExit("required dashboard files are missing")
PY
}

write_validator() {
  cat > "$WORK_DIR/validate-report.php" <<'PHP'
<?php
declare(strict_types=1);
require_once $argv[1] . '/includes/Dashboard.php';
$raw = stream_get_contents(STDIN);
$report = \Bakata\AgentDashboard\Dashboard::validateReport($raw);
if (!is_array($report)) {
    fwrite(STDERR, "invalid-bba-report\n");
    exit(65);
}
echo json_encode([
    'run_id' => $report['run_id'],
    'input_digest' => $report['input_digest'],
    'status' => $report['status'],
    'completed_agent_count' => $report['completed_agent_count'],
    'request_count' => $report['usage']['request_count'],
    'mode' => $report['mode'],
], JSON_THROW_ON_ERROR);
PHP
}

copy_stage_to_container() {
  local stage=$1 container_stage="/tmp/bba-plugin-stage-$$"
  docker cp "$stage/$PLUGIN_SLUG" "$WP_CONTAINER:$container_stage" >/dev/null
  docker exec "$WP_CONTAINER" sh -ec \
    "find '$container_stage' -type f -name '*.php' -exec php -l {} +"
  docker exec "$WP_CONTAINER" rm -rf "$container_stage" >/dev/null 2>&1 || true
}

validate_report_in_container() {
  local stage=$1 report=$2 container_stage="/tmp/bba-plugin-stage-$$"
  local container_validator="/tmp/bba-report-validator-$$.php"
  docker cp "$stage/$PLUGIN_SLUG" "$WP_CONTAINER:$container_stage" >/dev/null
  docker cp "$WORK_DIR/validate-report.php" "$WP_CONTAINER:$container_validator" >/dev/null
  docker exec -i "$WP_CONTAINER" php "$container_validator" "$container_stage" \
    < "$report" 2>/dev/null > "$WORK_DIR/validated-report.json" \
    || fail 'synthetic report was rejected by the dashboard contract'
  python3 - "$WORK_DIR/validated-report.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as source:
    report=json.load(source)
assert report["mode"] == "synthetic"
assert report["completed_agent_count"] == 12
assert report["status"] == "completed"
PY
  docker exec "$WP_CONTAINER" rm -f "$container_validator" >/dev/null 2>&1 || true
  docker exec "$WP_CONTAINER" rm -rf "$container_stage" >/dev/null 2>&1 || true
}

validate_report_in_live_container() {
  local report=$1 container_validator="/tmp/bba-report-validator-$$.php"
  docker cp "$WORK_DIR/validate-report.php" "$WP_CONTAINER:$container_validator" >/dev/null
  docker exec -i "$WP_CONTAINER" php "$container_validator" \
    "/var/www/html/wp-content/plugins/$PLUGIN_SLUG" \
    < "$report" 2>/dev/null > "$WORK_DIR/validated-report.json" \
    || fail 'S3 synthetic report was rejected by the dashboard contract'
  python3 - "$WORK_DIR/validated-report.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as source:
    report=json.load(source)
assert report["mode"] == "synthetic"
assert report["completed_agent_count"] == 12
assert report["status"] == "completed"
PY
  docker exec "$WP_CONTAINER" rm -f "$container_validator" >/dev/null 2>&1 || true
}

write_apply_report_script() {
  cat > "$WORK_DIR/apply-report.php" <<'PHP'
<?php
declare(strict_types=1);
error_reporting(0);
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';
require_once '/var/www/html/wp-content/plugins/bakata-agent-dashboard/includes/Dashboard.php';
$plugin = 'bakata-agent-dashboard/bakata-agent-dashboard.php';
if (!is_plugin_active($plugin)) {
    fwrite(STDERR, "bba-dashboard-plugin-not-active\n");
    exit(65);
}
$report = \Bakata\AgentDashboard\Dashboard::validateReport(stream_get_contents(STDIN));
if (!is_array($report) || $report['status'] !== 'completed'
    || $report['completed_agent_count'] !== 12
    || !\Bakata\AgentDashboard\Dashboard::storeReport($report)) {
    fwrite(STDERR, "bba-report-import-rejected\n");
    exit(65);
}
echo json_encode([
    'run_id' => $report['run_id'],
    'input_digest' => $report['input_digest'],
    'review_state' => get_option('bakata_bba_latest_review_v1')['state'] ?? null,
    'imported' => true,
], JSON_THROW_ON_ERROR);
PHP
}

write_state_exporter() {
  cat > "$WORK_DIR/export-state.php" <<'PHP'
<?php
declare(strict_types=1);
error_reporting(0);
require '/var/www/html/wp-load.php';
$plugin = 'bakata-agent-dashboard/bakata-agent-dashboard.php';
$missing = new stdClass();
$state = [
    'schema' => 'bakata-bba-qa-state-v1',
    'plugin_active' => in_array($plugin, get_option('active_plugins', []), true),
    'options' => [],
];
foreach ([
    'bakata_bba_latest_report_v1',
    'bakata_bba_latest_review_v1',
    'bakata_bba_report_history_v1',
] as $name) {
    $value = get_option($name, $missing);
    $state['options'][$name] = [
        'exists' => $value !== $missing,
        'value' => $value === $missing ? null : $value,
    ];
}
echo json_encode($state, JSON_THROW_ON_ERROR | JSON_INVALID_UTF8_SUBSTITUTE);
PHP
}

write_state_restorer() {
  cat > "$WORK_DIR/restore-state.php" <<'PHP'
<?php
declare(strict_types=1);
error_reporting(0);
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';
$state = json_decode(stream_get_contents(STDIN), true, 24, JSON_THROW_ON_ERROR);
if (($state['schema'] ?? null) !== 'bakata-bba-qa-state-v1'
    || !is_bool($state['plugin_active'] ?? null)
    || !is_array($state['options'] ?? null)) {
    fwrite(STDERR, "invalid-bba-backup-state\n");
    exit(65);
}
foreach ([
    'bakata_bba_latest_report_v1',
    'bakata_bba_latest_review_v1',
    'bakata_bba_report_history_v1',
] as $name) {
    $saved = $state['options'][$name] ?? null;
    if (!is_array($saved) || !is_bool($saved['exists'] ?? null)) {
        fwrite(STDERR, "incomplete-bba-backup-state\n");
        exit(65);
    }
    if ($saved['exists']) {
        update_option($name, $saved['value'], false);
    } else {
        delete_option($name);
    }
}
$plugin = 'bakata-agent-dashboard/bakata-agent-dashboard.php';
$active = is_plugin_active($plugin);
if ($state['plugin_active'] && !$active) {
    $result = activate_plugin($plugin, '', false, true);
    if (is_wp_error($result)) {
        fwrite(STDERR, "bba-plugin-restore-activation-failed\n");
        exit(70);
    }
} elseif (!$state['plugin_active'] && $active) {
    deactivate_plugins($plugin, true);
}
echo "bba-state-restored\n";
PHP
}

write_apply_script() {
  cat > "$WORK_DIR/apply-plugin.php" <<'PHP'
<?php
declare(strict_types=1);
error_reporting(0);
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';
require_once '/var/www/html/wp-content/plugins/bakata-agent-dashboard/includes/Dashboard.php';
$plugin = 'bakata-agent-dashboard/bakata-agent-dashboard.php';
$raw = stream_get_contents(STDIN);
$report = null;
if ($raw !== '') {
    $report = \Bakata\AgentDashboard\Dashboard::validateReport($raw);
    if (!is_array($report)) {
        fwrite(STDERR, "invalid-bba-report\n");
        exit(65);
    }
}
if (!is_plugin_active($plugin)) {
    $result = activate_plugin($plugin, '', false, true);
    if (is_wp_error($result)) {
        fwrite(STDERR, "bba-plugin-activation-failed\n");
        exit(70);
    }
}
if (is_array($report)
    && !\Bakata\AgentDashboard\Dashboard::storeReport($report)) {
    fwrite(STDERR, "bba-report-storage-failed\n");
    exit(70);
}
if (is_array($report)) {
    echo json_encode([
        'run_id' => $report['run_id'],
        'input_digest' => $report['input_digest'],
        'review_state' => get_option('bakata_bba_latest_review_v1')['state'] ?? null,
        'imported' => true,
    ], JSON_THROW_ON_ERROR);
} else {
    echo '{"imported":false,"plugin_active":true}';
}
PHP
}

write_postflight() {
  cat > "$WORK_DIR/postflight.php" <<'PHP'
<?php
declare(strict_types=1);
error_reporting(0);
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';
require_once ABSPATH . 'wp-admin/includes/template.php';
require_once '/var/www/html/wp-content/plugins/bakata-agent-dashboard/includes/Dashboard.php';
$expected = trim(stream_get_contents(STDIN));
$expectedRun = '';
$expectedDigest = '';
if ($expected !== '') {
    [$expectedRun, $expectedDigest] = array_pad(explode(' ', $expected, 2), 2, '');
}
$plugin = 'bakata-agent-dashboard/bakata-agent-dashboard.php';
if (!is_plugin_active($plugin) || !class_exists(\Bakata\AgentDashboard\Dashboard::class)) {
    fwrite(STDERR, "bba-plugin-not-active\n");
    exit(70);
}
$report = get_option('bakata_bba_latest_report_v1', null);
$review = get_option('bakata_bba_latest_review_v1', null);
$history = \Bakata\AgentDashboard\Dashboard::reportHistory();
if ($expectedRun !== '') {
    if (!is_array($report) || $report['run_id'] !== $expectedRun
        || $report['input_digest'] !== $expectedDigest
        || !is_array($review) || ($review['state'] ?? null) !== 'pending') {
        fwrite(STDERR, "bba-report-or-review-postflight-failed\n");
        exit(70);
    }
    $historyEntry = $history[$expectedRun] ?? null;
    if (!is_array($historyEntry)
        || !is_array($historyEntry['report'] ?? null)
        || ($historyEntry['review']['state'] ?? null) !== 'pending') {
        fwrite(STDERR, "bba-report-history-postflight-failed\n");
        exit(70);
    }
    if (\Bakata\AgentDashboard\Dashboard::validateReport(
        wp_json_encode($report, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES)
    ) === null) {
        fwrite(STDERR, "stored-bba-report-contract-failed\n");
        exit(70);
    }
}
$wooCount = null;
if (function_exists('wc_get_products')) {
    $ids = wc_get_products([
        'limit' => 20,
        'status' => ['publish', 'draft'],
        'return' => 'ids',
    ]);
    if (!is_array($ids)) {
        fwrite(STDERR, "woocommerce-read-only-crud-failed\n");
        exit(70);
    }
    $wooCount = count($ids);
}
$adminId = 0;
foreach (get_users(['number' => 20, 'fields' => 'ID']) as $userId) {
    if (user_can((int) $userId, 'manage_options')) {
        $adminId = (int) $userId;
        break;
    }
}
if ($adminId < 1 || $wooCount === null) {
    fwrite(STDERR, "bba-admin-or-woocommerce-integration-unavailable\n");
    exit(70);
}
wp_set_current_user($adminId);
do_action('admin_menu');
ob_start();
(new \Bakata\AgentDashboard\Dashboard())->render();
$html = (string) ob_get_clean();
if (!str_contains($html, 'Bakatá Agents')
    || !str_contains($html, 'Historial de informes y decisiones humanas')
    || ($expectedRun !== '' && !str_contains($html, $expectedRun))
    || !str_contains($html, 'WooCommerce QA')) {
    fwrite(STDERR, "bba-dashboard-render-check-failed\n");
    exit(70);
}
echo json_encode([
    'plugin_active' => true,
    'admin_menu_hooked' => (bool) has_action('admin_menu'),
    'dashboard_rendered_for_capable_user' => true,
    'report_run_id' => is_array($report) ? ($report['run_id'] ?? null) : null,
    'review_state' => is_array($review) ? ($review['state'] ?? null) : null,
    'history_count' => count($history),
    'pending_report_count' => count(array_filter(
        $history,
        static fn (array $entry): bool => ($entry['review']['state'] ?? null) === 'pending'
    )),
    'woo_crud_read_only_sample_count' => $wooCount,
], JSON_THROW_ON_ERROR);
PHP
}

lint_php_helpers() {
  local helper_dir="/tmp/bba-qa-helpers-$$" file
  docker exec "$WP_CONTAINER" mkdir -m 0700 "$helper_dir"
  for file in "$WORK_DIR"/*.php; do
    docker cp "$file" "$WP_CONTAINER:$helper_dir/$(basename "$file")" >/dev/null
  done
  docker exec "$WP_CONTAINER" sh -ec \
    "find '$helper_dir' -maxdepth 1 -type f -name '*.php' -exec php -l {} +"
  docker exec "$WP_CONTAINER" rm -rf "$helper_dir" >/dev/null 2>&1 || true
}

state_export() {
  write_state_exporter
  local container_script="/tmp/bba-state-export-$$.php"
  docker cp "$WORK_DIR/export-state.php" "$WP_CONTAINER:$container_script" >/dev/null
  docker exec "$WP_CONTAINER" php "$container_script" 2>/dev/null > "$1"
  docker exec "$WP_CONTAINER" rm -f "$container_script" >/dev/null 2>&1 || true
  python3 - "$1" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as source:
    state=json.load(source)
if __import__("os").path.getsize(sys.argv[1]) > 6291456:
    raise SystemExit("BBA option backup exceeds its size limit")
assert state["schema"] == "bakata-bba-qa-state-v1"
assert set(state["options"]) == {
    "bakata_bba_latest_report_v1",
    "bakata_bba_latest_review_v1",
    "bakata_bba_report_history_v1",
}
PY
  chmod 0600 "$1"
}

state_restore() {
  local state_file=$1 container_script="/tmp/bba-state-restore-$$.php"
  write_state_restorer
  docker cp "$WORK_DIR/restore-state.php" "$WP_CONTAINER:$container_script" >/dev/null
  docker exec -i "$WP_CONTAINER" php "$container_script" \
    < "$state_file" 2>/dev/null
  docker exec "$WP_CONTAINER" rm -f "$container_script" >/dev/null 2>&1 || true
}

restore_snapshot() {
  local backup=$1 plugin_was_present failed_path restore_stage plugin_sha
  [[ -d "$backup" && -f "$backup/state.json" ]] || return 1
  python3 - "$backup" "$BACKUP_ID" <<'PY' || return 1
import hashlib, json, pathlib, sys
root=pathlib.Path(sys.argv[1])
with (root/"manifest.json").open(encoding="utf-8") as source:
    m=json.load(source)
def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda:source.read(1024*1024),b""):
            h.update(block)
    return h.hexdigest()
assert m.get("schema")=="bakata-bba-qa-deploy-v1" and m.get("backup_id")==sys.argv[2]
assert sha(root/"state.json")==m.get("state_sha256")
assert sha(root/"plugin-release.tar.gz")==m.get("archive_sha256")
if m.get("plugin_was_present"):
    assert sha(root/"plugin-before.tar.gz")==m.get("plugin_before_sha256")
PY
  plugin_was_present=$(cat "$backup/plugin-was-present")
  [[ "$plugin_was_present" == 'yes' || "$plugin_was_present" == 'no' ]] || return 1
  failed_path="${PLUGIN_PARENT}/.bba-failed-${BACKUP_ID}"

  if [[ "$plugin_was_present" == 'no' ]]; then
    # Deactivate while the installed plugin file still exists; only then move
    # the newly deployed directory out of WordPress' plugin search path.
    state_restore "$backup/state.json" >/dev/null || return 1
    if [[ -e "$PLUGIN_PARENT/$PLUGIN_SLUG" ]]; then
      [[ ! -e "$failed_path" ]] || return 1
      mv -- "$PLUGIN_PARENT/$PLUGIN_SLUG" "$failed_path" || return 1
    fi
  else
    if [[ -e "$PLUGIN_PARENT/$PLUGIN_SLUG" ]]; then
      [[ ! -e "$failed_path" ]] || return 1
      mv -- "$PLUGIN_PARENT/$PLUGIN_SLUG" "$failed_path" || return 1
    fi
    [[ -f "$backup/plugin-before.tar.gz" ]] || return 1
    plugin_sha=$(sha256sum "$backup/plugin-before.tar.gz" | awk '{print $1}')
    validate_archive "$backup/plugin-before.tar.gz" "$plugin_sha" || return 1
    restore_stage="${PLUGIN_PARENT}/.bba-restore-${BACKUP_ID}"
    [[ ! -e "$restore_stage" ]] || return 1
    mkdir -m 0755 "$restore_stage" || return 1
    tar --no-same-owner --no-same-permissions -xzf \
      "$backup/plugin-before.tar.gz" -C "$restore_stage" || return 1
    [[ -f "$restore_stage/$PLUGIN_SLUG/${PLUGIN_SLUG}.php" ]] || return 1
    mv -- "$restore_stage/$PLUGIN_SLUG" "$PLUGIN_PARENT/$PLUGIN_SLUG" || return 1
    rmdir "$restore_stage" || return 1
    docker exec "$WP_CONTAINER" chown -R www-data:www-data \
      "$TARGET_CONTAINER_PLUGIN" >/dev/null
    state_restore "$backup/state.json" >/dev/null || return 1
  fi
  if [[ -e "$PLUGIN_PARENT/.bba-old-${BACKUP_ID}" ]]; then
    mv -- "$PLUGIN_PARENT/.bba-old-${BACKUP_ID}" \
      "$backup/plugin-old-live-copy-rollback" || return 1
  fi
  if [[ -e "$PLUGIN_PARENT/.bba-stage-${BACKUP_ID}" ]]; then
    rm -rf -- "$PLUGIN_PARENT/.bba-stage-${BACKUP_ID}" || return 1
  fi
}

on_exit() {
  local status=$?
  trap - EXIT
  if [[ "$status" -ne 0 && "$MUTATED" -eq 1 ]]; then
    if restore_snapshot "$BACKUP_DIR"; then
      printf 'BBA QA rollback completed from %s\n' "$BACKUP_ID" >&2
    else
      printf 'BBA QA automatic rollback failed; preserve %s for recovery\n' \
        "$BACKUP_DIR" >&2
      status=70
    fi
  fi
  cleanup
  exit "$status"
}

deploy() {
  local archive=$1 expected_sha=$2 report=${3:-} release_dir release_archive
  local volume_mount candidate_info report_meta plugin_was_present state_sha plugin_before_sha
  validate_archive "$archive" "$expected_sha"
  check_preflight

  if [[ -n "$report" ]]; then
    [[ -f "$report" && ! -L "$report" ]] || fail 'report must be a regular non-symlink file'
    [[ "$(wc -c < "$report")" -le 131072 ]] || fail 'report exceeds the 128 KiB limit'
  fi
  make_work_dir
  trap on_exit EXIT
  mkdir -m 0755 "$WORK_DIR/extracted"
  tar --no-same-owner --no-same-permissions -xzf "$archive" -C "$WORK_DIR/extracted"
  [[ -f "$WORK_DIR/extracted/$PLUGIN_SLUG/${PLUGIN_SLUG}.php" ]] \
    || fail 'dashboard entry point missing after extraction'
  write_validator
  write_state_exporter
  write_state_restorer
  write_apply_script
  write_postflight
  lint_php_helpers
  copy_stage_to_container "$WORK_DIR/extracted"

  if [[ -n "$report" ]]; then
    cp -- "$report" "$WORK_DIR/report.json"
    chmod 0600 "$WORK_DIR/report.json"
    validate_report_in_container "$WORK_DIR/extracted" "$WORK_DIR/report.json"
    report_meta=$(cat "$WORK_DIR/validated-report.json")
  else
    report_meta='{"mode":"not-imported"}'
  fi

  exec 9>"$LOCK_FILE"
  flock -n 9 || fail 'another BBA QA deploy or rollback owns the lock'
  check_preflight

  BACKUP_ID="bba-qa-$(date -u +%Y%m%dT%H%M%SZ)-${expected_sha:0:12}"
  BACKUP_DIR="${BACKUP_ROOT}/${BACKUP_ID}"
  [[ ! -e "$BACKUP_DIR" ]] || fail 'backup id already exists'
  install -d -o root -g root -m 0700 "$BACKUP_ROOT" "$BACKUP_DIR"
  cp -- "$archive" "$BACKUP_DIR/plugin-release.tar.gz"
  chmod 0600 "$BACKUP_DIR/plugin-release.tar.gz"
  [[ "$(sha256sum "$BACKUP_DIR/plugin-release.tar.gz" | awk '{print $1}')" == "$expected_sha" ]] \
    || fail 'private backup copy checksum mismatch'
  if [[ -n "$report" ]]; then
    cp -- "$WORK_DIR/report.json" "$BACKUP_DIR/report.json"
    chmod 0600 "$BACKUP_DIR/report.json"
  fi

  volume_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$WP_VOLUME")
  [[ "$volume_mount" == /var/lib/docker/volumes/*/_data ]] \
    || fail 'unexpected QA WordPress volume mountpoint'
  PLUGIN_PARENT="${volume_mount}/wp-content/plugins"
  [[ -d "$PLUGIN_PARENT" ]] || fail 'QA WordPress plugins directory is missing'
  if [[ -d "$PLUGIN_PARENT/$PLUGIN_SLUG" ]]; then
    plugin_was_present=yes
    printf 'yes\n' > "$BACKUP_DIR/plugin-was-present"
    tar --numeric-owner -czf "$BACKUP_DIR/plugin-before.tar.gz" \
      -C "$PLUGIN_PARENT" "$PLUGIN_SLUG"
    chmod 0600 "$BACKUP_DIR/plugin-before.tar.gz"
  else
    plugin_was_present=no
    printf 'no\n' > "$BACKUP_DIR/plugin-was-present"
    chmod 0600 "$BACKUP_DIR/plugin-was-present"
  fi
  state_export "$BACKUP_DIR/state.json"
  state_sha=$(sha256sum "$BACKUP_DIR/state.json" | awk '{print $1}')
  plugin_before_sha=null
  if [[ "$plugin_was_present" == 'yes' ]]; then
    plugin_before_sha="\"$(sha256sum "$BACKUP_DIR/plugin-before.tar.gz" | awk '{print $1}')\""
  fi
  candidate_info=$(candidate_snapshot)
  release_dir="${RELEASE_ROOT}/${expected_sha}"
  release_archive="${release_dir}/plugin.tar.gz"
  install -d -o root -g root -m 0755 "$release_dir"
  install -o root -g root -m 0644 "$archive" "$release_archive"
  [[ "$(sha256sum "$release_archive" | awk '{print $1}')" == "$expected_sha" ]] \
    || fail 'immutable release archive checksum mismatch'
  printf '%s\n' "$report_meta" > "$BACKUP_DIR/report-validation.json"
  chmod 0600 "$BACKUP_DIR/report-validation.json"
  printf '{"schema":"bakata-bba-qa-deploy-v1","backup_id":"%s","archive_sha256":"%s","state_sha256":"%s","plugin_before_sha256":%s,"qa_candidate_commit":"%s","qa_candidate_dirty_entries":%s,"plugin_was_present":%s,"report_imported":%s}\n' \
    "$BACKUP_ID" "$expected_sha" "$state_sha" "$plugin_before_sha" \
    "${candidate_info%% *}" "${candidate_info##* }" \
    "$([[ "$plugin_was_present" == 'yes' ]] && echo true || echo false)" \
    "$([[ -n "$report" ]] && echo true || echo false)" \
    > "$BACKUP_DIR/manifest.json"
  chmod 0600 "$BACKUP_DIR/manifest.json"

  MUTATED=1
  local stage="$PLUGIN_PARENT/.bba-stage-${BACKUP_ID}"
  [[ ! -e "$stage" ]] || fail 'staging path already exists'
  mkdir -m 0755 "$stage"
  tar --no-same-owner --no-same-permissions -xzf "$release_archive" -C "$stage"
  [[ -f "$stage/$PLUGIN_SLUG/${PLUGIN_SLUG}.php" ]] || fail 'staged plugin is incomplete'
  docker exec "$WP_CONTAINER" chown -R www-data:www-data \
    "/var/www/html/wp-content/plugins/.bba-stage-${BACKUP_ID}" >/dev/null
  if [[ -e "$PLUGIN_PARENT/$PLUGIN_SLUG" ]]; then
    mv -- "$PLUGIN_PARENT/$PLUGIN_SLUG" "$PLUGIN_PARENT/.bba-old-${BACKUP_ID}"
  fi
  mv -- "$stage/$PLUGIN_SLUG" "$PLUGIN_PARENT/$PLUGIN_SLUG"
  rmdir "$stage"

  local apply_script="/tmp/bba-plugin-apply-$$.php"
  docker cp "$WORK_DIR/apply-plugin.php" "$WP_CONTAINER:$apply_script" >/dev/null
  if [[ -n "$report" ]]; then
    docker exec -i "$WP_CONTAINER" php "$apply_script" \
      < "$WORK_DIR/report.json" 2>/dev/null > "$WORK_DIR/apply-result.json" \
      || fail 'plugin activation or synthetic report import failed'
  else
    docker exec "$WP_CONTAINER" php "$apply_script" \
      </dev/null 2>/dev/null > "$WORK_DIR/apply-result.json" \
      || fail 'plugin activation failed'
  fi
  docker exec "$WP_CONTAINER" rm -f "$apply_script" >/dev/null 2>&1 || true

  local postflight_script="/tmp/bba-plugin-postflight-$$.php"
  docker cp "$WORK_DIR/postflight.php" "$WP_CONTAINER:$postflight_script" >/dev/null
  if [[ -n "$report" ]]; then
    python3 - "$WORK_DIR/validated-report.json" > "$WORK_DIR/expected-report.txt" <<'PY'
import json,sys
report=json.load(open(sys.argv[1],encoding="utf-8"))
print(report["run_id"],report["input_digest"])
PY
    docker exec -i "$WP_CONTAINER" php "$postflight_script" \
      < "$WORK_DIR/expected-report.txt" 2>/dev/null > "$WORK_DIR/postflight.json" \
      || fail 'WordPress/plugin/WooCommerce postflight failed'
  else
    docker exec "$WP_CONTAINER" php "$postflight_script" \
      </dev/null 2>/dev/null > "$WORK_DIR/postflight.json" \
      || fail 'WordPress/plugin/WooCommerce postflight failed'
  fi
  docker exec "$WP_CONTAINER" rm -f "$postflight_script" >/dev/null 2>&1 || true
  check_preflight

  docker exec "$WP_CONTAINER" rm -rf \
    "/var/www/html/wp-content/plugins/.bba-stage-${BACKUP_ID}" \
    >/dev/null 2>&1 || true
  if [[ -e "$PLUGIN_PARENT/.bba-old-${BACKUP_ID}" ]]; then
    mv -- "$PLUGIN_PARENT/.bba-old-${BACKUP_ID}" \
      "$BACKUP_DIR/plugin-old-live-copy"
  fi
  chmod 0600 "$BACKUP_DIR/state.json"
  MUTATED=0
  printf 'BBA_QA_DEPLOY_OK backup_id=%s archive_sha256=%s\n' "$BACKUP_ID" "$expected_sha"
  cat "$WORK_DIR/postflight.json"
  printf '\n'
}

import_s3_result() {
  local run_id=$1 version_id=$2 object_key source_input_digest
  local volume_mount plugin_sha report_sha dashboard_sha candidate_info state_sha
  [[ "$run_id" =~ ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$ ]] \
    || fail 'invalid BBA run ID'
  [[ "$version_id" =~ ^[[:graph:]]{1,1024}$ && "$version_id" != 'null' ]] \
    || fail 'invalid S3 object version ID'
  object_key="runs/qa/${run_id}/result.json"
  check_preflight
  python3 -c 'import boto3' >/dev/null 2>&1 \
    || fail 'boto3 is unavailable on the authorized QA host'
  make_work_dir
  trap on_exit EXIT
  exec 9>"$LOCK_FILE"
  flock -n 9 || fail 'another BBA QA deploy, import or rollback owns the lock'
  check_preflight

  source_input_digest=$(python3 - "$BBA_DATA_BUCKET" "$object_key" "$version_id" \
    "$WORK_DIR/report.json" "$AWS_ACCOUNT" 2>/dev/null <<'PY'
import os
import sys

import boto3

bucket, key, version_id, destination, expected_owner = sys.argv[1:]
max_bytes = 131072
session = boto3.Session(region_name="us-east-1")
identity = session.client("sts").get_caller_identity()
caller_arn = identity.get("Arn")
expected_arn_prefix = (
    f"arn:aws:sts::{expected_owner}:assumed-role/BakataQaSSMRole/"
)
if (identity.get("Account") != expected_owner
        or not isinstance(caller_arn, str)
        or not caller_arn.startswith(expected_arn_prefix)):
    raise SystemExit("AWS identity is outside the authorized QA role")

request = {
    "Bucket": bucket,
    "Key": key,
    "VersionId": version_id,
    "ExpectedBucketOwner": expected_owner,
}
s3 = session.client("s3")

def validate_export(metadata):
    if not isinstance(metadata, dict) or metadata.get("VersionId") != version_id:
        raise SystemExit("S3 result version does not match the requested version")
    size = metadata.get("ContentLength")
    if type(size) is not int or not 1 <= size <= max_bytes:
        raise SystemExit("S3 result size is outside the dashboard limit")
    if (metadata.get("ContentType") != "application/json"
            or metadata.get("ServerSideEncryption") != "AES256"):
        raise SystemExit("S3 result does not match the BBA export contract")
    custom = metadata.get("Metadata")
    if (not isinstance(custom, dict)
            or custom.get("result-schema") != "bakata-bba-run-result-v1"):
        raise SystemExit("S3 object is not a BBA run-result export")
    digest = custom.get("input-sha256")
    if (not isinstance(digest, str) or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)):
        raise SystemExit("S3 result has no valid input digest metadata")
    return size, digest

head_size, source_digest = validate_export(s3.head_object(**request))
download = s3.get_object(**request)
body = download.get("Body")
if body is None or not hasattr(body, "read"):
    raise SystemExit("S3 result body is unavailable")
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
descriptor = -1
total = 0
try:
    get_size, get_digest = validate_export(download)
    if get_size != head_size or get_digest != source_digest:
        raise SystemExit("S3 result metadata changed between HEAD and GET")
    descriptor = os.open(destination, flags, 0o600)
    with os.fdopen(descriptor, "wb") as target:
        descriptor = -1
        while True:
            chunk = body.read(min(16384, max_bytes + 1 - total))
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                raise SystemExit("S3 result body is not binary")
            total += len(chunk)
            if total > max_bytes:
                raise SystemExit("S3 result body exceeds the 128 KiB limit")
            target.write(chunk)
finally:
    if descriptor >= 0:
        os.close(descriptor)
    body.close()

if total < 1 or total != get_size:
    raise SystemExit("S3 result body length does not match its metadata")
print(source_digest)
PY
  ) || fail 'QA identity or pinned BBA S3 result could not be verified and downloaded'
  [[ -f "$WORK_DIR/report.json" && ! -L "$WORK_DIR/report.json" ]] \
    || fail 'S3 result is not a regular file'
  [[ -s "$WORK_DIR/report.json" ]] || fail 'S3 result body is empty'
  [[ "$(wc -c < "$WORK_DIR/report.json")" -le 131072 ]] \
    || fail 'S3 result exceeds the 128 KiB report limit'
  chmod 0600 "$WORK_DIR/report.json"
  python3 - "$WORK_DIR/report.json" "$WORK_DIR/dashboard-import.json" \
    "$run_id" "$object_key" "$version_id" "$source_input_digest" <<'PY'
import json, sys
source, destination, run_id, key, version_id, input_digest = sys.argv[1:]
with open(source, encoding="utf-8") as stream:
    report=json.load(stream)
if (not isinstance(report, dict) or report.get("run_id") != run_id
    or report.get("input_digest") != input_digest):
    raise SystemExit("S3 result run identity or input digest does not match its metadata")
for field, expected in (
    ("s3_export_status", "saved"),
    ("s3_result_ref", key),
    ("s3_result_version_id", version_id),
):
    if field in report and report[field] != expected:
            raise SystemExit("S3 result contains conflicting source metadata")
report["s3_export_status"] = "saved"
report["s3_result_ref"] = key
report["s3_result_version_id"] = version_id
with open(destination, "w", encoding="utf-8", newline="\n") as stream:
    json.dump(report, stream, ensure_ascii=False, sort_keys=True,
              separators=(",", ":"), allow_nan=False)
    stream.write("\n")
if __import__("os").path.getsize(destination) > 131072:
    raise SystemExit("Dashboard import report exceeds the 128 KiB limit")
PY
  chmod 0600 "$WORK_DIR/dashboard-import.json"

  write_validator
  write_state_exporter
  write_state_restorer
  write_apply_report_script
  write_postflight
  lint_php_helpers
  validate_report_in_live_container "$WORK_DIR/dashboard-import.json"
  python3 - "$WORK_DIR/validated-report.json" "$run_id" "$object_key" \
    "$version_id" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as source:
    report=json.load(source)
if (report["run_id"], report.get("s3_result_ref"),
    report.get("s3_result_version_id")) != tuple(sys.argv[2:]):
    raise SystemExit("S3 result provenance does not match the requested version")
PY

  docker exec "$WP_CONTAINER" php -d display_errors=0 -r '
error_reporting(0);
require "/var/www/html/wp-load.php";
require ABSPATH . "wp-admin/includes/plugin.php";
if (!is_plugin_active("bakata-agent-dashboard/bakata-agent-dashboard.php")) {
    exit(65);
}
' 2>/dev/null || fail 'the BBA dashboard must already be active before report-only import'

  volume_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$WP_VOLUME")
  [[ "$volume_mount" == /var/lib/docker/volumes/*/_data ]] \
    || fail 'unexpected QA WordPress volume mountpoint'
  PLUGIN_PARENT="${volume_mount}/wp-content/plugins"
  [[ -d "$PLUGIN_PARENT/$PLUGIN_SLUG" && ! -L "$PLUGIN_PARENT/$PLUGIN_SLUG" ]] \
    || fail 'installed BBA dashboard plugin is unavailable'

  report_sha=$(sha256sum "$WORK_DIR/report.json" | awk '{print $1}')
  dashboard_sha=$(sha256sum "$WORK_DIR/dashboard-import.json" | awk '{print $1}')
  BACKUP_ID="bba-qa-$(date -u +%Y%m%dT%H%M%SZ)-${report_sha:0:12}"
  BACKUP_DIR="${BACKUP_ROOT}/${BACKUP_ID}"
  [[ ! -e "$BACKUP_DIR" ]] || fail 'backup id already exists'
  install -d -o root -g root -m 0700 "$BACKUP_ROOT" "$BACKUP_DIR"
  cp -- "$WORK_DIR/report.json" "$BACKUP_DIR/report.json"
  cp -- "$WORK_DIR/dashboard-import.json" "$BACKUP_DIR/dashboard-import.json"
  chmod 0600 "$BACKUP_DIR/report.json"
  chmod 0600 "$BACKUP_DIR/dashboard-import.json"
  tar --numeric-owner -czf "$BACKUP_DIR/plugin-before.tar.gz" \
    -C "$PLUGIN_PARENT" "$PLUGIN_SLUG"
  cp -- "$BACKUP_DIR/plugin-before.tar.gz" "$BACKUP_DIR/plugin-release.tar.gz"
  chmod 0600 "$BACKUP_DIR/plugin-before.tar.gz" "$BACKUP_DIR/plugin-release.tar.gz"
  plugin_sha=$(sha256sum "$BACKUP_DIR/plugin-release.tar.gz" | awk '{print $1}')
  validate_archive "$BACKUP_DIR/plugin-release.tar.gz" "$plugin_sha"
  validate_archive "$BACKUP_DIR/plugin-before.tar.gz" "$plugin_sha"
  printf 'yes\n' > "$BACKUP_DIR/plugin-was-present"
  chmod 0600 "$BACKUP_DIR/plugin-was-present"
  state_export "$BACKUP_DIR/state.json"
  state_sha=$(sha256sum "$BACKUP_DIR/state.json" | awk '{print $1}')
  candidate_info=$(candidate_snapshot)
  printf '%s\n' "$(cat "$WORK_DIR/validated-report.json")" \
    > "$BACKUP_DIR/report-validation.json"
  chmod 0600 "$BACKUP_DIR/report-validation.json"
  python3 - "$BACKUP_DIR/s3-source.json" "$BBA_DATA_BUCKET" \
    "$object_key" "$version_id" "$source_input_digest" "$report_sha" \
    "$dashboard_sha" <<'PY'
import json, sys
path, bucket, key, version, input_digest, source_digest, import_digest = sys.argv[1:]
with open(path, "w", encoding="utf-8") as target:
    json.dump({
        "bucket": bucket,
        "key": key,
        "version_id": version,
        "input_digest": input_digest,
        "sha256": source_digest,
        "dashboard_import_sha256": import_digest,
    }, target, sort_keys=True, separators=(",", ":"))
    target.write("\n")
PY
  chmod 0600 "$BACKUP_DIR/s3-source.json"
  printf '{"schema":"bakata-bba-qa-deploy-v1","backup_id":"%s","archive_sha256":"%s","state_sha256":"%s","plugin_before_sha256":"%s","qa_candidate_commit":"%s","qa_candidate_dirty_entries":%s,"plugin_was_present":true,"report_imported":true}\n' \
    "$BACKUP_ID" "$plugin_sha" "$state_sha" "$plugin_sha" \
    "${candidate_info%% *}" "${candidate_info##* }" \
    > "$BACKUP_DIR/manifest.json"
  chmod 0600 "$BACKUP_DIR/manifest.json"

  MUTATED=1
  local apply_script="/tmp/bba-plugin-apply-report-$$.php"
  docker cp "$WORK_DIR/apply-report.php" "$WP_CONTAINER:$apply_script" >/dev/null
  docker exec -i "$WP_CONTAINER" php "$apply_script" \
    < "$WORK_DIR/dashboard-import.json" 2>/dev/null > "$WORK_DIR/apply-result.json" \
    || fail 'BBA report import or pending-review initialization failed'
  docker exec "$WP_CONTAINER" rm -f "$apply_script" >/dev/null 2>&1 || true

  python3 - "$WORK_DIR/validated-report.json" > "$WORK_DIR/expected-report.txt" <<'PY'
import json,sys
report=json.load(open(sys.argv[1],encoding="utf-8"))
print(report["run_id"],report["input_digest"])
PY
  local postflight_script="/tmp/bba-plugin-postflight-$$.php"
  docker cp "$WORK_DIR/postflight.php" "$WP_CONTAINER:$postflight_script" >/dev/null
  docker exec -i "$WP_CONTAINER" php "$postflight_script" \
    < "$WORK_DIR/expected-report.txt" 2>/dev/null > "$WORK_DIR/postflight.json" \
    || fail 'WordPress/plugin/WooCommerce postflight failed'
  docker exec "$WP_CONTAINER" rm -f "$postflight_script" >/dev/null 2>&1 || true
  check_preflight
  MUTATED=0
  printf 'BBA_QA_S3_REPORT_IMPORT_OK backup_id=%s run_id=%s version_id=%s sha256=%s\n' \
    "$BACKUP_ID" "$run_id" "$version_id" "$report_sha"
  cat "$WORK_DIR/postflight.json"
  printf '\n'
}

rollback() {
  local requested_id=$1 volume_mount
  [[ "$requested_id" =~ ^bba-qa-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$ ]] \
    || fail 'invalid backup id'
  BACKUP_ID=$requested_id
  BACKUP_DIR="${BACKUP_ROOT}/${BACKUP_ID}"
  [[ -d "$BACKUP_DIR" && -f "$BACKUP_DIR/manifest.json" ]] \
    || fail 'backup id is unavailable'
  check_preflight
  exec 9>"$LOCK_FILE"
  flock -n 9 || fail 'another BBA QA deploy or rollback owns the lock'
  check_preflight
  volume_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$WP_VOLUME")
  [[ "$volume_mount" == /var/lib/docker/volumes/*/_data ]] \
    || fail 'unexpected QA WordPress volume mountpoint'
  PLUGIN_PARENT="${volume_mount}/wp-content/plugins"
  make_work_dir
  trap on_exit EXIT
  MUTATED=1
  restore_snapshot "$BACKUP_DIR" || fail 'rollback could not restore the recorded BBA state'
  check_preflight
  MUTATED=0
  printf 'BBA_QA_ROLLBACK_OK backup_id=%s\n' "$BACKUP_ID"
}

status() {
  check_preflight
  docker exec "$WP_CONTAINER" php -d display_errors=0 -r '
error_reporting(0);
require "/var/www/html/wp-load.php";
$active = in_array("bakata-agent-dashboard/bakata-agent-dashboard.php",
    get_option("active_plugins", []), true);
$report = get_option("bakata_bba_latest_report_v1", null);
$review = get_option("bakata_bba_latest_review_v1", null);
echo json_encode([
    "plugin_active" => $active,
    "report_run_id" => is_array($report) ? ($report["run_id"] ?? null) : null,
    "review_state" => is_array($review) ? ($review["state"] ?? null) : null,
], JSON_THROW_ON_ERROR);
' 2>/dev/null
  printf '\n'
}

main() {
  case "${1:-}" in
    -h|--help|help)
      usage
      return 0
      ;;
    deploy)
      [[ $# -ge 3 && $# -le 4 ]] || { usage >&2; return 64; }
      require_root
      mkdir -p /run/lock
      exec 9>"$LOCK_FILE"
      flock -n 9 || fail 'another BBA QA deploy or rollback owns the lock'
      deploy "$2" "$3" "${4:-}"
      ;;
    import-s3)
      [[ $# -eq 3 ]] || { usage >&2; return 64; }
      require_root
      mkdir -p /run/lock
      import_s3_result "$2" "$3"
      ;;
    rollback)
      [[ $# -eq 2 ]] || { usage >&2; return 64; }
      require_root
      rollback "$2"
      ;;
    status)
      [[ $# -eq 1 ]] || { usage >&2; return 64; }
      require_root
      status
      ;;
    *)
      usage >&2
      return 64
      ;;
  esac
}

main "$@"
