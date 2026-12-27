#!/bin/bash
# Install the MVP guard that lets the WhatsApp webhook through, in the PROD WordPress mu-plugins. PROD host only.
# Idempotent, backed up, linted and atomically replaced; restores itself if a check fails.
# Usage: install-webhook-guard.sh [--check|--apply|--rollback]
#
# The new guard travels next to this script (bakata-mvp-admin-guard.php). It replaces only the exact version this script
# expects to find: any other installed file stops the run.
#   --check     read-only: says which version is installed and what --apply would do
#   --apply     backs up, installs, reloads and proves three things: login still answers, the webhook is no longer
#               closed by the guard, and a route that must stay closed still is. Any failure restores the old file.
#   --rollback  puts the newest pinned backup back (it closes the webhook again; it holds no secrets)
set -euo pipefail
set +x

if [ "${BCC_REHEARSAL:-}" = 1 ]; then
  : "${HOST:?}" "${WP:?}" "${VOL:?}" "${STATE:?}" "${LOCK:?}" "${OLD_SHA:?}" "${NEW_SHA:?}"
else
  OLD_SHA=61990a53544bb196d8ce8bf6d79d202b7c8465e018075a243ca8560ab3124bb8
  NEW_SHA=0bcd11b380885275285c0c599151feb95b1141a72dbf330839261c5a8f8d9fc1
  HOST=ip-172-26-7-217
  WP=bakata-cutover-wp
  VOL=/var/lib/docker/volumes/bakata-cutover-wp-data-v1/_data
  STATE=/var/lib/bakata/status
  LOCK=/run/lock/bakata-candidate-ops.lock
