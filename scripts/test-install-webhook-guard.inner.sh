#!/bin/bash
# Runs INSIDE the rehearsal container. See scripts/test-install-webhook-guard.sh.
set -u
S=/work/install-webhook-guard.sh; R=/rehearsal
export BCC_REHEARSAL=1 HOST=ip-test WP=wp VOL=$R/data STATE=$R/state LOCK=$R/lock PATH=/shims:$PATH
OLD_SHA=$(sha256sum /work/old.php | cut -d' ' -f1); NEW_SHA=$(sha256sum /work/new.php | cut -d' ' -f1); export OLD_SHA NEW_SHA
fails=0; n=0
t() { n=$((n+1)); if ! eval "$1"; then fails=$((fails+1)); echo "FAIL: $2"; fi; }
mkdir -p /shims
cat > /shims/docker <<'SH'
#!/bin/bash
shift; [ "$1" = "-u" ] && shift 2; [ "$1" = "-i" ] && shift; shift
DEST=$VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php
case "$1" in
  php) shift
    if [ "$1" = "-l" ] && [ -n "${2:-}" ]; then
      if [ "${FAIL:-}" = down ]; then echo "container is down" >&2; exit 255; fi
      if [ "${FAIL:-}" = postlint ] && [ ! -e /rehearsal/.did-postlint ]; then touch /rehearsal/.did-postlint; echo "PHP Parse error" >&2; exit 255; fi
      exec php -l "$DEST"
    fi
    c=$(cat); if [ "${FAIL:-}" = down ] && ! grep -q BAKATA_MVP_WEBHOOK_ROUTE <<<"$c"; then echo "container is down" >&2; exit 255; fi
    if [ "${FAIL:-}" = candlint ] && grep -q BAKATA_MVP_WEBHOOK_ROUTE <<<"$c"; then echo "PHP Parse error" >&2; exit 255; fi
    exec php -l <<<"$c" ;;
  apache2ctl|apache2)
    if [ "${FAIL:-}" = slow ]; then sleep 4; exit 0; fi
    if [ "${FAIL:-}" = down ]; then exit 1; fi
    if [ "${FAIL:-}" = graceful ]; then k=$(cat /rehearsal/.g 2>/dev/null || echo 0); echo $((k+1)) > /rehearsal/.g; [ "$k" -ge 2 ] || exit 1; fi
    exit 0 ;;
esac
exit 0
SH
cat > /shims/curl <<'SH'
#!/bin/bash
url=${@: -1}; DEST=$VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php
new=0; grep -q BAKATA_MVP_WEBHOOK_ROUTE "$DEST" && new=1
closed='{"code":"bakata_sales_route_closed"}'
case "$url" in
  *wp-login.php) if [ "${FAIL:-}" = login ] && [ ! -e /rehearsal/.did-login ]; then touch /rehearsal/.did-login; printf 'x\n500'; else printf 'x\n200'; fi ;;
  *bakata-bcc/v1/webhook*) if [ "$new" = 1 ] && [ "${FAIL:-}" != stillclosed ]; then printf '{"code":"bakata_bcc_forbidden"}\n403'; else printf '%s\n403' "$closed"; fi ;;
  *wp/v2/users) if [ "${FAIL:-}" = usersopen ]; then printf '[]\n200'; else printf '%s\n403' "$closed"; fi ;;
  *) printf 'x\n200' ;;
esac
SH
chmod +x /shims/docker /shims/curl
fresh() { rm -rf $R; mkdir -p $VOL/wp-content/mu-plugins $STATE $R/pkg; cp /work/old.php $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php
  chown 0:0 $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php; chmod 644 $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php
  cp $S $R/pkg/install-webhook-guard.sh; cp /work/new.php $R/pkg/bakata-mvp-admin-guard.php; unset FAIL; }
sha() { sha256sum $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php | cut -d' ' -f1; }
run() { OUT=$R/out.txt; bash $R/pkg/install-webhook-guard.sh "$@" >"$OUT" 2>&1; RC=$?; }

