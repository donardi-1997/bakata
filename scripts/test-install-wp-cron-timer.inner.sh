#!/bin/bash
# Runs INSIDE the rehearsal container. See scripts/test-install-wp-cron-timer.sh.
set -u
R=/rehearsal; U=$R/units; SD=$R/sysd
export BCC_REHEARSAL=1 HOST=ip-test WP=wp UNITS=$U LOCK=$R/lock PATH=/shims:$PATH
SERVICE_SHA=$(sha256sum /work/bakata-wp-cron.service | cut -d' ' -f1); TIMER_SHA=$(sha256sum /work/bakata-wp-cron.timer | cut -d' ' -f1)
export SERVICE_SHA TIMER_SHA
fails=0; n=0
t() { n=$((n+1)); if ! eval "$1"; then fails=$((fails+1)); echo "FAIL: $2"; fi; }
mkdir -p /shims
# systemctl keeps its state in files: $SD/enabled, $SD/active, $SD/result; FAIL=<step> makes one step fail.
cat > /shims/systemctl <<'SH'
#!/bin/bash
SD=/rehearsal/sysd; mkdir -p $SD
case "$1" in
  daemon-reload) [ "${FAIL:-}" = reload ] && exit 1; exit 0 ;;
  enable) [ "${FAIL:-}" = enable ] && exit 1; touch $SD/enabled $SD/active; exit 0 ;;
  disable) [ "${FAIL:-}" = disable ] && exit 1; rm -f $SD/enabled $SD/active; exit 0 ;;
  stop) exit 0 ;;
  start) [ "${FAIL:-}" = slow ] && sleep 4
         if [ "${FAIL:-}" = run ]; then echo failed > $SD/result; exit 1; fi
         if [ "${FAIL:-}" = result ]; then echo failed > $SD/result; exit 0; fi # start returned 0 but the run did not end in success
         echo success > $SD/result; exit 0 ;;
  show) cat $SD/result 2>/dev/null || echo none; exit 0 ;;
  is-active) [ -e /rehearsal/.blind ] && exit 1   # systemd does not answer: no output at all
             [ "$2" = bakata-wp-cron.service ] && { [ "${FAIL:-}" = svcactive ] && { echo active; exit 0; }; echo inactive; exit 3; }
             [ -e $SD/active ] && { echo active; exit 0; }; echo inactive; exit 3 ;;
  is-enabled) [ -e /rehearsal/.blind ] && exit 1
              [ -e $SD/enabled ] && { echo enabled; exit 0; }; echo disabled; exit 1 ;;