fi
HERE=$(cd "$(dirname "$0")" && pwd)
NEW=$HERE/bakata-mvp-admin-guard.php
DEST=$VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php
MARK=$STATE/guard.verified
INSIDE=/var/www/html/wp-content/mu-plugins/bakata-mvp-admin-guard.php
CAND=$(dirname "$DEST")/.bakata-guard.candidate
MODE=${1:---check}
case "$MODE" in --check|--apply|--rollback) ;; *) echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2 ;; esac
[ $# -le 1 ] || { echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2; }

[ "$(hostname -s)" = "$HOST" ] || { echo "wrong host" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root required" >&2; exit 2; }
[ -f "$DEST" ] || { echo "installed guard missing" >&2; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
HAVE=$(sha "$DEST")

cleanup() { rm -f -- "$CAND"; }
acquire_lock() { exec 9>>"$LOCK" || { echo "cannot open lock" >&2; exit 6; }; flock -n -x 9 || { echo "another operation holds the lock; aborting" >&2; exit 6; }; }
graceful() { docker exec "$WP" apache2ctl graceful 2>/dev/null || docker exec "$WP" apache2 -k graceful; }
get() { curl -sS --max-time 30 -w '\n%{http_code}' --resolve bakata.store:443:127.0.0.1 "https://bakata.store$1" 2>/dev/null || printf '\n000'; }
GUARD_CODES='bakata_sales_route_closed|bakata_prelaunch_admin_required|bakata_webhook_only'

# The three proofs. 0 = all good.
smoke() {
  local out code
  out=$(get /wp-login.php); code=${out##*$'\n'}
  [ "$code" = 200 ] || { echo "login answered $code" >&2; return 1; }
  out=$(get '/wp-json/bakata-bcc/v1/webhook?hub.mode=subscribe&hub.verify_token=rehearsal-wrong&hub.challenge=1')
  if grep -qE "$GUARD_CODES" <<<"$out"; then echo "the guard still closes the webhook" >&2; return 1; fi
  out=$(get /wp-json/wp/v2/users); code=${out##*$'\n'}
  { [ "$code" = 403 ] && grep -qE "$GUARD_CODES" <<<"$out"; } || { echo "a route that must stay closed is not closed (HTTP $code)" >&2; return 1; }
}

restore() {
  local bk=$1 why=$2
  echo "restoring: $why" >&2
  sha256sum -c --status "$bk.sha256" || { echo "backup checksum mismatch: $bk; kept" >&2; exit 1; }
  # The backup is the file that was already running, pinned by its checksum: no PHP needed (the container may be down).
  rm -f -- "$MARK"
  install -m "$(stat -c %a "$DEST")" -o "$(stat -c %u "$DEST")" -g "$(stat -c %g "$DEST")" -- "$bk" "$CAND"
  mv -f -- "$CAND" "$DEST"
  graceful || { echo "the old guard is back in place, but the reload failed" >&2; exit 1; }
  echo "restored from $bk (the webhook is closed again)" >&2
}

if [ "$MODE" = "--check" ]; then
  echo "installed: $HAVE"
  if [ "$HAVE" = "$NEW_SHA" ]; then echo "state: already applied"
  elif [ "$HAVE" = "$OLD_SHA" ]; then echo "state: expected version; --apply would replace it"
  else echo "state: UNEXPECTED version; --apply would stop"; fi
  echo "check-ok: nothing was changed"; exit 0
fi

if [ "$MODE" = "--rollback" ]; then
  acquire_lock; trap cleanup EXIT
  [ "$(sha "$DEST")" = "$NEW_SHA" ] || { echo "the installed guard is not the one this script installed; not rolling back" >&2; exit 2; }
  BK=$(ls -1t "$STATE"/guard.pre-webhook-*.php 2>/dev/null | head -n 1 || true)
  [ -n "$BK" ] && [ -f "$BK.sha256" ] || { echo "no pinned backup" >&2; exit 2; }
  restore "$BK" "rollback requested"; exit 0
fi

[ -f "$NEW" ] || { echo "the new guard is not next to this script" >&2; exit 2; }
[ "$(sha "$NEW")" = "$NEW_SHA" ] || { echo "the new guard is not the one this script expects" >&2; exit 2; }
# Take the lock BEFORE reading the state: a run that finds "already applied" while another one is still verifying
# (and may restore) would report a state that is about to change.
acquire_lock; trap cleanup EXIT
HAVE=$(sha "$DEST")
# The new file alone is not proof: an interrupted run can leave it installed and never verified.
verify_new() { graceful || { restore "$1" "graceful failed"; exit 1; }; smoke || { restore "$1" "smoke failed"; exit 1; }; echo "$NEW_SHA" > "$MARK"; }
newest_backup() { ls -1t "$STATE"/guard.pre-webhook-*.php 2>/dev/null | head -n 1 || true; }
if [ "$HAVE" = "$NEW_SHA" ]; then
  [ "$(cat "$MARK" 2>/dev/null || true)" = "$NEW_SHA" ] && { echo "already applied; nothing to do"; exit 0; }
  BK=$(newest_backup); [ -n "$BK" ] && [ -f "$BK.sha256" ] || { echo "installed but never verified, and no pinned backup; stopping" >&2; exit 2; }
  echo "installed but never verified; verifying now"; verify_new "$BK"; echo "applied (verified now); backup=$BK"; exit 0
fi
[ "$HAVE" = "$OLD_SHA" ] || { echo "the installed guard is not the expected version ($HAVE); stopping" >&2; exit 2; }
install -d -m 700 "$STATE"
TS=$(date -u +%Y%m%dT%H%M%SZ)
BK="$STATE/guard.pre-webhook-$TS.php"
install -m 600 -- "$DEST" "$BK"; sha256sum "$BK" > "$BK.sha256"; chmod 600 "$BK.sha256"

install -m "$(stat -c %a "$DEST")" -o "$(stat -c %u "$DEST")" -g "$(stat -c %g "$DEST")" -- "$NEW" "$CAND"
docker exec -i "$WP" php -l < "$CAND" >/dev/null || { echo "candidate failed lint; nothing changed" >&2; exit 5; }
rm -f -- "$MARK"
mv -f -- "$CAND" "$DEST"
[ "$(sha "$DEST")" = "$NEW_SHA" ] || { restore "$BK" "installed file is not the new guard"; exit 1; }
docker exec "$WP" php -l "$INSIDE" >/dev/null || { restore "$BK" "post-install lint failed"; exit 1; }
verify_new "$BK"
echo "applied: the webhook is open to GET and POST on its exact route; everything else is as before; backup=$BK"
