#!/bin/bash
# Runs INSIDE the rehearsal container. See scripts/test-install-bcc-media-timer.sh.
set -u
R=/rehearsal; U=$R/units; SD=$R/sysd
P=rehearsal-media; SVC=$P.service; TMR=$P.timer
export BCC_REHEARSAL=1 HOST=ip-test WP=wp UNITS=$U LOCK=$R/lock NAME_PREFIX=$P PATH=/shims:$PATH
SERVICE_SHA=$(sha256sum /work/bakata-bcc-media.service | cut -d' ' -f1); TIMER_SHA=$(sha256sum /work/bakata-bcc-media.timer | cut -d' ' -f1)
export SERVICE_SHA TIMER_SHA
fails=0; n=0
t() { n=$((n+1)); if ! eval "$1"; then fails=$((fails+1)); echo "FAIL: $2"; fi; }
mkdir -p /shims
# systemctl keeps its state in files: $SD/enabled, $SD/active, $SD/result; FAIL=<step> makes one step fail.
# Every call is logged to $SD/calls.log so the test can prove which units were named.
cat > /shims/systemctl <<'SH'
#!/bin/bash
SD=/rehearsal/sysd; mkdir -p $SD
echo "$*" >> $SD/calls.log
case "$1" in
  daemon-reload) [ "${FAIL:-}" = reload ] && exit 1; exit 0 ;;
  enable) [ "${FAIL:-}" = enable ] && exit 1; rm -f $SD/enabled-runtime; touch $SD/enabled $SD/active; exit 0 ;;
  disable) [ "${FAIL:-}" = disable ] && exit 1; rm -f $SD/enabled; [[ "$*" == *--now* ]] && rm -f $SD/active; exit 0 ;;
  stop) [[ "$2" == *.timer ]] && rm -f $SD/active; exit 0 ;;
  start) [[ "$2" == *.timer ]] && { rm -f $SD/timer-failed; touch $SD/active; exit 0; }
         [ "${FAIL:-}" = slow ] && sleep 4
         [ "${FAIL:-}" = timerdown ] && rm -f $SD/active   # the service succeeds but the timer is no longer active
         if [ "${FAIL:-}" = run ]; then echo failed > $SD/result; exit 1; fi
         if [ "${FAIL:-}" = result ]; then echo failed > $SD/result; exit 0; fi # start returned 0 but the run did not end in success
         echo success > $SD/result; exit 0 ;;
  show) if [ "$3" = LoadState ]; then
          [ -e /rehearsal/.blind ] && exit 1
          if [ -e /rehearsal/units/${@: -1} ]; then echo loaded; else echo not-found; fi
        else cat $SD/result 2>/dev/null || echo none; fi
        exit 0 ;;
  is-active) [ -e /rehearsal/.blind ] && exit 1   # systemd does not answer: no output at all
             [[ "$2" == *.service ]] && { [ "${FAIL:-}" = svcactive ] && { echo active; exit 0; }; echo inactive; exit 3; }
             [ -z "${TIMER_TRANSITION:-}" ] || { echo "$TIMER_TRANSITION"; exit 3; }
             [ -e $SD/active ] && { echo active; exit 0; }
             [ -e $SD/timer-failed ] && { echo failed; exit 3; }; echo inactive; exit 3 ;;
  is-enabled) [ -e /rehearsal/.blind ] && exit 1
              [ -e $SD/enabled ] && { echo enabled; exit 0; }
              [ -e $SD/enabled-runtime ] && { echo enabled-runtime; exit 0; }
              if [ ! -e /rehearsal/units/$2 ]; then echo 'unit file does not exist' >&2; exit 1; fi
              echo disabled; exit 1 ;;
