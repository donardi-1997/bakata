#!/bin/bash
# Enable the C1 CatalogProxy constant in the PROD WordPress wp-config.php.
# Idempotent, backed up, linted and atomically replaced. PROD host only.
# Usage: enable-catalog-proxy.sh [--check|--apply|--rollback]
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
STAGE_DIR=$(dirname "$VOL")
CAND=$STAGE_DIR/.wp-config.candidate.php
ROLLBACK_TMP=$STAGE_DIR/.wp-config.rollback.php

case "$MODE" in
  --check|--apply|--rollback) ;;
  *) echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2 ;;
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

restore_previous() {
  echo "apply failed ($1); restoring $BK" >&2
  install -m 600 -- "$BK" "$ROLLBACK_TMP" || { echo "cannot stage $BK" >&2; exit 1; }
  chown --reference="$CONF" "$ROLLBACK_TMP" || echo "warning: chown failed" >&2
  if ! docker exec -i "$WP" php -l < "$ROLLBACK_TMP"; then
    echo "restore candidate failed lint; backup kept at $BK" >&2
    exit 1
  fi
  chmod "$CONF_MODE" "$ROLLBACK_TMP" || echo "warning: chmod failed" >&2
  mv -- "$ROLLBACK_TMP" "$CONF" || { echo "restore failed; backup kept at $BK" >&2; exit 1; }
  graceful || echo "wp-config restored from $BK but graceful failed" >&2
  exit 1
}

if [ "$MODE" = "--rollback" ]; then
  acquire_lock
  trap cleanup EXIT
  BK=$(find "$STATE" -maxdepth 1 -name 'wp-config.pre-c1-*.php' | sort | tail -1)
  [ -n "$BK" ] || { echo "no backup" >&2; exit 2; }
  install -m 600 -- "$BK" "$ROLLBACK_TMP"
  chown --reference="$CONF" "$ROLLBACK_TMP"
  docker exec -i "$WP" php -l < "$ROLLBACK_TMP"
  chmod "$CONF_MODE" "$ROLLBACK_TMP"
  mv -- "$ROLLBACK_TMP" "$CONF"
  graceful || { echo "wp-config restored from $BK but graceful failed" >&2; exit 1; }
  echo "rolled back from $BK"
  exit 0
fi

docker exec "$WP" test -d "$CLIENT" || { echo "client mount absent in WP" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/config.json" || { echo "client config not readable by www-data" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/proxy-ca.pem" || { echo "proxy CA not readable by www-data" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/provider-ca.pem" || { echo "provider CA not readable by www-data" >&2; exit 3; }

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
install -d -m 700 "$STATE"
TS=$(date -u +%Y%m%dT%H%M%SZ)
BK="$STATE/wp-config.pre-c1-$TS.php"
install -m 600 "$CONF" "$BK"
sha256sum "$CONF" "$BK"

trap cleanup EXIT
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

code=000
if ! code=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' --resolve bakata.store:443:127.0.0.1 https://bakata.store/wp-login.php); then
  code=000
fi
if [ "$code" != "200" ]; then
  restore_previous "login smoke returned HTTP $code"
fi

echo "applied; backup=$BK"
