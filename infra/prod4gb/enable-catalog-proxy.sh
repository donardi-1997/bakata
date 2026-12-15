#!/bin/bash
# Enable the C1 CatalogProxy constant in the PROD WordPress wp-config.php.
# Idempotent, backed up, linted and atomically replaced. PROD host only.
# Usage: enable-catalog-proxy.sh [--check|--apply|--rollback [--allow-unpinned]]
#
# The C1 smoke is a transport+wiring probe (see c1_smoke): it never calls the
# WordPress HTTP helper for the provider and never tries to satisfy the
# connector-only HTTP guard; that guard is for the reviewed connector caller.
# Piece A (wiring, as www-data, no network) loads WordPress, finds an
# administrator who can manage_woocommerce, and checks the constant,
# CatalogProxy registration, config.json and CA files. Piece B (transport)
# makes a direct libcurl request through the configured proxy to the Dropi
# categories endpoint without any integration token. Success requires the
# exact marker line "c1-smoke-ok http=<code>" plus exit 0; an origin HTTP
# response (for example 401) with curl errno 0 is success, while a proxy 407,
# a transport/TLS error, a timeout or no response is failure.
# Deadlines: the outer `timeout -k 5 45` bounds the docker exec client, the
# PHP side sets a 40s internal deadline before wp-load, and the HTTP request
# timeouts are bounded by the remaining time. Killing the docker exec client
# does not guarantee the PHP process inside the container is killed; the
# probe is a read-only GET, so a lingering process cannot mutate data.
set -euo pipefail
HOST=ip-172-26-7-217
WP=bakata-cutover-wp
VOL=/var/lib/docker/volumes/bakata-cutover-wp-data-v1/_data
CONF=$VOL/wp-config.php
CLIENT=/run/bakata-commerce-client
CONST=BAKATA_COMMERCE_PROXY_CONFIG
VALUE="$CLIENT/config.json"
STATE=/var/lib/bakata/status
LOCK=/run/lock/bakata-candidate-ops.lock
MODE=${1:---check}
CONFIRM=${2:-}
STAGE_DIR=$(dirname "$VOL")
CAND=$STAGE_DIR/.wp-config.candidate.php
ROLLBACK_TMP=$STAGE_DIR/.wp-config.rollback.php

usage() {
  {
    echo "usage: $0 [--check|--apply|--rollback [--allow-unpinned]]"
    echo "  --check     read-only, no lock, no writes; if already-defined it still runs lint plus the real external C1 transport probe (read-only GET, no integration token)"
    echo "  --apply     mutating: takes the shared flock first (also before the already-defined smoke), installs the cleanup trap, backs up, lints and atomically replaces wp-config.php"
    echo "  --rollback  mutating: takes the shared flock, installs the cleanup trap, restores the newest pinned backup (sha256 verified before and on the staging copy)"
    echo "  --allow-unpinned  rollback only; applies only when NO pinned backup candidate exists at all"
    echo "exit codes: 0 ok; 1 operational failure (including restore/rollback failures and their lint/graceful/login steps); 2 usage, host/root/precondition or pin failures (backup pin mismatch, no backup, unpinned refused); 3 client mount absent or unreadable by www-data; 4 constant state invalid or unexpected; 5 lint or candidate mode-verification failure; 6 shared lock busy or cannot be opened; 7 already-defined C1 smoke failed"
  } >&2
  exit 2
}
[ $# -le 2 ] || usage
case "$MODE" in
  --check|--apply) [ -z "$CONFIRM" ] || usage ;;
  --rollback) case "$CONFIRM" in ""|--allow-unpinned) ;; *) usage ;; esac ;;
  *) usage ;;
esac

