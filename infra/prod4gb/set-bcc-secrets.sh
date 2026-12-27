#!/bin/bash
# Add the WhatsApp (BCC) secrets to the PROD WordPress wp-config.php. PROD host only.
# Idempotent, backed up, linted and atomically replaced; restores itself if a check fails.
# Usage: set-bcc-secrets.sh [--check|--apply|--replace-token]
#
#   --check          read-only: for each name says where it is defined (names only, never values)
#   --apply          asks (hidden, twice) for the secrets that are missing; Enter skips one.
#                    BAKATA_BCC_HASH_KEY is generated here when it is missing and is never shown.
#                    Never overwrites a constant that already exists.
#   --replace-token  asks only for a new BAKATA_BCC_ACCESS_TOKEN and replaces the old line (a
#                    temporary token expires). It never touches BAKATA_BCC_HASH_KEY.
#
# The backup exists only while the change is verified: it holds the live file, which may already contain
# credentials, so it is deleted as soon as every check passes (or after a successful automatic restore).
# It stays only if the run was interrupted or the restore itself failed, and then the message says where.
# There is no manual rollback: it would remove the hash key that seals customers' phone numbers.
#
# Secrets are read with `read -s`, kept only in shell variables, passed to python through a pipe
# (never in argv or in the environment) and written only to wp-config.php. They are never echoed,
# logged or put in a backup (the backup is taken before the change).
set -euo pipefail
set +x

if [ "${BCC_REHEARSAL:-}" = 1 ]; then
  # Rehearsal in a container only: every path comes from the caller.
  : "${HOST:?}" "${WP:?}" "${VOL:?}" "${STATE:?}" "${LOCK:?}"
else
  HOST=ip-172-26-7-217
  WP=bakata-cutover-wp
  VOL=/var/lib/docker/volumes/bakata-cutover-wp-data-v1/_data
  STATE=/var/lib/bakata/status
  LOCK=/run/lock/bakata-candidate-ops.lock
fi
CONF=$VOL/wp-config.php
STAGE_DIR=$(dirname "$VOL")
CAND=$STAGE_DIR/.wp-config.bcc-candidate.php
ROLLBACK_TMP=$STAGE_DIR/.wp-config.bcc-rollback.php
KEY=BAKATA_BCC_HASH_KEY
TOKEN=BAKATA_BCC_ACCESS_TOKEN
SECRETS=(BAKATA_BCC_ACCESS_TOKEN BAKATA_BCC_APP_SECRET BAKATA_BCC_VERIFY_TOKEN)
MODE=${1:---check}
CONFIRM=${2:-}

usage() {
  {
    echo "usage: $0 [--check|--apply|--replace-token]"
    echo "exit codes: 0 ok; 1 operational failure (restore attempted); 2 usage or precondition; 6 another operation holds the lock"
  } >&2
  exit 2
}
[ $# -le 2 ] || usage
case "$MODE" in
  --check|--apply|--replace-token) [ -z "$CONFIRM" ] || usage ;;
  *) usage ;;
esac