fresh; run --check; t '[ $RC = 0 ] && grep -q "expected version" $OUT && [ "$(sha)" = "$OLD_SHA" ]' "check reports the expected version and changes nothing"
fresh; run --apply
t '[ $RC = 0 ] && [ "$(sha)" = "$NEW_SHA" ] && [ "$(stat -c %a:%u:%g $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php)" = "644:0:0" ]' "apply installs the new guard and keeps mode and owner (rc=$RC)"
t 'ls $STATE/guard.pre-webhook-*.php.sha256 >/dev/null && [ "$(sha256sum $STATE/guard.pre-webhook-*.php | cut -d" " -f1)" = "$OLD_SHA" ]' "pinned backup of the old guard"
t '[ ! -e $VOL/wp-content/mu-plugins/.bakata-guard.candidate ]' "no staging file left in mu-plugins"
run --apply; t '[ $RC = 0 ] && grep -q "already applied" $OUT && [ "$(sha)" = "$NEW_SHA" ]' "second apply changes nothing"
run --check; t 'grep -q "already applied" $OUT' "check says already applied"
for f in candlint postlint graceful login stillclosed usersopen; do
  fresh; export FAIL=$f; run --apply; rc=$RC; unset FAIL
  case $f in candlint) want=5;; *) want=1;; esac
  t '[ $rc = $want ] && [ "$(sha)" = "$OLD_SHA" ]' "failure at $f: exit $want and the old guard is back (rc=$rc)"
  t '[ ! -e $VOL/wp-content/mu-plugins/.bakata-guard.candidate ] && php -l $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php >/dev/null' "failure at $f leaves a valid file and no staging file"
done
fresh; echo "<?php // somebody edited it" > $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php; b=$(sha); run --apply
t '[ $RC = 2 ] && [ "$(sha)" = "$b" ] && grep -q "not the expected version" $OUT' "an unexpected installed guard stops the run, untouched"
fresh; echo "// tampered" >> $R/pkg/bakata-mvp-admin-guard.php; run --apply
t '[ $RC = 2 ] && [ "$(sha)" = "$OLD_SHA" ]' "a package that is not the expected guard is refused"
fresh; run --apply; echo "<?php // newer" > $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php; b=$(sha); run --rollback
t '[ $RC = 2 ] && [ "$(sha)" = "$b" ]' "rollback refuses to overwrite a guard it did not install"
fresh; export FAIL=down; run --apply; unset FAIL
t '[ "$(sha)" = "$OLD_SHA" ]' "the old guard is put back even if the container is down"
fresh; run --apply; run --rollback; t '[ $RC = 0 ] && [ "$(sha)" = "$OLD_SHA" ]' "rollback puts the old guard back"
fresh; HOST=other run --check; t '[ $RC = 2 ] && grep -q "wrong host" $OUT' "wrong host is refused"
fresh; run --bogus; t '[ $RC = 2 ]' "unknown mode is a usage error"
fresh; export FAIL=slow; bash $R/pkg/install-webhook-guard.sh --apply >$R/first.txt 2>&1 & first=$!; sleep 1; run --apply
t '[ $RC = 6 ]' "a second run at the same time stops with exit 6"
kill -TERM $first; wait $first 2>/dev/null; unset FAIL
t 'php -l $VOL/wp-content/mu-plugins/bakata-mvp-admin-guard.php >/dev/null && [ ! -e $VOL/wp-content/mu-plugins/.bakata-guard.candidate ]' "an interrupted run leaves a valid file and no staging file"
sleep 5 # the killed run's reload is an orphan that still holds the lock for a moment
run --apply; t '[ $RC = 0 ] && grep -q "verifying now" $OUT && [ -s $STATE/guard.verified ]' "after an interrupted apply a retry verifies instead of trusting the hash"
echo "rehearsal: $((n-fails))/$n checks passed"; [ "$fails" = 0 ]