[ "$(hostname -s)" = "$HOST" ] || { echo "wrong host" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root required" >&2; exit 2; }
[ -f "$CONF" ] || { echo "wp-config missing" >&2; exit 2; }
[ -d "$VOL" ] || { echo "wp volume missing" >&2; exit 2; }
[ -d "$STAGE_DIR" ] || { echo "wp volume parent missing" >&2; exit 2; }
[ "$(stat -L -c '%d' "$VOL")" = "$(stat -L -c '%d' "$STAGE_DIR")" ] || {
  echo "staging directory is not on the same filesystem as $VOL" >&2; exit 2; }
CONF_MODE=$(stat -L -c '%a' "$CONF")
if (( (8#$CONF_MODE & ~8#644) != 0 )); then
  echo "wp-config.php mode $CONF_MODE is more permissive than 0644" >&2
  exit 2
fi

cleanup() { rm -f -- "$CAND" "$ROLLBACK_TMP"; }

# Serialize mutating runs with the shared host operations lock; never wait.
acquire_lock() {
  exec 9>>"$LOCK" || { echo "cannot open lock $LOCK" >&2; exit 6; }
  flock -n -x 9 || { echo "another operation holds $LOCK; aborting" >&2; exit 6; }
}

graceful() {
  docker exec "$WP" apache2ctl graceful 2>/dev/null || docker exec "$WP" apache2 -k graceful
}

login_smoke() {
  local code=000
  if ! code=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' --resolve bakata.store:443:127.0.0.1 https://bakata.store/wp-login.php); then
    code=000
  fi
  [ "$code" = "200" ] || { echo "login smoke returned HTTP $code" >&2; return 1; }
}

# Bounded C1 transport+wiring smoke. Piece A (wiring, no network) loads WP,
# finds an administrator with manage_woocommerce by scanning administrators
# in ID order, and checks the constant, CatalogProxy registration and the
# mounted config/CA files. Piece B (transport) then makes a direct libcurl
# request through the configured proxy, without any integration token, and
# without going through the WordPress HTTP helper or the connector guard.
# The shell requires exit 0 AND the exact marker line printed only on
# success; any early termination without the marker is a failure. Marker
# and failure lines never contain credential values. Deadlines: outer
# `timeout -k 5 45`, an internal 40s deadline starting before wp-load
# (set_time_limit when available) and HTTP timeouts bounded by the time
# remaining. Killing the docker exec client does not guarantee the PHP
# process inside the container dies; the probe is a read-only GET.
c1_smoke() {
  local smoke_out rc=0
  smoke_out=$(timeout -k 5 45 docker exec -u www-data -i "$WP" php 2>&1 <<'PHP'
<?php
declare(strict_types=1);

function bakata_c1_fail(string $reason): void
{
    fwrite(STDERR, "c1-smoke-fail: {$reason}\n");
    exit(1);
}

function bakata_c1_check_deadline(float $deadline): void
{
    if (microtime(true) >= $deadline - 1.0) {
        bakata_c1_fail('deadline exceeded');
    }
}

/** Readable, size-bounded file with at least one structurally valid PEM. */
function bakata_c1_pem_ok(mixed $path): bool
{
    if (!is_string($path) || $path === '' || !is_file($path) || !is_readable($path)) {
        return false;
    }
    $contents = file_get_contents($path);
    if (!is_string($contents) || $contents === '' || strlen($contents) > 1048576) {
        return false;
    }
    $count = preg_match_all(
        '/-----BEGIN CERTIFICATE-----\s*(.*?)\s*-----END CERTIFICATE-----/s',
        $contents,
        $matches
    );
    if (!is_int($count) || $count < 1) {
        return false;
    }
    foreach ($matches[1] as $encoded) {
        $decoded = base64_decode((string) preg_replace('/\s+/', '', $encoded), true);
        if ($decoded === false || $decoded === '') {
            return false;
        }
    }
    return true;
}

$bakataDeadline = microtime(true) + 40.0;
if (function_exists('set_time_limit')) {
    set_time_limit(40);
}
$bakataRoot = '/var/www/html';
if (!is_file($bakataRoot . '/wp-load.php')) {
    bakata_c1_fail('wp-load missing');
}

$_SERVER['HTTP_HOST'] = 'bakata.store';
$_SERVER['REQUEST_URI'] = '/';
$_SERVER['SERVER_PROTOCOL'] = 'HTTP/1.1';
require $bakataRoot . '/wp-load.php';

// Piece A: wiring only, no network.
bakata_c1_check_deadline($bakataDeadline);
if (!defined('BAKATA_COMMERCE_PROXY_CONFIG')) {
    bakata_c1_fail('constant missing');
}
$bakataConfigFile = constant('BAKATA_COMMERCE_PROXY_CONFIG');
if (!is_string($bakataConfigFile)
    || $bakataConfigFile !== '/run/bakata-commerce-client/config.json') {
    bakata_c1_fail('constant value unexpected');
}
if (!is_file($bakataConfigFile) || !is_readable($bakataConfigFile)) {
    bakata_c1_fail('config unreadable');
}
$bakataRaw = file_get_contents($bakataConfigFile);
if (!is_string($bakataRaw)) {
    bakata_c1_fail('config unreadable');
}
$bakataConfig = json_decode($bakataRaw, true);
if (json_last_error() !== JSON_ERROR_NONE || !is_array($bakataConfig)) {
    bakata_c1_fail('config invalid');
}
if (($bakataConfig['proxy'] ?? null) !== 'https://bakata-commerce-proxy:8443') {
    bakata_c1_fail('config proxy unexpected');
}
$bakataCredential = $bakataConfig['credential'] ?? null;
if (!is_string($bakataCredential)
    || !str_starts_with($bakataCredential, 'wordpress:')
    || strlen($bakataCredential) <= strlen('wordpress:')
    || preg_match('/[\x00-\x1f\x7f]/', $bakataCredential) === 1) {
    bakata_c1_fail('config credential invalid');
}
foreach (['proxy_ca', 'provider_ca'] as $bakataKey) {
    if (!bakata_c1_pem_ok($bakataConfig[$bakataKey] ?? null)) {
        bakata_c1_fail('config CA invalid');
    }
}

$bakataClass = 'Bakata\\Core\\Commerce\\CatalogProxy';
if (!class_exists($bakataClass)) {
    bakata_c1_fail('CatalogProxy missing');
}
if (has_filter('pre_http_request', [$bakataClass, 'request']) === false) {
    bakata_c1_fail('CatalogProxy not registered');
}

// Scan administrators in ID order until one can manage_woocommerce; the
// first administrator is not assumed to be capable.
$bakataFound = false;
$bakataOffset = 0;
while (!$bakataFound) {
    bakata_c1_check_deadline($bakataDeadline);
    $bakataIds = get_users([
        'role' => 'administrator',
        'number' => 50,
        'offset' => $bakataOffset,
        'orderby' => 'ID',
        'order' => 'ASC',
        'fields' => 'ID',
    ]);
    if (!is_array($bakataIds) || $bakataIds === []) {
        break;
    }
    foreach ($bakataIds as $bakataId) {
        wp_set_current_user((int) $bakataId);
        if (current_user_can('manage_woocommerce')) {
            $bakataFound = true;
            break;
        }
    }
    $bakataOffset += count($bakataIds);
}
if (!$bakataFound) {
    bakata_c1_fail('no administrator with manage_woocommerce');
}

// Piece B: direct libcurl transport through the configured proxy, using
// the mounted config values, to the Dropi categories endpoint with no
// integration token. An origin HTTP response with errno 0 (for example
// 401) is success; 407, any transport/TLS error, timeout or missing
// response is failure. The marker is printed only after all of that.
bakata_c1_check_deadline($bakataDeadline);
if (!function_exists('curl_init') || !function_exists('curl_setopt_array')
    || !function_exists('curl_exec') || !function_exists('curl_getinfo')
    || !function_exists('curl_errno') || !function_exists('curl_close')
    || !defined('CURLPROXY_HTTPS') || !defined('CURL_SSLVERSION_TLSv1_2')
    || !defined('CURLPROTO_HTTPS')) {
    bakata_c1_fail('curl unavailable');
}
$bakataRemaining = $bakataDeadline - microtime(true);
$bakataTimeout = max(1, min(20, (int) floor($bakataRemaining)));
$bakataConnectTimeout = max(1, min(5, $bakataTimeout));
$bakataHandle = curl_init('https://api.dropi.co/integrations/categories/');
if ($bakataHandle === false) {
    bakata_c1_fail('transport unavailable');
}
try {
    $bakataBodyBytes = 0;
    $bakataHeaderBytes = 0;
    if (!curl_setopt_array($bakataHandle, [
        CURLOPT_PROXY => $bakataConfig['proxy'],
        CURLOPT_PROXYTYPE => CURLPROXY_HTTPS,
        CURLOPT_PROXYAUTH => CURLAUTH_BASIC,
        CURLOPT_PROXYUSERPWD => $bakataConfig['credential'],
        CURLOPT_NOPROXY => '',
        CURLOPT_PROXY_SSL_VERIFYPEER => true,
        CURLOPT_PROXY_SSL_VERIFYHOST => 2,
        CURLOPT_PROXY_CAINFO => $bakataConfig['proxy_ca'],
        CURLOPT_PROXY_SSLVERSION => CURL_SSLVERSION_TLSv1_2,
        CURLOPT_SSL_VERIFYPEER => true,
        CURLOPT_SSL_VERIFYHOST => 2,
        CURLOPT_CAINFO => $bakataConfig['provider_ca'],
        CURLOPT_PROTOCOLS => CURLPROTO_HTTPS,
        CURLOPT_REDIR_PROTOCOLS => CURLPROTO_HTTPS,
        CURLOPT_SSLVERSION => CURL_SSLVERSION_TLSv1_2,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_MAXREDIRS => 0,
        CURLOPT_CONNECTTIMEOUT => $bakataConnectTimeout,
        CURLOPT_TIMEOUT => $bakataTimeout,
        CURLOPT_CUSTOMREQUEST => 'GET',
        CURLOPT_HTTPHEADER => ['Accept: application/json'],
        CURLOPT_USERAGENT => 'BakataC1Smoke/1.0',
        CURLOPT_HTTP_VERSION => CURL_HTTP_VERSION_1_1,
        CURLOPT_ENCODING => '',
        CURLOPT_SUPPRESS_CONNECT_HEADERS => true,
        CURLOPT_WRITEFUNCTION => static function ($curl, string $data) use (&$bakataBodyBytes): int {
            if ($bakataBodyBytes + strlen($data) > 524288) {
                return 0;
            }
            $bakataBodyBytes += strlen($data);
            return strlen($data);
        },
        CURLOPT_HEADERFUNCTION => static function ($curl, string $line) use (&$bakataHeaderBytes): int {
            $bakataHeaderBytes += strlen($line);
            if ($bakataHeaderBytes > 65536) {
                return 0;
            }
            return strlen($line);
        },
    ])) {
        bakata_c1_fail('transport configuration failed');
    }
    if (curl_exec($bakataHandle) === false) {
        bakata_c1_fail('transport failed errno=' . (int) curl_errno($bakataHandle));
    }
    if ((int) curl_errno($bakataHandle) !== 0) {
        bakata_c1_fail('transport failed errno=' . (int) curl_errno($bakataHandle));
    }
    $bakataStatus = (int) curl_getinfo($bakataHandle, CURLINFO_RESPONSE_CODE);
    if ($bakataStatus < 100) {
        bakata_c1_fail('no HTTP response');
    }
    if ($bakataStatus === 407) {
        bakata_c1_fail('proxy authentication required');
    }
    echo "c1-smoke-ok http={$bakataStatus}\n";
} catch (Throwable $bakataError) {
    bakata_c1_fail('transport failed');
} finally {
    curl_close($bakataHandle);
}
PHP
) || rc=$?
  if [ -n "$smoke_out" ]; then
    printf '%s\n' "$smoke_out"
  fi
  if [ "$rc" -ne 0 ]; then
    echo "c1-smoke: probe exited $rc" >&2
    return 1
  fi
  if ! printf '%s\n' "$smoke_out" | grep -Eq '^c1-smoke-ok http=[0-9]+$'; then
    echo "c1-smoke: success marker missing" >&2
    return 1
  fi
  return 0
}

# Re-verify a staging copy against the pinned backup hash. This closes the
# window between copying the backup to staging and the atomic mv: the staged
# bytes are checked again against the pin immediately before mv.
verify_staged_pin() {
  local bk=$1 staged=$2 expected actual
  [ -f "$bk.sha256" ] || return 1
  read -r expected _ < "$bk.sha256" || true
  [ -n "$expected" ] || return 1
  case "$expected" in
    ""|*[!0-9a-f]*) return 1 ;;
  esac
  [ ${#expected} -eq 64 ] || return 1
  actual=$(sha256sum -- "$staged") || return 1
  actual=${actual%% *}
  [ "$actual" = "$expected" ]
}

# Automatic rollback after a failed apply. Every step is hard-fail: a pin,
# chown, chmod, lint, graceful or login failure aborts with exit 1 and the
# backup is preserved for manual intervention (nothing is warn-only here).
restore_previous() {
  echo "apply failed ($1); restoring $BK" >&2
  if ! sha256sum -c --status "$BK.sha256"; then
    echo "restore aborted: backup pin verification failed; backup preserved at $BK for manual intervention" >&2
    exit 1
  fi
  install -m 600 -- "$BK" "$ROLLBACK_TMP" || { echo "restore aborted: cannot stage $BK; backup preserved at $BK for manual intervention" >&2; exit 1; }
  chown --reference="$CONF" "$ROLLBACK_TMP" || { echo "restore aborted: chown failed; backup preserved at $BK for manual intervention" >&2; exit 1; }
  if ! docker exec -i "$WP" php -l < "$ROLLBACK_TMP"; then
    echo "restore aborted: restore candidate failed lint; backup preserved at $BK for manual intervention" >&2
    exit 1
  fi
  chmod "$CONF_MODE" "$ROLLBACK_TMP" || { echo "restore aborted: chmod failed; backup preserved at $BK for manual intervention" >&2; exit 1; }
  if [ "$(stat -c '%a' "$ROLLBACK_TMP")" != "$CONF_MODE" ]; then
    echo "restore aborted: mode verification failed; backup preserved at $BK for manual intervention" >&2
    exit 1
  fi
  if ! verify_staged_pin "$BK" "$ROLLBACK_TMP"; then
    echo "restore aborted: staging pin mismatch; backup preserved at $BK for manual intervention" >&2
    exit 1
  fi
  mv -- "$ROLLBACK_TMP" "$CONF" || { echo "restore aborted: mv failed; backup preserved at $BK for manual intervention" >&2; exit 1; }
  if ! docker exec "$WP" php -l /var/www/html/wp-config.php; then
    echo "restore failed: restored wp-config failed final lint; backup preserved at $BK for manual intervention" >&2
    exit 1
  fi
  graceful || { echo "restore failed: wp-config restored from $BK but graceful failed; backup preserved at $BK for manual intervention" >&2; exit 1; }
  if ! login_smoke; then
    echo "restore failed: login smoke failed; backup preserved at $BK for manual intervention" >&2
    exit 1
  fi
  exit 1
}

if [ "$MODE" = "--rollback" ]; then
  acquire_lock
  trap cleanup EXIT
  [ -d "$STATE" ] || { echo "no backup" >&2; exit 2; }
  latest_global=$(find "$STATE" -maxdepth 1 -name 'wp-config.pre-c1-*.php' | sort | tail -1)
  BK=
  PINNED=0
  while IFS= read -r candidate; do
    if [ -f "$candidate.sha256" ]; then BK=$candidate; PINNED=1; break; fi
  done < <(find "$STATE" -maxdepth 1 -name 'wp-config.pre-c1-*.php' | sort -r)
  if [ -z "$BK" ]; then
    # --allow-unpinned applies only here: no pinned candidate exists at all.
    BK=$latest_global
    [ -n "$BK" ] || { echo "no backup" >&2; exit 2; }
    if [ "$CONFIRM" != "--allow-unpinned" ]; then
      echo "no persisted checksum for $BK; refusing (use --rollback --allow-unpinned to override)" >&2
      exit 2
    fi
    echo "warning: no persisted checksum for $BK; proceeding due to --allow-unpinned" >&2
  else
    sha256sum -c --status "$BK.sha256" || { echo "backup checksum mismatch: $BK" >&2; exit 2; }
    if [ "$BK" != "$latest_global" ]; then
      echo "warning: selected pinned backup $BK is not the most recent backup ($latest_global)"
    fi
  fi
  install -m 600 -- "$BK" "$ROLLBACK_TMP" || { echo "cannot stage $BK; backup kept at $BK" >&2; exit 1; }
  chown --reference="$CONF" "$ROLLBACK_TMP" || { echo "rollback aborted: chown failed; backup kept at $BK" >&2; exit 1; }
  if ! docker exec -i "$WP" php -l < "$ROLLBACK_TMP"; then
    echo "rollback aborted: staged backup failed lint; backup kept at $BK" >&2
    exit 1
  fi
  chmod "$CONF_MODE" "$ROLLBACK_TMP" || { echo "rollback aborted: chmod failed; backup kept at $BK" >&2; exit 1; }
  if [ "$(stat -c '%a' "$ROLLBACK_TMP")" != "$CONF_MODE" ]; then
    echo "rollback aborted: mode verification failed; backup kept at $BK" >&2
    exit 1
  fi
  if [ "$PINNED" = 1 ] && ! verify_staged_pin "$BK" "$ROLLBACK_TMP"; then
    echo "staged backup pin mismatch: $BK" >&2
    exit 2
  fi
  mv -- "$ROLLBACK_TMP" "$CONF" || { echo "rollback aborted: mv failed; backup kept at $BK" >&2; exit 1; }
  if ! docker exec "$WP" php -l /var/www/html/wp-config.php; then
    echo "restored wp-config failed lint; backup kept at $BK" >&2
    exit 1
  fi
  graceful || { echo "wp-config restored from $BK but graceful failed; backup kept" >&2; exit 1; }
  if ! login_smoke; then
    echo "rollback login smoke failed; backup kept at $BK" >&2
    exit 1
  fi
  echo "rolled back from $BK"
  exit 0
fi

docker exec "$WP" test -d "$CLIENT" || { echo "client mount absent in WP" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/config.json" || { echo "client config not readable by www-data" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/proxy-ca.pem" || { echo "proxy CA not readable by www-data" >&2; exit 3; }
PROVIDER_CA=$(docker exec -u www-data "$WP" php -r '$c=json_decode((string)file_get_contents("/run/bakata-commerce-client/config.json"),true); echo is_array($c)&&isset($c["provider_ca"])&&is_string($c["provider_ca"])?$c["provider_ca"]:"";' 2>/dev/null) || PROVIDER_CA=""
[ -n "$PROVIDER_CA" ] || { echo "provider CA path unreadable in client config" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$PROVIDER_CA" || { echo "provider CA not readable by www-data: $PROVIDER_CA" >&2; exit 3; }

state=$(python3 - "$CONF" "$CONST" "$VALUE" <<'PY'
import re
import sys

path, const, value = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, encoding="utf-8", errors="surrogateescape") as fh:
    lines = fh.read().splitlines()

active = []
for number, line in enumerate(lines, 1):
    if const not in line:
        continue
    if line.count(const) != 1:
        print("repeated mention at line %d" % number, file=sys.stderr)
        sys.exit(4)
    stripped = line.lstrip()
    if stripped.startswith(("//", "#", "/*", "*")):
        print("commented mention at line %d" % number, file=sys.stderr)
        sys.exit(4)
    match = re.match(
        r"define[ \t]*\([ \t]*(['\"])" + re.escape(const) + r"\1[ \t]*,[ \t]*(['\"])(.*?)\2[ \t]*\)[ \t]*;",
        stripped,
    )
    if not match:
        print("unrecognized mention at line %d" % number, file=sys.stderr)
        sys.exit(4)
    active.append((number, match.group(3)))

if not active:
    print("absent")
elif len(active) > 1:
    print("multiple active definitions", file=sys.stderr)
    sys.exit(4)
elif active[0][1] != value:
    print("active definition with an unexpected value at line %d" % active[0][0], file=sys.stderr)
    sys.exit(4)
else:
    print("defined:%d" % active[0][0])
PY
) || { echo "refusing: $CONST must be absent or a single active definition with the expected value" >&2; exit 4; }

case "$state" in
  defined:*)
    echo "already-defined at line ${state#defined:}"
    # --apply takes the shared flock before lint/smoke (exit 6 when busy,
    # no writes); --check deliberately takes no lock, but with the constant
    # defined it still EXECUTES the real external C1 transport probe below.
    if [ "$MODE" = "--apply" ]; then
      acquire_lock
      trap cleanup EXIT
    fi
    if ! docker exec "$WP" php -l /var/www/html/wp-config.php; then
      echo "already-defined wp-config failed lint" >&2
      exit 5
    fi
    if ! c1_smoke; then
      echo "already-defined C1 smoke failed" >&2
      exit 7
    fi
    exit 0
    ;;
  absent) ;;
  *)
    echo "unexpected constant state: $state" >&2
    exit 4
    ;;
esac

if [ "$MODE" = "--check" ]; then echo "check-ok: preconditions satisfied, constant absent"; exit 0; fi

acquire_lock
trap cleanup EXIT
install -d -m 700 "$STATE"
TS=$(date -u +%Y%m%dT%H%M%SZ)
BK="$STATE/wp-config.pre-c1-$TS.php"
install -m 600 "$CONF" "$BK"
sha256sum "$CONF" "$BK"
sha256sum "$BK" > "$BK.sha256"
chmod 600 "$BK.sha256"

install -m 600 -- "$CONF" "$CAND"
python3 - "$CAND" "$CONST" "$VALUE" <<'PY'
import sys
path, const, value = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path, encoding="utf-8").read()
line = "define('%s', '%s');\n" % (const, value)
anchor = "/* That's all, stop editing!"
if anchor in text:
    text = text.replace(anchor, line + anchor, 1)
else:
    marker = "require_once ABSPATH . 'wp-settings.php';"
    if marker not in text:
        raise SystemExit("no anchor")
    text = text.replace(marker, line + marker, 1)
open(path, "w", encoding="utf-8").write(text)
PY
chown --reference="$CONF" "$CAND"

if ! docker exec -i "$WP" php -l < "$CAND"; then
  echo "candidate failed lint" >&2
  exit 5
fi

# Keep the staged copy at 0600 until it is valid, then match wp-config.php
# exactly (CONF_MODE was rejected above if it exceeds 0644).
chmod "$CONF_MODE" "$CAND"
[ "$(stat -c '%a' "$CAND")" = "$CONF_MODE" ] || { echo "candidate mode verification failed" >&2; exit 5; }

mv -- "$CAND" "$CONF"

if ! docker exec "$WP" php -l /var/www/html/wp-config.php; then
  restore_previous "post-replace lint failed"
fi
if ! graceful; then
  restore_previous "graceful failed"
fi
if ! login_smoke; then
  restore_previous "login smoke failed"
fi
if ! c1_smoke; then
  restore_previous "C1 smoke failed"
fi

echo "applied; backup=$BK"
