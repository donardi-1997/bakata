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
MODE=${1:---check}

[ "$(hostname -s)" = "$HOST" ] || { echo "wrong host" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root required" >&2; exit 2; }
[ -f "$CONF" ] || { echo "wp-config missing" >&2; exit 2; }

if [ "$MODE" = "--rollback" ]; then
  BK=$(find "$STATE" -maxdepth 1 -name 'wp-config.pre-c1-*.php' | sort | tail -1)
  [ -n "$BK" ] || { echo "no backup" >&2; exit 2; }
  cp "$BK" "$VOL/.wp-config.rollback.php"
  chown --reference="$CONF" "$VOL/.wp-config.rollback.php"
  chmod --reference="$CONF" "$VOL/.wp-config.rollback.php"
  docker exec "$WP" php -l /var/www/html/.wp-config.rollback.php
  mv "$VOL/.wp-config.rollback.php" "$CONF"
  docker exec "$WP" apache2ctl graceful 2>/dev/null || docker exec "$WP" apache2 -k graceful
  echo "rolled back from $BK"
  exit 0
fi

[ -d "$VOL" ] || { echo "wp volume missing" >&2; exit 2; }
docker exec "$WP" test -d "$CLIENT" || { echo "client mount absent in WP" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/config.json" || { echo "client config not readable by www-data" >&2; exit 3; }
docker exec -u www-data "$WP" test -r "$CLIENT/proxy-ca.pem" || { echo "proxy CA not readable by www-data" >&2; exit 3; }

current=$(grep -cE "define\( *['\"]$CONST['\"]" "$CONF" || true)
if [ "$current" = 1 ]; then echo "already-defined"; grep -n "$CONST" "$CONF"; exit 0; fi
[ "$current" = 0 ] || { echo "ambiguous constant occurrences: $current" >&2; exit 4; }
if [ "$MODE" = "--check" ]; then echo "check-ok: preconditions satisfied, constant absent"; exit 0; fi
[ "$MODE" = "--apply" ] || { echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2; }

install -d -m 700 "$STATE"
TS=$(date -u +%Y%m%dT%H%M%SZ)
BK="$STATE/wp-config.pre-c1-$TS.php"
install -m 600 "$CONF" "$BK"
sha256sum "$CONF" "$BK"

CAND="$VOL/.wp-config.candidate.php"
cp "$CONF" "$CAND"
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
chmod --reference="$CONF" "$CAND"
docker exec "$WP" php -l /var/www/html/.wp-config.candidate.php
mv "$CAND" "$CONF"
docker exec "$WP" php -l /var/www/html/wp-config.php
docker exec "$WP" apache2ctl graceful 2>/dev/null || docker exec "$WP" apache2 -k graceful
curl -sS -o /dev/null -w 'login %{http_code}\n' --resolve bakata.store:443:127.0.0.1 https://bakata.store/wp-login.php
echo "applied; backup=$BK"
