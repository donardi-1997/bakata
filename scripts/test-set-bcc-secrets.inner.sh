#!/bin/bash
# Runs INSIDE the rehearsal container. See scripts/test-set-bcc-secrets.sh.
set -u
S=/work/set-bcc-secrets.sh
R=/rehearsal
export BCC_REHEARSAL=1 HOST=ip-test WP=wp VOL=$R/data STATE=$R/state LOCK=$R/lock PATH=/shims:$PATH
ACC='tok_ACCESS-1234567890'; APP='appsecret1234567890abcdef'; VER='verify-me-2026-abc'
fails=0; n=0
ok() { n=$((n+1)); if [ "$1" = 0 ]; then :; else fails=$((fails+1)); echo "FAIL: $2"; fi; }
t() { if eval "$1"; then ok 0 "$2"; else ok 1 "$2"; fi; }

mkdir -p /shims
cat > /shims/docker <<'SH'
#!/bin/bash
# exec [-u user] [-i] WP cmd...
shift; [ "$1" = "-u" ] && shift 2; [ "$1" = "-i" ] && shift; shift
case "$1" in
  php) shift
    if [ "$1 ${2:-}" = "-l /var/www/html/wp-config.php" ]; then
      if [ "${FAIL:-}" = postlint ] && [ ! -e /rehearsal/.did-postlint ]; then touch /rehearsal/.did-postlint; echo "PHP Parse error" >&2; exit 255; fi
      exec php -l "$VOL/wp-config.php"
    fi
    c=$(cat); if [ "${FAIL:-}" = candlint ] && grep -q BAKATA_BCC <<<"$c"; then echo "PHP Parse error" >&2; exit 255; fi
    exec php -l <<<"$c" ;;
  apache2ctl|apache2)
    if [ "${FAIL:-}" = slow ]; then sleep 4; exit 0; fi
    if [ "${FAIL:-}" = graceful ]; then k=$(cat /rehearsal/.gcount 2>/dev/null || echo 0); echo $((k+1)) > /rehearsal/.gcount; [ "$k" -ge 2 ] || exit 1; fi
    exit 0 ;;
  printenv) case " ${FAKE_ENV:-} " in *" $2 "*) echo "x"; exit 0;; esac; exit 1 ;;
esac
exit 0
SH
cat > /shims/curl <<'SH'
#!/bin/bash
if [ "${FAIL:-}" = login ] && [ ! -e /rehearsal/.did-login ]; then touch /rehearsal/.did-login; echo 500; exit 0; fi
echo 200
SH
chmod +x /shims/docker /shims/curl

fresh() {
  rm -rf $R; mkdir -p $VOL $STATE
  cat > $VOL/wp-config.php <<'PHP'
<?php
define('DB_NAME', 'x');
define('BAKATA_COMMERCE_PROXY_CONFIG', '/run/c/config.json');
$table_prefix = 'wp_';
/* That's all, stop editing! Happy publishing. */
require_once ABSPATH . 'wp-settings.php';
PHP
  chmod 644 $VOL/wp-config.php; chown 33:33 $VOL/wp-config.php
  unset FAIL FAKE_ENV
}
sha() { sha256sum $VOL/wp-config.php | cut -d' ' -f1; }
three() { printf '%s\n' "$ACC" "$ACC" "$APP" "$APP" "$VER" "$VER"; }
run() { local mode=$1; shift; OUT=$R/out.txt; bash "$S" "$mode" "$@" >"$OUT" 2>&1; RC=$?; }
leak() { ! grep -rqF -e "$ACC" -e "$APP" -e "$VER" "$R/out.txt" "$STATE" 2>/dev/null; }

# 1. check: read-only, names only
fresh; before=$(sha); run --check
t '[ $RC = 0 ] && [ "$(sha)" = "$before" ] && grep -q "BAKATA_BCC_HASH_KEY *missing" $OUT && [ ! -d $STATE/x ]' "check changes nothing and reports missing"
fresh; export FAKE_ENV="BAKATA_BCC_APP_SECRET"; run --check
t 'grep -q "BAKATA_BCC_APP_SECRET *in-container-env" $OUT' "check sees a value that comes from the container environment"
unset FAKE_ENV

