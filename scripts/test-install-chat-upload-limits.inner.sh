#!/bin/bash
# Runs inside the production WordPress image (see test-install-chat-upload-limits.sh).
set -uo pipefail
fail(){ echo "FAIL: $1"; exit 1; }
has(){ grep -qF -- "$2" <<<"$1" || fail "expected '$2' in: $1"; }
SCRIPT=/work/infra/install-chat-upload-limits.sh
WEB=/var/www/html
mkdir -p $WEB /tmp/shim; cp -a /usr/src/wordpress/wp-admin $WEB/
DEST=$WEB/wp-admin/.htaccess
# A real receiver, once in the admin and once outside it.
printf '<?php $f=$_FILES["a"]??null; echo ($f["error"]??"none")," ",($f["size"]??0)," ",ini_get("upload_max_filesize")," ",ini_get("post_max_size");' > $WEB/wp-admin/t-upload.php
cp $WEB/wp-admin/t-upload.php $WEB/t-upload.php
apache2-foreground >/tmp/apache.log 2>&1 &
for _ in $(seq 50); do /usr/bin/curl -so /dev/null http://127.0.0.1/t-upload.php && break; sleep 0.2; done
head -c 16777216 /dev/zero > /tmp/video
upload(){ /usr/bin/curl -sS --max-time 60 -F a=@/tmp/video "http://127.0.0.1$1" | tail -n 1; }

cat > /tmp/shim/docker <<'SH'
#!/bin/bash
case $1 in
  inspect) echo "${RUNNING:-true}" ;;
  exec) shift 2; if [ -n "${FAKE_PROBE:-}" ]; then echo "$FAKE_PROBE"; else exec "$@"; fi ;;
  *) exit 64 ;;
esac
SH
cat > /tmp/shim/curl <<'SH'
#!/bin/bash
case "$*" in
  *https://bakata.store/wp-admin/admin-post.php*) wc -c > /tmp/nginx-bytes; printf '%s' "${NGINX_CODE:-403}" ;;
  *https://bakata.store/wp-login.php*)
    if [ -n "${INTERRUPT:-}" ]; then kill -TERM 0; sleep 2; fi
    printf '%s' "${LOGIN_CODE:-200}" ;;
  *https://*) exit 7 ;;
  *) exec /usr/bin/curl "$@" ;;
esac
SH
# Each of these breaks one step of the PHP probe when PROBE_FAIL names it.
cat > /tmp/shim/mktemp <<'SH'
#!/bin/bash
if [[ ${1:-} == */bakata-limits-* ]]; then
  case "${PROBE_FAIL:-}" in
    create) exit 1 ;;
    write) p=${1/XXXXXXXXXXXX/full}; ln -s /dev/full "$p"; echo "$p"; exit 0 ;;
  esac
