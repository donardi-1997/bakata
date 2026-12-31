#!/bin/bash
# Install the independent WhatsApp media timer (bakata-bcc-media.service/.timer) on the PROD host. PROD host only.
# Idempotent, takes the shared operations lock before reading any state, and undoes itself if a check fails.
# Usage: install-bcc-media-timer.sh [--check|--apply|--rollback]
#
# The two units travel next to this script and must be exactly the versions pinned below.
#   --check     read-only: pins, lint, what is installed, whether the timer is active
#   --apply     installs the units, reloads systemd, enables the timer, runs the service ONCE and requires
#               Result=success, then confirms the timer is active and the site still answers 200. An applied install
#               repeats those checks, because an earlier run may have been interrupted before them.
#               Any failure removes only what this run installed, preserves existing boot enablement and leaves a
#               timer that was already running as it was.
#   --rollback  stops and removes only the media timer and service, and only if they are the pinned versions.
#               bakata-wp-cron and every other unit are never touched.
#
# Limits, stated plainly:
#   * The service is NOT an immediate-processing guarantee. A release without
#     wp-content/plugins/bakata-core/bin/bcc-media.php makes every run exit 0 doing nothing; attachments are
#     only taken once the media-aware release is in the same container.
#   * --rollback stops the host launcher (timer and service). It does not necessarily kill an orphaned PHP process
#     already running in the container; the container-side lock is what keeps runs serialized. It does not drain
#     the queue: pending attachments stay pending.
#   * The service never starts WP-Cron.
set -euo pipefail
set +x