esac
exit 0
SH
cat > /shims/systemd-analyze <<'SH'
#!/bin/bash
[ "${FAIL:-}" = lint ] && { echo "unit has a syntax error" >&2; exit 1; }; exit 0
SH
cat > /shims/docker <<'SH'
#!/bin/bash
echo true; exit 0
SH
cat > /shims/curl <<'SH'
#!/bin/bash
if [ "${FAIL:-}" = login ] && [ ! -e /rehearsal/.did-login ]; then touch /rehearsal/.did-login; printf 'x\n500'; else printf 'x\n200'; fi
SH
cat > /shims/rm <<'SH'
#!/bin/bash
# FAIL=rmtimer: removing the timer unit fails (read-only filesystem)
[ "${FAIL:-}" = rmtimer ] && [[ "$*" == */bakata-wp-cron.timer* ]] && { echo "rm: cannot remove" >&2; exit 1; }
exec /bin/rm "$@"
SH
cat > /shims/mv <<'SH'
#!/bin/bash
# FAIL=mvtimer: publishing the timer unit fails (full disk, read-only /etc/systemd/system)
[ "${FAIL:-}" = mvtimer ] && [[ "${@: -1}" == */bakata-wp-cron.timer ]] && { echo "mv: cannot move" >&2; exit 1; }
exec /bin/mv "$@"
SH
chmod +x /shims/*
fresh() { rm -rf $R; mkdir -p $U $SD $R/pkg; cp /work/install-wp-cron-timer.sh /work/bakata-wp-cron.service /work/bakata-wp-cron.timer $R/pkg/; unset FAIL; }
run() { OUT=$R/out.txt; bash $R/pkg/install-wp-cron-timer.sh "$@" >"$OUT" 2>&1; RC=$?; }
staged() { ls -A $U | grep -q '\.tmp'; }
pristine() { ! staged && [ ! -e $U/bakata-wp-cron.service ] && [ ! -e $U/bakata-wp-cron.timer ] && [ ! -e $SD/enabled ] && [ ! -e $SD/active ]; }

fresh; run --check; t '[ $RC = 0 ] && grep -q "not installed" $OUT && pristine' "check reports not installed and changes nothing"
fresh; run --apply
t '[ $RC = 0 ] && cmp -s $U/bakata-wp-cron.service /work/bakata-wp-cron.service && cmp -s $U/bakata-wp-cron.timer /work/bakata-wp-cron.timer' "apply installs both units (rc=$RC)"
t '[ "$(stat -c %a:%u $U/bakata-wp-cron.service)" = 644:0 ] && [ -e $SD/enabled ] && [ -e $SD/active ] && [ "$(cat $SD/result)" = success ]' "units are 644 root, timer enabled and active, the service ran once and succeeded"
t '! staged' "no staging file left in the units directory"
run --apply; t '[ $RC = 0 ] && grep -q "already applied" $OUT' "second apply changes nothing"
run --check; t 'grep -q "already applied" $OUT' "check says already applied"
for f in lint reload enable run result login mvtimer; do
  fresh; export FAIL=$f; run --apply; rc=$RC; unset FAIL
  case $f in lint) want=5; t 'pristine' "failure at $f touches nothing";; *) want=1; t 'pristine' "failure at $f leaves no units and no timer";; esac
  t "[ $rc = $want ]" "failure at $f exits $want (rc=$rc)"
done
fresh; cp /work/bakata-wp-cron.service $U/; export FAIL=login; run --apply; unset FAIL
t '[ $RC = 1 ] && cmp -s $U/bakata-wp-cron.service /work/bakata-wp-cron.service && [ ! -e $U/bakata-wp-cron.timer ] && [ ! -e $SD/active ] && ! staged' "a failed retry keeps the unit that was already there and removes only what it installed"
fresh; run --apply; export FAIL=disable; run --rollback; unset FAIL
t '[ $RC = 1 ] && grep -q "still" $OUT' "rollback does not claim success when systemd could not stop the timer"
fresh; run --apply; touch $R/.blind; run --rollback; rm -f $R/.blind
t '[ $RC = 1 ] && [ -e $U/bakata-wp-cron.timer ]' "rollback does not trust a systemd that gives no answer: it exits 1 and keeps the units"
fresh; run --apply; export FAIL=svcactive; run --rollback; unset FAIL
t '[ $RC = 1 ] && grep -q "still" $OUT' "rollback does not claim success while the service is still running"
fresh; run --apply; export FAIL=rmtimer; run --rollback; unset FAIL
t '[ $RC != 0 ] && ! grep -q "^removed" $OUT' "rollback does not print success when a unit file could not be removed"
fresh; run --apply; rm -f $SD/active; run --check
t 'grep -q "installed, but the timer is not active" $OUT' "check tells apart installed-but-inactive from not installed"
fresh; echo "# edited by hand" > $U/bakata-wp-cron.service; b=$(sha256sum $U/bakata-wp-cron.service | cut -d' ' -f1); run --apply
t '[ $RC = 2 ] && [ "$(sha256sum $U/bakata-wp-cron.service | cut -d" " -f1)" = "$b" ] && [ ! -e $U/bakata-wp-cron.timer ] && grep -q "different" $OUT' "a different installed unit stops the run, untouched"
fresh; echo "# tampered" >> $R/pkg/bakata-wp-cron.timer; run --apply; t '[ $RC = 2 ] && pristine' "a package that does not match the pins is refused"
fresh; mkdir -p $U; cp /work/bakata-wp-cron.service $U/; run --apply
t '[ $RC = 0 ] && [ -e $SD/active ] && cmp -s $U/bakata-wp-cron.timer /work/bakata-wp-cron.timer' "an interrupted install (service copied, nothing else) is completed by a retry"
fresh; run --apply; run --rollback; t '[ $RC = 0 ] && pristine' "rollback removes the units and stops the timer"
fresh; run --apply; echo "# edited" >> $U/bakata-wp-cron.timer; run --rollback
t '[ $RC = 2 ] && [ -e $U/bakata-wp-cron.service ]' "rollback refuses to remove units that were edited by hand"
fresh; HOST=other run --check; t '[ $RC = 2 ] && grep -q "wrong host" $OUT' "wrong host is refused"
fresh; run --bogus; t '[ $RC = 2 ]' "unknown mode is a usage error"
fresh; export FAIL=slow; bash $R/pkg/install-wp-cron-timer.sh --apply >$R/first.txt 2>&1 & first=$!; sleep 1; run --apply
t '[ $RC = 6 ]' "a second run at the same time stops with exit 6"
wait $first 2>/dev/null; unset FAIL
echo "rehearsal: $((n-fails))/$n checks passed"; [ "$fails" = 0 ]
