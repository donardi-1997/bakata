#!/bin/bash
# Install the due-events WP-Cron timer (bakata-wp-cron.service/.timer) on the PROD host. PROD host only.
# Needed because DISABLE_WP_CRON=true: without it the WhatsApp worker never processes what Meta delivers.
# Idempotent, takes a lock before reading any state, and undoes itself if a check fails.
# Usage: install-wp-cron-timer.sh [--check|--apply|--rollback]
#
# The two units travel next to this script and must be exactly the versions pinned below.
#   --check     read-only: pins, lint, what is installed, whether the timer is active
#   --apply     installs the units, reloads systemd, enables the timer, runs the service ONCE and requires it to
#               succeed, and proves the site still answers. Any failure removes what this run installed.
#   --rollback  stops and removes the timer and the units, only if they are the pinned versions
set -euo pipefail
set +x

if [ "${BCC_REHEARSAL:-}" = 1 ]; then
  : "${HOST:?}" "${WP:?}" "${UNITS:?}" "${LOCK:?}" "${SERVICE_SHA:?}" "${TIMER_SHA:?}"
else
  HOST=ip-172-26-7-217
  WP=bakata-cutover-wp
  UNITS=/etc/systemd/system
  LOCK=/run/lock/bakata-candidate-ops.lock
  SERVICE_SHA=3d46338062335a9d5b83177768f0d9f7ed3e168087e300d4c5840127096a7bd6
  TIMER_SHA=839708c5ad779eb63561c509b523bd8c754286b5776e2543db2f74540251bc90