[ "$(hostname -s)" = "$HOST" ] || { echo "wrong host" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root required" >&2; exit 2; }
[ -f "$CONF" ] || { echo "wp-config missing" >&2; exit 2; }
[ -d "$STAGE_DIR" ] || { echo "wp volume parent missing" >&2; exit 2; }
[ "$(stat -L -c '%d' "$VOL")" = "$(stat -L -c '%d' "$STAGE_DIR")" ] || { echo "staging directory is not on the volume filesystem" >&2; exit 2; }
CONF_MODE=$(stat -L -c '%a' "$CONF")
if (( (8#$CONF_MODE & ~8#644) != 0 )); then echo "wp-config.php mode $CONF_MODE is more permissive than 0644" >&2; exit 2; fi

cleanup() { rm -f -- "$CAND" "$ROLLBACK_TMP"; }
drop_backup() { rm -f -- "$BK" "$BK.sha256"; }
acquire_lock() {
  exec 9>>"$LOCK" || { echo "cannot open lock $LOCK" >&2; exit 6; }
  flock -n -x 9 || { echo "another operation holds $LOCK; aborting" >&2; exit 6; }
}
graceful() { docker exec "$WP" apache2ctl graceful 2>/dev/null || docker exec "$WP" apache2 -k graceful; }
login_smoke() {
  local code=000
  if ! code=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' --resolve bakata.store:443:127.0.0.1 https://bakata.store/wp-login.php); then code=000; fi
  [ "$code" = "200" ] || { echo "login smoke returned HTTP $code" >&2; return 1; }
}
in_file() { grep -qE "^[[:space:]]*define\([[:space:]]*['\"]$1['\"][[:space:]]*," "$CONF"; }
in_env() { docker exec "$WP" printenv "$1" >/dev/null 2>&1; }
where() { if in_file "$1"; then echo in-wp-config; elif in_env "$1"; then echo in-container-env; else echo missing; fi; }
report() { local n; for n in "$KEY" "${SECRETS[@]}"; do printf '%-28s %s\n' "$n" "$(where "$n")"; done; }

# Put a known-good wp-config.php back from a pinned backup, then prove the site answers.
restore_from() {
  local bk=$1 why=$2
  echo "restoring: $why" >&2
  sha256sum -c --status "$bk.sha256" || { echo "backup checksum mismatch: $bk; kept for manual intervention" >&2; exit 1; }
  install -m 600 -- "$bk" "$ROLLBACK_TMP" || { echo "cannot stage $bk" >&2; exit 1; }
  docker exec -i "$WP" php -l < "$ROLLBACK_TMP" >/dev/null || { echo "backup failed lint; kept at $bk" >&2; exit 1; }
  chown --reference="$CONF" "$ROLLBACK_TMP"; chmod "$CONF_MODE" "$ROLLBACK_TMP"
  mv -- "$ROLLBACK_TMP" "$CONF"
  docker exec "$WP" php -l /var/www/html/wp-config.php >/dev/null || { echo "restored file failed lint; kept at $bk" >&2; exit 1; }
  graceful || { echo "graceful failed after restore" >&2; exit 1; }
  login_smoke || { echo "login failed after restore" >&2; exit 1; }
  rm -f -- "$bk" "$bk.sha256"
  echo "restored; the backup was removed" >&2
}

# One secret, hidden, twice. Empty answer skips it (VAL stays empty).
ask() {
  local name=$1 a b
  VAL=
  while :; do
    read -rsp "$name (paste it, Enter to skip): " a; echo >&2
    [ -n "$a" ] || return 0
    read -rsp "again, to confirm: " b; echo >&2
    [ "$a" = "$b" ] || { echo "they differ, try again" >&2; continue; }
    [[ $a =~ ^[A-Za-z0-9._~+/=-]{8,512}$ ]] || { echo "only letters, digits and . _ ~ + / = - are accepted (8 to 512); try again" >&2; continue; }
    VAL=$a; return 0
  done
}

if [ "$MODE" = "--check" ]; then report; echo "check-ok: nothing was changed"; exit 0; fi

if [ "${BCC_REHEARSAL:-}" != 1 ] && [ ! -t 0 ]; then echo "run it from an interactive terminal (ssh -t)" >&2; exit 2; fi
acquire_lock
trap cleanup EXIT

NEWN=(); NEWV=()
if [ "$MODE" = "--replace-token" ]; then
  ask "$TOKEN"; [ -n "$VAL" ] || { echo "nothing entered; nothing changed"; exit 0; }
  NEWN+=("$TOKEN"); NEWV+=("$VAL"); REPLACE=1
else
  REPLACE=0
  if [ "$(where "$KEY")" = missing ]; then
    NEWKEY=$(openssl rand -hex 32) || { echo "cannot generate the key" >&2; exit 1; }
    [[ $NEWKEY =~ ^[0-9a-f]{64}$ ]] || { echo "generated key is not valid; nothing changed" >&2; exit 1; }
    NEWN+=("$KEY"); NEWV+=("$NEWKEY"); NEWKEY=
  fi
  for n in "${SECRETS[@]}"; do
    if [ "$(where "$n")" != missing ]; then echo "$n is already set; not asked"; continue; fi
    ask "$n"; [ -z "$VAL" ] || { NEWN+=("$n"); NEWV+=("$VAL"); }
  done
fi
VAL=
[ "${#NEWN[@]}" -gt 0 ] || { echo "nothing to add"; report; exit 0; }

install -d -m 700 "$STATE"
TS=$(date -u +%Y%m%dT%H%M%SZ)
BK="$STATE/wp-config.pre-bcc-$TS.php"
install -m 600 "$CONF" "$BK"
sha256sum "$BK" > "$BK.sha256"; chmod 600 "$BK.sha256"

install -m 600 -- "$CONF" "$CAND"
i=0
{ while [ "$i" -lt "${#NEWN[@]}" ]; do printf '%s=%s\n' "${NEWN[$i]}" "${NEWV[$i]}"; i=$((i+1)); done; } | python3 -c '
import re, sys
path, replace = sys.argv[1], sys.argv[2] == "1"
text = open(path, encoding="utf-8").read()
pairs = [l.rstrip("\n").split("=", 1) for l in sys.stdin if l.strip()]
anchor = "/* That'"'"'s all, stop editing!"
if text.count(anchor) != 1:
    raise SystemExit("anchor not found exactly once")
add = ""
lines = text.split("\n")
live = [i for i, l in enumerate(lines) if not re.match(r"^\s*(//|#|/\*|\*)", l)]
for name, value in pairs:
    head = re.compile(r"define\(\s*['"'"'\"]" + re.escape(name) + r"['"'"'\"]")
    pat = re.compile(head.pattern + r"\s*,\s*'"'"'[A-Za-z0-9._~+/=-]*'"'"'\s*\);")
    hits = [i for i in live if head.search(lines[i])]
    total = sum(len(head.findall(lines[i])) for i in hits)
    if total != sum(len(pat.findall(lines[i])) for i in hits):
        raise SystemExit("the existing definition of " + name + " has a form this script does not edit")
    if total > 1:
        raise SystemExit("duplicate definitions of " + name)
    line = "define('"'"'%s'"'"', '"'"'%s'"'"');" % (name, value)
    if total:
        if not replace:
            raise SystemExit("already defined: " + name)
        lines[hits[0]] = pat.sub(lambda m: line, lines[hits[0]], count=1)
    else:
        add += line + "\n"
text = "\n".join(lines)
if add:
    text = text.replace(anchor, add + anchor, 1)
open(path, "w", encoding="utf-8").write(text)
' "$CAND" "$REPLACE" || { drop_backup; echo "could not build the candidate; nothing changed" >&2; exit 5; }
NEWV=()
chown --reference="$CONF" "$CAND"

if ! docker exec -i "$WP" php -l < "$CAND" >/dev/null; then drop_backup; echo "candidate failed lint; nothing changed" >&2; exit 5; fi
chmod "$CONF_MODE" "$CAND"
[ "$(stat -c '%a' "$CAND")" = "$CONF_MODE" ] || { drop_backup; echo "candidate mode verification failed" >&2; exit 5; }
mv -- "$CAND" "$CONF"

docker exec "$WP" php -l /var/www/html/wp-config.php >/dev/null || { restore_from "$BK" "post-replace lint failed"; exit 1; }
graceful || { restore_from "$BK" "graceful failed"; exit 1; }
login_smoke || { restore_from "$BK" "login smoke failed"; exit 1; }
for n in "${NEWN[@]}"; do
  [ "$(grep -vE '^[[:space:]]*(//|#|/\*|\*)' "$CONF" | grep -cE "define\([[:space:]]*['\"]$n['\"]")" = 1 ] || { restore_from "$BK" "$n is not defined exactly once"; exit 1; }
done
drop_backup

echo "applied: ${NEWN[*]} (values not shown); the backup was removed"
report