fi
exec /usr/bin/mktemp "$@"
SH
cat > /tmp/shim/chmod <<'SH'
#!/bin/bash
[[ ${PROBE_FAIL:-} == chmod && $* == */bakata-limits-* ]] && exit 1
exec /bin/chmod "$@"
SH
cat > /tmp/shim/rm <<'SH'
#!/bin/bash
# Fails once, so the script's own cleanup can still be seen working.
if [[ ${PROBE_FAIL:-} == remove && $* == */bakata-limits-* && ! -e /tmp/rm-failed ]]; then touch /tmp/rm-failed; exit 1; fi
[[ -n ${KEEP_DEST:-} && $* == */wp-admin/.htaccess ]] && exit 1
exec /bin/rm "$@"
SH
chmod +x /tmp/shim/*
export PATH=/tmp/shim:$PATH BCC_REHEARSAL=1 HOST=ip-test WP=fake VOL=$WEB LOCK=/tmp/ops.lock
run(){ bash $SCRIPT "$@" 2>&1; }
probes(){ find $WEB/wp-admin -name 'bakata-limits-*' -o -name '.bakata-limits*' | wc -l; }
absent(){ [ ! -e "$DEST" ] && [ ! -L "$DEST" ] || fail "$1: limits file left behind"; [ "$(probes)" = 0 ] || fail "$1: temporary file left"; }

[ "$(upload /wp-admin/t-upload.php)" = "none 0 2M 8M" ] || fail "baseline is not the stock 2M/8M: $(upload /wp-admin/t-upload.php)"; echo "ok baseline rejects 16 MiB"
out=$(run) || fail "check: $out"; has "$out" "listo para aplicar"; absent check; echo "ok check writes nothing"
[ "$(cat /tmp/nginx-bytes)" -ge 17825792 ] || fail "nginx was not asked with a large body"
out=$(run --apply) || fail "apply: $out"; has "$out" "17M"; [ "$(probes)" = 0 ] || fail "probe left"
[ "$(stat -c '%a %u %g' $DEST)" = "644 $(stat -c '%u %g' $WEB/wp-admin/admin-post.php)" ] || fail "owner or mode: $(stat -c '%a %u %g' $DEST)"
[ "$(upload /wp-admin/t-upload.php)" = "0 16777216 17M 20M" ] || fail "admin upload: $(upload /wp-admin/t-upload.php)"
[ "$(upload /t-upload.php)" = "none 0 2M 8M" ] || fail "public limits changed: $(upload /t-upload.php)"
echo "ok apply: 16 MiB arrives in wp-admin, the public side keeps 2M/8M"
out=$(run) || fail "check when applied: $out"; has "$out" "verificado"; [ "$(probes)" = 0 ] || fail "check left a probe"
[ "$(cat /tmp/nginx-bytes)" -ge 17825792 ] || fail "check did not ask nginx when applied"
out=$(NGINX_CODE=413 run) && fail "check accepted a small nginx limit"; has "$out" "NO verificados"
out=$(FAKE_PROBE='2M 8M' run) && fail "check accepted limits without effect"; has "$out" "NO verificados"; has "$out" "2M 8M"
out=$(RUNNING=false FAKE_PROBE=' ' run) && fail "check accepted a stopped container"; has "$out" "NO verificados"
out=$(PROBE_FAIL=write run) && fail "check accepted a probe it could not write"; has "$out" "NO verificados"
[ -f $DEST ] && [ "$(probes)" = 0 ] || fail "check changed something"; echo "ok check verifies an applied limit"
before=$(stat -c '%i %Y' $DEST); out=$(run --apply) || fail "repeat: $out"; has "$out" "ya estaba"
[ "$before" = "$(stat -c '%i %Y' $DEST)" ] || fail "repeat rewrote the file"; echo "ok repeat"
out=$(LOGIN_CODE=500 run --apply) && fail "repeat accepted a broken login"; [ -f $DEST ] || fail "a repeat removed what an earlier run installed"; echo "ok repeat never undoes"
out=$(run --rollback) || fail "rollback: $out"; has "$out" "2M"; absent rollback
[ "$(upload /wp-admin/t-upload.php)" = "none 0 2M 8M" ] || fail "rollback did not restore"
out=$(run --rollback) || fail "second rollback: $out"; has "$out" "no estaba"; echo "ok rollback"

out=$(NGINX_CODE=413 run --apply) && fail "apply with a small nginx limit"; has "$out" "nginx"; absent nginx-413
out=$(NGINX_CODE=000 run --apply) && fail "apply with nginx unreachable"; absent nginx-000
out=$(NGINX_CODE=502 run --apply) && fail "apply with nginx 502"; absent nginx-502
out=$(LOGIN_CODE=500 run --apply) && fail "apply with broken login"; absent login
out=$(FAKE_PROBE='2M 8M' run --apply) && fail "apply without effect"; absent no-effect
out=$(INTERRUPT=1 setsid -w bash $SCRIPT --apply 2>&1) && fail "interrupted apply succeeded"; absent interrupted
echo "ok every failed check and an interruption undo the change"
for step in create write chmod remove; do
  rm -f /tmp/rm-failed; out=$(PROBE_FAIL=$step run --apply) && fail "apply with a probe $step failure"; has "$out" "ALTO"; absent "probe-$step"
done
echo "ok a probe that cannot be created, written or removed undoes the change"
# The installed file cannot be removed: after a failed check, and from the EXIT trap after an interruption.
for stop in "LOGIN_CODE=500" "INTERRUPT=1"; do
  out=$(env KEEP_DEST=1 $stop setsid -w bash $SCRIPT --apply 2>&1) && fail "apply that could not be undone succeeded ($stop)"
  has "$out" "puede seguir puesto"; [[ $out != *"siguen como antes"* ]] || fail "claimed restored ($stop): $out"
  [ -f $DEST ] && [ "$(probes)" = 0 ] || fail "unexpected files ($stop)"; /bin/rm $DEST
done
echo "ok a file that cannot be removed is never reported as restored"
out=$(RUNNING=false run --apply) && fail "apply with stopped container"; absent stopped
out=$(HOST=other run --apply) && fail "apply on another host"; has "$out" "wrong host"; absent host
out=$(flock -x $LOCK bash $SCRIPT --apply 2>&1) && fail "apply while locked"; absent locked
out=$(run --apply extra) && fail "extra argument accepted"; out=$(run --nope) && fail "unknown mode accepted"; absent usage
echo "ok refusals"

printf 'Require all denied\n' > $DEST; sum=$(sha256sum $DEST)
has "$(run)" "DISTINTO"
for mode in --apply --rollback; do out=$(run $mode) && fail "$mode over an unknown file"; [ "$sum" = "$(sha256sum $DEST)" ] || fail "$mode changed an unknown file"; done
rm $DEST; ln -s /nonexistent $DEST
for mode in --apply --rollback; do out=$(run $mode) && fail "$mode over a link"; [ -L $DEST ] || fail "$mode replaced a link"; done
rm $DEST; [ "$(probes)" = 0 ] || fail "temporary file left"
echo "ok an unknown file or a link is never touched"
echo "install-chat-upload-limits rehearsal passed."