# 2. apply: success, mode and owner kept, nothing leaks, key generated and not shown
fresh; three | { run --apply; }; three > $R/in.txt; run --apply < $R/in.txt
t '[ $RC = 0 ]' "apply succeeds (rc=$RC)"
t 'grep -qE "^define\(.BAKATA_BCC_HASH_KEY., .[0-9a-f]{64}.\);" $VOL/wp-config.php' "hash key generated (64 hex)"
t 'grep -qF "define('"'"'BAKATA_BCC_ACCESS_TOKEN'"'"', '"'"'$ACC'"'"');" $VOL/wp-config.php && grep -qF "$APP" $VOL/wp-config.php && grep -qF "$VER" $VOL/wp-config.php' "the three secrets are in wp-config.php"
t 'php -l $VOL/wp-config.php >/dev/null && [ "$(stat -c %a:%u:%g $VOL/wp-config.php)" = "644:33:33" ]' "file lints; mode and owner kept"
t 'leak && ! grep -qE "[0-9a-f]{64}" $OUT' "no secret value and no key in the output or in the backups"
t '[ -z "$(ls -A $STATE)" ]' "the backup is deleted once every check passed: no copy of any credential stays"
t '[ ! -e $VOL/../.wp-config.bcc-candidate.php ]' "no staging file left behind"

# 3. repeat: idempotent, never overwrites, asks nothing
after=$(sha); run --apply </dev/null
t '[ $RC = 0 ] && [ "$(sha)" = "$after" ] && grep -q "nothing to add" $OUT' "second apply changes nothing"

# 4. skip, mismatch and invalid input
fresh; printf '\n%s\n%s\n%s\n%s\n' "$APP" "$APP" "$VER" "$VER" > $R/in.txt; run --apply < $R/in.txt
t '[ $RC = 0 ] && ! grep -q BAKATA_BCC_ACCESS_TOKEN $VOL/wp-config.php && grep -q BAKATA_BCC_APP_SECRET $VOL/wp-config.php' "Enter skips one secret"
fresh; printf '%s\n%s\n%s\n%s\n\n\n' "$ACC" "WRONGWRONG1234" "$ACC" "$ACC" > $R/in.txt; run --apply < $R/in.txt
t 'grep -q "they differ" $OUT && grep -q "BAKATA_BCC_ACCESS_TOKEN.*$ACC" $VOL/wp-config.php && leak' "a mismatch is asked again, then accepted"
fresh; printf '%s\n%s\n%s\n%s\n\n\n' "bad value;rm -rf" "bad value;rm -rf" "$ACC" "$ACC" > $R/in.txt; run --apply < $R/in.txt
t 'grep -q "only letters" $OUT && ! grep -q "rm -rf" $VOL/wp-config.php' "characters outside the allowed set are refused"

# 5. each failed check restores the original file
for f in candlint postlint graceful login; do
  fresh; before=$(sha); export FAIL=$f; three > $R/in.txt; run --apply < $R/in.txt; rc=$RC; unset FAIL
  case $f in candlint) want=5;; *) want=1;; esac
  t '[ $rc = $want ] && [ "$(sha)" = "$before" ] && leak' "failure at $f: exit $want, wp-config.php restored, nothing leaked (rc=$rc)"
  t 'php -l $VOL/wp-config.php >/dev/null && [ ! -e $VOL/../.wp-config.bcc-candidate.php ] && [ ! -e $VOL/../.wp-config.bcc-rollback.php ] && [ -z "$(ls -A $STATE)" ]' "failure at $f leaves a valid file, no staging files and no backup copy"
done
fresh; sed -i "s#/\* That's all, stop editing!#/* other#" $VOL/wp-config.php; before=$(sha); three > $R/in.txt; run --apply < $R/in.txt
t '[ $RC = 5 ] && [ "$(sha)" = "$before" ] && leak' "no anchor in wp-config.php: refused, unchanged"