esac
exit 0
SH
cat > /shims/systemd-analyze <<'SH'
#!/bin/bash
[ "${FAIL:-}" = lint ] && { echo "unit has a syntax error" >&2; exit 1; }; exit 0
SH
cat > /shims/docker <<'SH'
#!/bin/bash
echo "$*" >> /rehearsal/docker.log
[ "${FAIL:-}" = nowp ] && { echo false; exit 0; }
echo true; exit 0
SH
cat > /shims/curl <<'SH'
#!/bin/bash
if [ "${FAIL:-}" = login ] && [ ! -e /rehearsal/.did-login ]; then touch /rehearsal/.did-login; printf 'x\n500'; else printf 'x\n200'; fi
SH
cat > /shims/rm <<'SH'
#!/bin/bash
# FAIL=rmtimer: removing the timer unit fails (read-only filesystem)
[ "${FAIL:-}" = rmtimer ] && [[ "$*" == */rehearsal-media.timer* ]] && { echo "rm: cannot remove" >&2; exit 1; }
exec /bin/rm "$@"
SH
cat > /shims/mv <<'SH'
#!/bin/bash
# FAIL=mvtimer: publishing the timer unit fails (full disk, read-only /etc/systemd/system)
[ "${FAIL:-}" = mvtimer ] && [[ "${@: -1}" == */rehearsal-media.timer ]] && { echo "mv: cannot move" >&2; exit 1; }
exec /bin/mv "$@"
SH
chmod +x /shims/*
# The WP-Cron units are placed beside the media ones in every run: they must come out byte-identical.
fresh() { rm -rf $R; mkdir -p $U $SD $R/pkg; cp /work/install-bcc-media-timer.sh /work/bakata-bcc-media.service /work/bakata-bcc-media.timer $R/pkg/
  cp /work/bakata-wp-cron.service /work/bakata-wp-cron.timer $U/; touch $SD/wpcron-enabled; unset FAIL; }
WPSUM=$(cat /work/bakata-wp-cron.service /work/bakata-wp-cron.timer | sha256sum)
wpcron_intact() { [ "$(cat $U/bakata-wp-cron.service $U/bakata-wp-cron.timer | sha256sum)" = "$WPSUM" ] && [ -e $SD/wpcron-enabled ] \
  && ! grep -q 'wp-cron' $SD/calls.log 2>/dev/null && ! grep -qi 'cron' $R/docker.log 2>/dev/null; }
run() { OUT=$R/out.txt; bash $R/pkg/install-bcc-media-timer.sh "$@" >"$OUT" 2>&1; RC=$?; }
staged() { ls -A $U | grep -q '\.tmp'; }
pristine() { ! staged && [ ! -e $U/$SVC ] && [ ! -e $U/$TMR ] && [ ! -e $SD/enabled ] && [ ! -e $SD/active ]; }

# Pins and the frozen units
t '[ "$SERVICE_SHA" = 7782dac5d0d8728f58ef81c474abdbcd0479c7e388611788aaded27bd355417f ]' "service unit hash is the reviewed one"
t '[ "$TIMER_SHA" = 6734e6ef24dc3334ae0238bfe7d76c830f87e34ab6766abd0db650317dfa2bb6 ]' "timer unit hash is the reviewed one"
t '[ "$(grep -m1 "^  SERVICE_SHA=" /work/install-bcc-media-timer.sh | cut -d= -f2)" = "$SERVICE_SHA" ] && [ "$(grep -m1 "^  TIMER_SHA=" /work/install-bcc-media-timer.sh | cut -d= -f2)" = "$TIMER_SHA" ]' "the installer pins exactly the units next to it"
t '[ "$(sha256sum /work/bakata-wp-cron.service | cut -d" " -f1)" = 3d46338062335a9d5b83177768f0d9f7ed3e168087e300d4c5840127096a7bd6 ] && [ "$(sha256sum /work/bakata-wp-cron.timer | cut -d" " -f1)" = 839708c5ad779eb63561c509b523bd8c754286b5776e2543db2f74540251bc90 ]' "the WP-Cron units are the ones the WP-Cron installer pins"
t 'grep -q "^  SERVICE_SHA=3d46338062335a9d5b83177768f0d9f7ed3e168087e300d4c5840127096a7bd6$" /work/install-wp-cron-timer.sh && ! grep -i "^ExecStart" /work/bakata-bcc-media.service | grep -qi "cron"' "the media service command does not name or invoke wp-cron"

fresh; run --check
t '[ $RC = 0 ] && grep -q "not installed" $OUT && grep -q "package: pinned versions, lint ok" $OUT && pristine && wpcron_intact' "check reports not installed and changes nothing"
t '! grep -Eq "^(enable|disable|start|stop|daemon-reload)" $SD/calls.log 2>/dev/null' "check issues no mutating systemctl command"
fresh; run --apply; before=$(sha256sum $U/$SVC $U/$TMR); mark=$(wc -l < $SD/calls.log); run --check
t '[ $RC = 0 ] && grep -q "already applied" $OUT && [ "$before" = "$(sha256sum $U/$SVC $U/$TMR)" ]' "check on an applied install is a no-op"
t '! tail -n +$((mark+1)) $SD/calls.log | grep -Eq "^(enable|disable|start|stop|daemon-reload)"' "check on an applied install issues no mutating systemctl command"
fresh; run --apply
t '[ $RC = 0 ] && cmp -s $U/$SVC /work/bakata-bcc-media.service && cmp -s $U/$TMR /work/bakata-bcc-media.timer' "apply installs both units (rc=$RC)"
t '[ "$(stat -c %a:%u $U/$SVC)" = 644:0 ] && [ -e $SD/enabled ] && [ -e $SD/active ] && [ "$(cat $SD/result)" = success ]' "units are 644 root, timer enabled and active, the service ran once and succeeded"
t '! staged' "no staging file left in the units directory"
t 'grep -q "no-ops" $OUT' "apply says an older release without the media CLI only no-ops"
t 'grep -q "^start $SVC$" $SD/calls.log && [ "$(grep -c "^start " $SD/calls.log)" = 1 ] && wpcron_intact' "the service ran exactly once, and nothing named or ran bakata-wp-cron"
t '! grep -q "exec" $R/docker.log' "the installer never runs a command in the container"
run --apply; t '[ $RC = 0 ] && grep -q "already applied" $OUT' "second apply changes nothing"
run --check; t 'grep -q "already applied" $OUT' "check says already applied"
# S4: present units and an active timer do not prove an earlier apply passed its checks.
for f in result login; do
  fresh; run --apply; before=$(sha256sum $U/$SVC $U/$TMR); export FAIL=$f; run --apply; unset FAIL
  t '[ $RC = 1 ] && ! grep -q "already applied" $OUT && [ -e $SD/enabled ] && [ -e $SD/active ] && [ "$(sha256sum $U/$SVC $U/$TMR)" = "$before" ] && ! staged && wpcron_intact' "a retry on a present install repeats the $f check (rc=$RC)"
done
# S2: a failed repair leaves a previously running timer running, whatever its boot enablement was.
for boot in enabled disabled; do
  fresh; run --apply; rm -f $U/$SVC; [ $boot = enabled ] || rm -f $SD/enabled; export FAIL=login; run --apply; unset FAIL
  t '[ $RC = 1 ] && [ -e $SD/active ] && [ ! -e $U/$SVC ] && cmp -s $U/$TMR /work/bakata-bcc-media.timer && ! staged && wpcron_intact' "a failed repair keeps the running timer ($boot)"
  t "[ $boot = enabled ] && [ -e $SD/enabled ] || { [ $boot = disabled ] && [ ! -e $SD/enabled ]; }" "a failed repair keeps boot enablement ($boot)"
done
for f in lint reload enable run result login mvtimer timerdown; do
  fresh; export FAIL=$f; run --apply; rc=$RC; unset FAIL
  case $f in lint) want=5; t 'pristine && wpcron_intact' "failure at $f touches nothing";; *) want=1; t 'pristine && wpcron_intact' "failure at $f leaves no units and no timer";; esac
  t "[ $rc = $want ]" "failure at $f exits $want (rc=$rc)"
done
fresh; export FAIL=timerdown; run --apply; unset FAIL
t 'grep -q "timer is not enabled and active" $OUT' "an inactive timer after the first run is reported as such"
fresh; export FAIL=nowp; run --apply; unset FAIL
t '[ $RC = 2 ] && pristine && grep -q "not running" $OUT && ! grep -q "^start" $SD/calls.log 2>/dev/null' "without a running WordPress container nothing is installed or started"
fresh; cp /work/bakata-bcc-media.service $U/$SVC; export FAIL=login; run --apply; unset FAIL
t '[ $RC = 1 ] && cmp -s $U/$SVC /work/bakata-bcc-media.service && [ ! -e $U/$TMR ] && [ ! -e $SD/active ] && ! staged' "a failed retry keeps the unit that was already there and removes only what it installed"
fresh; run --apply; rm -f $SD/active; before=$(sha256sum $U/$SVC $U/$TMR)
export FAIL=login; run --apply; unset FAIL
t '[ $RC = 1 ] && [ "$(<"$OUT")" = $'"'"'undoing what this run installed\nlogin answered 500'"'"' ] && [ -e $SD/enabled ] && [ ! -e $SD/active ] && [ "$(sha256sum $U/$SVC $U/$TMR)" = "$before" ] && ! staged && wpcron_intact' "a failed retry preserves the enabled but inactive timer"
for transition in activating deactivating; do
  fresh; run --apply; before=$(sha256sum $U/$SVC $U/$TMR); mark=$(wc -l < $SD/calls.log)
  TIMER_TRANSITION=$transition bash $R/pkg/install-bcc-media-timer.sh --apply >$R/stdout 2>$R/stderr; RC=$?
  t '[ "$RC" = 2 ] && [ ! -s "$R/stdout" ] && cmp -s "$R/stderr" <(printf "%s\n" "cannot verify an inactive timer before retry; nothing changed") && ! tail -n +$((mark+1)) "$SD/calls.log" | grep -Eq "^(enable|disable|start|stop|daemon-reload)" && [ -e "$SD/enabled" ] && [ -e "$SD/active" ] && [ "$(sha256sum $U/$SVC $U/$TMR)" = "$before" ] && ! staged && wpcron_intact' "apply rejects $transition without changing its diagnostic or units"
done
for failure in recovered login; do
  fresh; run --apply; rm -f $SD/active; touch $SD/timer-failed
  before=$(sha256sum $U/$SVC $U/$TMR); mark=$(wc -l < $SD/calls.log)
  export FAIL=$failure; run --apply; unset FAIL
  if [ "$failure" = recovered ]; then
    t '[ "$RC" = 0 ] && [ "$(<"$OUT")" = "applied: the media timer runs every minute and the first run succeeded (a release without bin/bcc-media.php only no-ops)" ] && [ -e $SD/active ]' "apply recovers an enabled failed timer"
  else
    t '[ "$RC" = 1 ] && [ "$(<"$OUT")" = $'"'"'undoing what this run installed\nlogin answered 500'"'"' ] && [ ! -e $SD/active ]' "apply stops the recovered timer if the login check fails"
  fi
  t '[ -e $SD/enabled ] && [ ! -e $SD/timer-failed ] && [ "$(sha256sum $U/$SVC $U/$TMR)" = "$before" ] && tail -n +$((mark+1)) $SD/calls.log | grep -qx "start $TMR" && ! tail -n +$((mark+1)) $SD/calls.log | grep -Eq "^(enable|disable) " && ! staged && wpcron_intact' "retry from failed preserves enablement, pinned units and WP-Cron ($failure)"
done
for state in active inactive; do
  fresh; run --apply; mv $SD/enabled $SD/enabled-runtime; [ "$state" = active ] || rm -f $SD/active
  before=$(sha256sum $U/$SVC $U/$TMR); run --apply
  t '[ "$RC" = 0 ] && grep -qx "applied: the media timer runs every minute and the first run succeeded (a release without bin/bcc-media.php only no-ops)" "$OUT" && [ -e $SD/enabled ] && [ ! -e $SD/enabled-runtime ] && [ -e $SD/active ] && [ "$(sha256sum $U/$SVC $U/$TMR)" = "$before" ] && ! staged && wpcron_intact' "apply persists runtime-only enablement ($state)"
done
fresh; run --apply; rm -f $U/$SVC; run --apply
t '[ "$RC" = 0 ] && grep -qx "applied: the media timer runs every minute and the first run succeeded (a release without bin/bcc-media.php only no-ops)" "$OUT" && [ -e $SD/enabled ] && [ -e $SD/active ] && cmp -s $U/$SVC /work/bakata-bcc-media.service && cmp -s $U/$TMR /work/bakata-bcc-media.timer && ! staged && wpcron_intact' "apply repairs a missing service beside an active enabled timer"
fresh; run --apply; before=$(sha256sum $U/$SVC $U/$TMR); export FAIL=disable
bash $R/pkg/install-bcc-media-timer.sh --rollback >$R/stdout 2>$R/stderr; RC=$?; unset FAIL
t '[ "$RC" = 1 ] && [ ! -s "$R/stdout" ] && cmp -s "$R/stderr" <(printf "%s\n" "undoing what this run installed" "the timer or the service is still enabled or active (or systemd did not answer); the units were left in place, run --rollback again") && [ -e $SD/enabled ] && [ "$(sha256sum $U/$SVC $U/$TMR)" = "$before" ] && ! staged && wpcron_intact' "failed rollback keeps the units and original retry instruction"
fresh; run --apply; touch $R/.blind; run --rollback; rm -f $R/.blind
t '[ $RC = 1 ] && [ -e $U/$TMR ]' "rollback does not trust a systemd that gives no answer: it exits 1 and keeps the units"
fresh; run --apply; export FAIL=svcactive; run --rollback; unset FAIL
t '[ $RC = 1 ] && grep -q "still" $OUT && [ -e $U/$SVC ]' "rollback does not claim success while the service is still running"
fresh; run --apply; export FAIL=rmtimer; run --rollback; unset FAIL
t '[ $RC != 0 ] && ! grep -q "^removed" $OUT' "rollback does not print success when a unit file could not be removed"
fresh; run --apply; rm -f $SD/active; run --check
t 'grep -q "installed, but the timer is not active" $OUT' "check tells apart installed-but-inactive from not installed"
fresh; echo "# edited by hand" > $U/$SVC; b=$(sha256sum $U/$SVC | cut -d' ' -f1); run --apply
t '[ $RC = 2 ] && [ "$(sha256sum $U/$SVC | cut -d" " -f1)" = "$b" ] && [ ! -e $U/$TMR ] && grep -q "different" $OUT' "a different installed unit stops the run, untouched"
fresh; echo "# edited by hand" > $U/$SVC; run --check; t '[ $RC = 0 ] && grep -q "DIFFERENT" $OUT && grep -q "changed" $OUT' "check flags a different unit and changes nothing"
fresh; echo "# tampered" >> $R/pkg/bakata-bcc-media.timer; run --apply; t '[ $RC = 2 ] && pristine' "a package that does not match the pins is refused"
fresh; rm -f $R/pkg/bakata-bcc-media.timer; run --apply; t '[ $RC = 2 ] && pristine && grep -q "not next to" $OUT' "missing package units are refused, nothing installed"
fresh; rm -f $R/pkg/bakata-bcc-media.service; run --check; t '[ $RC = 0 ] && grep -q "does NOT match the pins" $OUT' "check on a package with missing units reports it and exits 0"
fresh; cp /work/bakata-bcc-media.service $U/$SVC; run --apply
t '[ $RC = 0 ] && [ -e $SD/active ] && cmp -s $U/$TMR /work/bakata-bcc-media.timer' "an interrupted install (service copied, nothing else) is completed by a retry"
fresh; cp /work/bakata-bcc-media.service /work/bakata-bcc-media.timer $U/; prod_before=$(sha256sum $U/bakata-bcc-media.service $U/bakata-bcc-media.timer)
run --apply; prod_after_apply=$(sha256sum $U/bakata-bcc-media.service $U/bakata-bcc-media.timer)
run --rollback; prod_after_rollback=$(sha256sum $U/bakata-bcc-media.service $U/bakata-bcc-media.timer)
t '[ $RC = 0 ] && [ "$prod_before" = "$prod_after_apply" ] && [ "$prod_before" = "$prod_after_rollback" ]' "production-named media units in the units directory are untouched by a rehearsal"
t '! grep -q "^.*bakata-bcc-media\.\(service\|timer\)" $SD/calls.log' "the rehearsal never names a production media unit"
fresh; run --apply; run --rollback
t '[ $RC = 0 ] && pristine && wpcron_intact && grep -q "^disable --now $TMR$" $SD/calls.log && grep -q "^stop $SVC$" $SD/calls.log' "rollback stops, then removes, only the media units and leaves bakata-wp-cron untouched"
t 'grep -q "launcher only" $OUT' "rollback message says it removes the launcher only, not that the queue was drained"
run --rollback
t '[ $RC = 0 ] && pristine && wpcron_intact && [ "$(<"$OUT")" = $'"'"'undoing what this run installed\nremoved: the media timer and service are removed (the launcher only; queued attachments stay queued)'"'"' ]' "repeating rollback succeeds with no timer installed"
fresh; run --apply; echo "# edited" >> $U/$TMR; run --rollback
t '[ $RC = 2 ] && [ -e $U/$SVC ]' "rollback refuses to remove units that were edited by hand"
fresh; HOST=other run --check; t '[ $RC = 2 ] && grep -q "wrong host" $OUT' "wrong host is refused"
fresh; NAME_PREFIX=bakata-bcc-media run --check; t '[ $RC = 2 ] && grep -q "rehearsal NAME_PREFIX" $OUT' "a rehearsal cannot use the production unit names"
fresh; NAME_PREFIX='rehearsal-../../escape' run --check; t '[ $RC = 2 ] && grep -q "invalid characters" $OUT' "a rehearsal NAME_PREFIX cannot traverse out of the units directory"
fresh; UNITS=/etc/systemd/system run --check; t '[ $RC = 2 ] && grep -q "must not use /etc/systemd/system" $OUT' "a rehearsal cannot target the real systemd directory"
fresh; mkdir -p /etc/systemd/system; rm -rf $U; ln -s /etc/systemd/system $U; run --check
t '[ $RC = 2 ] && grep -q "must not use /etc/systemd/system" $OUT' "a rehearsal cannot reach the real systemd directory through a symlink"
fresh; OUT=$R/out.txt; env -u NAME_PREFIX bash $R/pkg/install-bcc-media-timer.sh --check >$OUT 2>&1; RC=$?; t '[ $RC != 0 ] && pristine' "a rehearsal without NAME_PREFIX fails"
fresh; run --bogus; t '[ $RC = 2 ]' "unknown mode is a usage error"
fresh; export FAIL=slow; bash $R/pkg/install-bcc-media-timer.sh --apply >$R/first.txt 2>&1 & first=$!; sleep 1; run --apply
t '[ $RC = 6 ]' "a second run at the same time stops with exit 6"
wait $first 2>/dev/null; unset FAIL
echo "rehearsal: $((n-fails))/$n checks passed"; [ "$fails" = 0 ]