fi
HERE=$(cd "$(dirname "$0")" && pwd)
SVC=bakata-wp-cron.service
TMR=bakata-wp-cron.timer
MODE=${1:---check}
case "$MODE" in --check|--apply|--rollback) ;; *) echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2 ;; esac
[ $# -le 1 ] || { echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2; }

[ "$(hostname -s)" = "$HOST" ] || { echo "wrong host" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root required" >&2; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
# missing | same | different, for one unit file
unit_state() { # $1 name  $2 pin
  if [ ! -e "$UNITS/$1" ]; then echo missing; elif [ "$(sha "$UNITS/$1")" = "$2" ]; then echo same; else echo different; fi
}
APPLYING=0
# What THIS run put in place, so a failed run removes only that (rollback removes both).
RM_SVC=1; RM_TMR=1; DISABLE_TMR=1
cleanup() { rm -f -- "$UNITS/.$SVC.tmp" "$UNITS/.$TMR.tmp"; }
acquire_lock() { exec 9>>"$LOCK" || { echo "cannot open lock" >&2; exit 6; }; flock -n -x 9 || { echo "another operation holds the lock; aborting" >&2; exit 6; }; }
get() { curl -sS --max-time 30 -w '\n%{http_code}' --resolve bakata.store:443:127.0.0.1 "https://bakata.store$1" 2>/dev/null || printf '\n000'; }
timer_on() { [ "$(systemctl is-enabled "$TMR" 2>/dev/null || true)" = enabled ] && [ "$(systemctl is-active "$TMR" 2>/dev/null || true)" = active ]; }
lint() { systemd-analyze verify "$HERE/$SVC" "$HERE/$TMR" >/dev/null 2>&1; }

# Stopped only when systemd POSITIVELY says so: a silent or failing systemctl proves nothing.
timer_gone() {
  local e a v
  e=$(systemctl is-enabled "$TMR" 2>/dev/null || true); a=$(systemctl is-active "$TMR" 2>/dev/null || true)
  v=$(systemctl is-active "$SVC" 2>/dev/null || true)
  [ "$e" = disabled ] && { [ "$a" = inactive ] || [ "$a" = failed ]; } && { [ "$v" = inactive ] || [ "$v" = failed ]; }
}
# Removes what this run installed. Returns 1, leaving the units in place so it can be retried, if systemd would not
# stop the timer: deleting the files of a timer that is still loaded would only hide it.
undo() {
  echo "undoing what this run installed" >&2
  if [ "$DISABLE_TMR" = 1 ]; then
    systemctl disable --now "$TMR" >/dev/null 2>&1 || true
    systemctl stop "$SVC" >/dev/null 2>&1 || true
    timer_gone || { echo "the timer or the service is still enabled or active (or systemd did not answer); the units were left in place, run --rollback again" >&2; return 1; }
  fi
  # Called inside `||` lists, where errexit is off: every step is checked by hand.
  if [ "$RM_SVC" = 1 ]; then rm -f -- "$UNITS/$SVC" || { echo "could not remove $SVC" >&2; return 1; }; fi
  if [ "$RM_TMR" = 1 ]; then rm -f -- "$UNITS/$TMR" || { echo "could not remove $TMR" >&2; return 1; }; fi
  systemctl daemon-reload >/dev/null 2>&1 || { echo "daemon-reload failed after removing the units" >&2; return 1; }
}
fail() { undo || true; echo "$1" >&2; exit 1; }
on_signal() { if [ "$APPLYING" = 1 ]; then undo || true; fi; exit 130; }
publish() { install -m 644 -o root -g root -- "$HERE/$1" "$UNITS/.$1.tmp" && mv -f -- "$UNITS/.$1.tmp" "$UNITS/$1"; }

if [ "$MODE" = "--check" ]; then
  echo "service unit: $(unit_state "$SVC" "$SERVICE_SHA")"
  echo "timer unit:   $(unit_state "$TMR" "$TIMER_SHA")"
  if [ "$(unit_state "$SVC" "$SERVICE_SHA")$(unit_state "$TMR" "$TIMER_SHA")" = samesame ] && timer_on; then
    echo "state: already applied"
  elif [ "$(unit_state "$SVC" "$SERVICE_SHA")" = different ] || [ "$(unit_state "$TMR" "$TIMER_SHA")" = different ]; then
    echo "state: a unit is DIFFERENT from the pinned one; --apply would stop"
  elif [ "$(unit_state "$SVC" "$SERVICE_SHA")$(unit_state "$TMR" "$TIMER_SHA")" = samesame ]; then
    echo "state: installed, but the timer is not active; --apply would enable it"
  else
    echo "state: not installed; --apply would install them"
  fi
  if [ -f "$HERE/$SVC" ] && [ -f "$HERE/$TMR" ] && [ "$(sha "$HERE/$SVC")" = "$SERVICE_SHA" ] && [ "$(sha "$HERE/$TMR")" = "$TIMER_SHA" ]; then
    lint && echo "package: pinned versions, lint ok" || echo "package: pinned versions, LINT FAILED"
  else
    echo "package: does NOT match the pins"
  fi
  echo "check-ok: nothing was changed"; exit 0
fi

acquire_lock; trap cleanup EXIT; trap on_signal INT TERM HUP
S1=$(unit_state "$SVC" "$SERVICE_SHA"); S2=$(unit_state "$TMR" "$TIMER_SHA")

if [ "$MODE" = "--rollback" ]; then
  [ "$S1" != different ] && [ "$S2" != different ] || { echo "an installed unit is not the pinned version; not removing it" >&2; exit 2; }
  undo || exit 1
  echo "removed: the due WP-Cron events no longer run"; exit 0
fi

[ -f "$HERE/$SVC" ] && [ -f "$HERE/$TMR" ] || { echo "the units are not next to this script" >&2; exit 2; }
[ "$(sha "$HERE/$SVC")" = "$SERVICE_SHA" ] && [ "$(sha "$HERE/$TMR")" = "$TIMER_SHA" ] || { echo "the units are not the versions this script expects" >&2; exit 2; }
[ "$S1" != different ] && [ "$S2" != different ] || { echo "an installed unit is different from the pinned one; stopping" >&2; exit 2; }
[ "$(docker inspect -f '{{.State.Running}}' "$WP" 2>/dev/null || true)" = true ] || { echo "the WordPress container is not running; stopping" >&2; exit 2; }
if [ "$S1$S2" = samesame ] && timer_on; then echo "already applied; nothing to do"; exit 0; fi
lint || { echo "the units failed systemd-analyze verify; nothing changed" >&2; exit 5; }

RM_SVC=0; RM_TMR=0; DISABLE_TMR=0
APPLYING=1
# The flag goes up BEFORE publishing: a signal between the rename and a later assignment would leave the unit behind.
if [ "$S1" = missing ]; then RM_SVC=1; publish "$SVC" || fail "could not install the service unit"; fi
if [ "$S2" = missing ]; then RM_TMR=1; publish "$TMR" || fail "could not install the timer unit"; fi
DISABLE_TMR=1
systemctl daemon-reload || fail "daemon-reload failed"
systemctl enable --now "$TMR" || fail "enabling the timer failed"
# One run now: it executes the due events (including the WhatsApp worker) and must succeed.
systemctl start "$SVC" || fail "the first run of the service failed"
[ "$(systemctl show -p Result --value "$SVC")" = success ] || fail "the service did not end in success"
timer_on || fail "the timer is not enabled and active"
out=$(get /wp-login.php); [ "${out##*$'\n'}" = 200 ] || fail "login answered ${out##*$'\n'}"
APPLYING=0
echo "applied: the timer runs the due WP-Cron events every minute; the first run succeeded"