if [ "${BCC_REHEARSAL:-}" = 1 ]; then
  : "${HOST:?}" "${WP:?}" "${UNITS:?}" "${LOCK:?}" "${SERVICE_SHA:?}" "${TIMER_SHA:?}" "${NAME_PREFIX:?}"
  # A rehearsal must never be able to name the production units or directory, not even through a path.
  case "$NAME_PREFIX" in
    rehearsal-*) ;;
    *) echo "rehearsal NAME_PREFIX must start with rehearsal-" >&2; exit 2 ;;
  esac
  case "$NAME_PREFIX" in *[!A-Za-z0-9_.-]*) echo "rehearsal NAME_PREFIX has invalid characters" >&2; exit 2 ;; esac
  case "$UNITS" in /etc/systemd/system|/etc/systemd/system/) echo "rehearsal must not use /etc/systemd/system" >&2; exit 2 ;; esac
  if [ -d "$UNITS" ]; then
    UNITS_REAL=$(cd -P -- "$UNITS" 2>/dev/null && pwd -P) || UNITS_REAL=
    case "$UNITS_REAL" in
      /etc/systemd/system|/etc/systemd/system/*) echo "rehearsal must not use /etc/systemd/system" >&2; exit 2 ;;
    esac
  fi
else
  NAME_PREFIX=bakata-bcc-media
  HOST=ip-172-26-7-217
  WP=bakata-cutover-wp
  UNITS=/etc/systemd/system
  LOCK=/run/lock/bakata-candidate-ops.lock
  SERVICE_SHA=7782dac5d0d8728f58ef81c474abdbcd0479c7e388611788aaded27bd355417f
  TIMER_SHA=6734e6ef24dc3334ae0238bfe7d76c830f87e34ab6766abd0db650317dfa2bb6
fi
HERE=$(cd "$(dirname "$0")" && pwd)
SVC=$NAME_PREFIX.service          # installed names
TMR=$NAME_PREFIX.timer
PKG_SVC=bakata-bcc-media.service  # the pinned files next to this script
PKG_TMR=bakata-bcc-media.timer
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
RM_SVC=1; RM_TMR=1; DISABLE_TMR=1; KEEP_ENABLED=0; WAS_ACTIVE=0
cleanup() { rm -f -- "$UNITS/.$SVC.tmp" "$UNITS/.$TMR.tmp"; }
acquire_lock() { exec 9>>"$LOCK" || { echo "cannot open lock" >&2; exit 6; }; flock -n -x 9 || { echo "another operation holds the lock; aborting" >&2; exit 6; }; }
get() { curl -sS --max-time 30 -w '\n%{http_code}' --resolve bakata.store:443:127.0.0.1 "https://bakata.store$1" 2>/dev/null || printf '\n000'; }
timer_on() { [ "$(systemctl is-enabled "$TMR" 2>/dev/null || true)" = enabled ] && [ "$(systemctl is-active "$TMR" 2>/dev/null || true)" = active ]; }
lint() { systemd-analyze verify "$HERE/$PKG_SVC" "$HERE/$PKG_TMR" >/dev/null 2>&1; }

# Stopped only when systemd positively says so. A silent is-enabled is not proof of absence.
launcher_stopped() {
  local e a v
  e=$(systemctl is-enabled "$TMR" 2>/dev/null || true); a=$(systemctl is-active "$TMR" 2>/dev/null || true)
  v=$(systemctl is-active "$SVC" 2>/dev/null || true)
  { [ "$v" = inactive ] || [ "$v" = failed ]; } || return 1
  if [ "$KEEP_ENABLED" = 1 ]; then
    [ "$e" = enabled ] && [ "$a" = inactive ]; return
  fi
  { [ "$a" = inactive ] || [ "$a" = failed ]; } || return 1
  [ "$e" = disabled ] || {
    { [ -z "$e" ] || [ "$e" = not-found ]; } && [ ! -e "$UNITS/$TMR" ] && [ ! -L "$UNITS/$TMR" ] &&
      [ "$(systemctl show -p LoadState --value "$TMR" 2>/dev/null)" = not-found ]
  }
}
# Removes what this run installed. Returns 1, leaving the units in place so it can be retried, if systemd would not
# stop the timer: deleting the files of a timer that is still loaded would only hide it.
undo() {
  echo "undoing what this run installed" >&2
  if [ "$DISABLE_TMR" = 1 ] && [ "$WAS_ACTIVE" = 1 ]; then
    # The timer was already running before this run: it keeps running; only the enablement added here is dropped.
    [ "$KEEP_ENABLED" = 1 ] || systemctl disable "$TMR" >/dev/null 2>&1 ||
      { echo "could not restore the timer enablement; units left in place" >&2; return 1; }
  elif [ "$DISABLE_TMR" = 1 ]; then
    if [ "$KEEP_ENABLED" = 1 ]; then systemctl stop "$TMR" >/dev/null 2>&1 || true
    else systemctl disable --now "$TMR" >/dev/null 2>&1 || true; fi
    systemctl stop "$SVC" >/dev/null 2>&1 || true
    if ! launcher_stopped; then
      if [ "$MODE" = --rollback ]; then
        echo "the timer or the service is still enabled or active (or systemd did not answer); the units were left in place, run --rollback again" >&2
      else echo "timer or service still active, enablement not restored, or systemd did not answer; units left in place" >&2; fi
      return 1
    fi
  fi
  # Called inside `||` lists, where errexit is off: every step is checked by hand.
  if [ "$RM_SVC" = 1 ]; then rm -f -- "$UNITS/$SVC" || { echo "could not remove $SVC" >&2; return 1; }; fi
  if [ "$RM_TMR" = 1 ]; then rm -f -- "$UNITS/$TMR" || { echo "could not remove $TMR" >&2; return 1; }; fi
  systemctl daemon-reload >/dev/null 2>&1 || { echo "daemon-reload failed after removing the units" >&2; return 1; }
}
fail() { undo || true; echo "$1" >&2; exit 1; }
on_signal() { if [ "$APPLYING" = 1 ]; then undo || true; fi; exit 130; }
publish() { install -m 644 -o root -g root -- "$HERE/$2" "$UNITS/.$1.tmp" && mv -f -- "$UNITS/.$1.tmp" "$UNITS/$1"; }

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
  if [ -f "$HERE/$PKG_SVC" ] && [ -f "$HERE/$PKG_TMR" ] && [ "$(sha "$HERE/$PKG_SVC")" = "$SERVICE_SHA" ] && [ "$(sha "$HERE/$PKG_TMR")" = "$TIMER_SHA" ]; then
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
  echo "removed: the media timer and service are removed (the launcher only; queued attachments stay queued)"; exit 0
fi

[ -f "$HERE/$PKG_SVC" ] && [ -f "$HERE/$PKG_TMR" ] || { echo "the units are not next to this script" >&2; exit 2; }
[ "$(sha "$HERE/$PKG_SVC")" = "$SERVICE_SHA" ] && [ "$(sha "$HERE/$PKG_TMR")" = "$TIMER_SHA" ] || { echo "the units are not the versions this script expects" >&2; exit 2; }
[ "$S1" != different ] && [ "$S2" != different ] || { echo "an installed unit is different from the pinned one; stopping" >&2; exit 2; }
[ "$(docker inspect -f '{{.State.Running}}' "$WP" 2>/dev/null || true)" = true ] || { echo "the WordPress container is not running; stopping" >&2; exit 2; }
# One run now. On a release without the media CLI this is a successful no-op, not a processing guarantee.
smoke() {
  systemctl start "$SVC" || fail "the first run of the service failed"
  [ "$(systemctl show -p Result --value "$SVC")" = success ] || fail "the service did not end in success"
  timer_on || fail "the timer is not enabled and active"
  out=$(get /wp-login.php); [ "${out##*$'\n'}" = 200 ] || fail "login answered ${out##*$'\n'}"
}
# Present units and an active timer do not prove an earlier apply reached its checks, so they are repeated.
if [ "$S1$S2" = samesame ] && timer_on; then
  RM_SVC=0; RM_TMR=0; DISABLE_TMR=0
  smoke; echo "already applied; the service and login checks passed again"; exit 0
fi
lint || { echo "the units failed systemd-analyze verify; nothing changed" >&2; exit 5; }

# A retry does not own persistent enablement. An active timer may need its missing service repaired.
if [ "$S2" = same ]; then
  case "$(systemctl is-enabled "$TMR" 2>/dev/null || true)" in
    enabled)
      case "$(systemctl is-active "$TMR" 2>/dev/null || true)" in
        inactive|failed) KEEP_ENABLED=1 ;;
        active) [ "$S1" != missing ] || KEEP_ENABLED=1 ;;
      esac
      [ "$KEEP_ENABLED" = 1 ] || { echo "cannot verify an inactive timer before retry; nothing changed" >&2; exit 2; } ;;
    disabled|enabled-runtime) ;;
    *) echo "cannot verify existing timer enablement; nothing changed" >&2; exit 2 ;;
  esac
  [ "$(systemctl is-active "$TMR" 2>/dev/null || true)" != active ] || WAS_ACTIVE=1
fi
RM_SVC=0; RM_TMR=0; DISABLE_TMR=0
APPLYING=1
# The flag goes up BEFORE publishing: a signal between the rename and a later assignment would leave the unit behind.
if [ "$S1" = missing ]; then RM_SVC=1; publish "$SVC" "$PKG_SVC" || fail "could not install the service unit"; fi
if [ "$S2" = missing ]; then RM_TMR=1; publish "$TMR" "$PKG_TMR" || fail "could not install the timer unit"; fi
DISABLE_TMR=1
systemctl daemon-reload || fail "daemon-reload failed"
if [ "$KEEP_ENABLED" = 1 ]; then systemctl start "$TMR" || fail "starting the already enabled timer failed"
else systemctl enable --now "$TMR" || fail "enabling the timer failed"; fi
smoke
APPLYING=0
echo "applied: the media timer runs every minute and the first run succeeded (a release without bin/bcc-media.php only no-ops)"