# 6. existing constants are kept; replace-token touches only the token
fresh; three > $R/in.txt; run --apply < $R/in.txt; key=$(grep -o "define('BAKATA_BCC_HASH_KEY'[^;]*" $VOL/wp-config.php)
NEW='tok_NEW-ACCESS-0987654321'; printf '%s\n%s\n' "$NEW" "$NEW" > $R/in.txt; run --replace-token < $R/in.txt
t '[ $RC = 0 ] && grep -qF "$NEW" $VOL/wp-config.php && ! grep -qF "$ACC" $VOL/wp-config.php && grep -qF "$APP" $VOL/wp-config.php && [ "$(grep -o "define('"'"'BAKATA_BCC_HASH_KEY'"'"'[^;]*" $VOL/wp-config.php)" = "$key" ]' "replace-token swaps only the token; the key and the rest stay"
t '[ "$(grep -c "BAKATA_BCC_ACCESS_TOKEN" $VOL/wp-config.php)" = 1 ]' "still one token line"

# 7. rotation leaves no copy of the old credentials; there is no manual rollback; odd forms are not guessed
t '[ -z "$(ls -A $STATE)" ] && leak' "after a rotation no backup holds the old credentials"
run --rollback --confirm; t '[ $RC = 2 ]' "there is no manual rollback mode"
H=$(printf 'a%.0s' $(seq 64)); old_hash="define('BAKATA_BCC_HASH_KEY', '$H');"
fresh; sed -i "s#^\$table_prefix#define(\"BAKATA_BCC_ACCESS_TOKEN\", 'oldtoken1234'); $old_hash\n\$table_prefix#" $VOL/wp-config.php
printf '%s\n%s\n' "$NEW" "$NEW" > $R/in.txt; run --replace-token < $R/in.txt
t '[ $RC = 0 ] && [ "$(grep -c BAKATA_BCC_ACCESS_TOKEN $VOL/wp-config.php)" = 1 ] && grep -qF "$NEW" $VOL/wp-config.php && grep -qF "$old_hash" $VOL/wp-config.php' "a double-quoted token on the same line as the key is replaced, and the key stays"
fresh; sed -i "s#^\$table_prefix#// define('BAKATA_BCC_ACCESS_TOKEN', 'oldcomment123');\ndefine('BAKATA_BCC_ACCESS_TOKEN', 'oldtoken1234');\n\$table_prefix#" $VOL/wp-config.php
printf '%s\n%s\n' "$NEW" "$NEW" > $R/in.txt; run --replace-token < $R/in.txt
t '[ $RC = 0 ] && grep -qF "$NEW" $VOL/wp-config.php && grep -qF "// define(" $VOL/wp-config.php && [ "$(grep -vE "^[[:space:]]*//" $VOL/wp-config.php | grep -c BAKATA_BCC_ACCESS_TOKEN)" = 1 ]' "a commented-out definition is neither counted nor touched when the token is rotated"
fresh; sed -i "s#^\$table_prefix#define('BAKATA_BCC_ACCESS_TOKEN', getenv('X'));\n\$table_prefix#" $VOL/wp-config.php; before=$(sha)
printf '%s\n%s\n' "$NEW" "$NEW" > $R/in.txt; run --replace-token < $R/in.txt
t '[ $RC = 5 ] && [ "$(sha)" = "$before" ] && [ -z "$(ls -A $STATE)" ]' "an existing definition in a form that is not simple is refused, unchanged, no backup left"

# 8. guards
fresh; HOST=other run --check; t '[ $RC = 2 ] && grep -q "wrong host" $OUT' "wrong host is refused"
fresh; chmod 666 $VOL/wp-config.php; run --check; t '[ $RC = 2 ]' "a too permissive wp-config.php is refused"
fresh; run --bogus; t '[ $RC = 2 ]' "unknown mode is a usage error"

# 9. two at once and an interruption
fresh; export FAIL=slow; three > $R/in.txt
bash "$S" --apply < $R/in.txt > $R/first.txt 2>&1 & first=$!; sleep 1
three > $R/in2.txt; run --apply < $R/in2.txt
t '[ $RC = 6 ]' "a second run at the same time stops with exit 6"
kill -TERM $first; wait $first 2>/dev/null; unset FAIL
t 'php -l $VOL/wp-config.php >/dev/null && [ ! -e $VOL/../.wp-config.bcc-candidate.php ]' "an interrupted run leaves a valid file and no staging file"
t '! grep -rqF -e "$ACC" -e "$APP" -e "$VER" $R/first.txt $STATE' "interrupted run leaked nothing"

echo "rehearsal: $((n-fails))/$n checks passed"
[ "$fails" = 0 ]
