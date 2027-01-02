#!/bin/bash
# Runs inside the container (see test-install-checkout-session.sh).
set -uo pipefail
fail(){ echo "FAIL: $1"; exit 1; }
has(){ grep -qF -- "$2" <<<"$1" || fail "expected '$2' in: $1"; }
NGX=/etc/nginx
SITE=$NGX/sites-enabled/bakata-prod-mvp-admin-https.conf
REAL=$NGX/sites-available/bakata-https
mkdir -p /tmp/pkg /tmp/shim /tmp/state /etc/letsencrypt/live/bakata.store
cp /work/infra/prod4gb/install-checkout-session-redirect.sh /work/infra/nginx/bakata-prod-sales.conf /tmp/pkg/
SCRIPT=/tmp/pkg/install-checkout-session-redirect.sh
# The installed version is the new one without the marked lines; the script's pin proves it is the one before.
sed '/# WA16+/,/# WA16-/d' /tmp/pkg/bakata-prod-sales.conf > /tmp/old.conf
OLD=$(sha256sum /tmp/old.conf | cut -d' ' -f1); NEW=$(sha256sum /tmp/pkg/bakata-prod-sales.conf | cut -d' ' -f1)
grep -qxF "OLD_SHA=$OLD" $SCRIPT || fail "OLD_SHA is not the sales vhost without the marked lines"
grep -qxF "NEW_SHA=$NEW" $SCRIPT || fail "NEW_SHA is not the sales vhost of the repository"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=bakata.store -keyout /etc/letsencrypt/live/bakata.store/privkey.pem \
  -out /etc/letsencrypt/live/bakata.store/fullchain.pem 2>/dev/null || fail "certificate"
rm -f $NGX/sites-enabled/*
# The other file of the host (port 80, the login zone) and WordPress, which writes down every request it receives.
cat > $NGX/sites-enabled/bakata-prod-mvp-admin.conf <<'CONF'
limit_req_zone $binary_remote_addr zone=bakata_mvp_login:1m rate=100r/s;
log_format seen '$request_method $request_uri';
server {
    listen 127.0.0.1:8080;
    access_log /tmp/backend.log seen;
    location = /checkout/ { return 302 https://bakata.store/cart/; }
    location / { return 200 "ok"; }
}
CONF
sed -i 's/^error_log .*/error_log \/tmp\/error.log info;/' $NGX/nginx.conf
cp /tmp/old.conf $REAL; chmod 640 $REAL; ln -s $REAL $SITE
cat > /tmp/shim/systemctl <<'SH'
#!/bin/bash
[ -n "${RELOAD_FAIL:-}" ] && [ ! -e /tmp/reload-failed ] && { touch /tmp/reload-failed; exit 1; }
if [ -n "${INTERRUPT:-}" ] && [ ! -e /tmp/interrupted ]; then touch /tmp/interrupted; kill -TERM $PPID; exit 0; fi
exec nginx -s reload
SH
chmod +x /tmp/shim/systemctl
export PATH=/tmp/shim:$PATH BCC_REHEARSAL=1 HOST=ip-test SITE STATE=/tmp/state LOCK=/tmp/ops.lock SHOWCASE_LOCK=/tmp/show.lock
nginx || fail "nginx did not start"; sleep 1
run(){ rm -f /tmp/reload-failed /tmp/interrupted; bash $SCRIPT "$@" 2>&1; }
code(){ curl -sk -m 10 -o /dev/null -X "${2:-GET}" -w '%{http_code}' "https://bakata.store$1"; }
old(){ [ "$(sha256sum < $REAL | cut -d' ' -f1)" = "$OLD" ] && [ -L $SITE ] && [ "$(stat -c %a $REAL)" = 640 ] || fail "$1: not the previous file"; leftovers "$1"; }
leftovers(){ [ -z "$(find $NGX -name '.bakata-checkout.*')" ] || fail "$1: temporary file left"; }
sleep 1; [ "$(code '/checkout/?session=a.b.c')" = 404 ] || fail "baseline: the buy link should end in 404"
out=$(run) || fail "check: $out"; has "$out" "version esperada"; old check
out=$(run --verify) && fail "verify passed before applying"; has "$out" "NO responden"; old verify
echo "ok check and verify change nothing"

token=eyJ0eXAiOiJKV1QifQ.eyJ1c2VyX2lkIjoidF9TRUNSRVQifQ.c2lnbmF0dXJl-_x
out=$(run --apply) || fail "apply: $out"; has "$out" "aplicado"; leftovers apply
[ "$(sha256sum < $REAL | cut -d' ' -f1)" = "$NEW" ] && [ -L $SITE ] && [ "$(stat -c %a $REAL)" = 640 ] || fail "apply: file, link or mode"
: > /tmp/backend.log; : > /tmp/error.log
got=$(curl -sk -m 10 -o /dev/null -w '%{http_code} %{redirect_url}' "https://bakata.store/checkout/?session=$token")
[ "$got" = "302 https://bakata.store/checkout/" ] || fail "buy link: $got"
for bad in "session=$token&x=1" "x=1&session=$token" "x=1" "session=" "Session=$token" "session=$token&" "session=a%2Fb" "session=a+b" "session=a/b"; do
  [ "$(code "/checkout/?$bad")" = 404 ] || fail "not closed: $bad"
done
# limit_except refuses other methods first, as before; HEAD counts as GET for it and is closed by the argument rule.
for method in POST PUT; do [ "$(code "/checkout/?session=$token" $method)" = 403 ] || fail "$method with a session is not refused"; done
[ "$(curl -skI -o /dev/null -w '%{http_code}' "https://bakata.store/checkout/?session=$token")" = 404 ] || fail "HEAD with a session"
grep -q session /tmp/backend.log && fail "a session address reached WordPress"
grep -qE 'session=|TRUNSRVQ' /tmp/error.log && fail "the token is in the error log"
[ "$(code /checkout/)" = 302 ] && grep -qxF "GET /checkout/" /tmp/backend.log || fail "the clean page does not reach WordPress"
[ "$(code '/cart/?x=1')" = 404 ] && [ "$(code /checkout/order-pay/1/)" = 302 ] || fail "other paths changed"
out=$(run --apply) || fail "repeat: $out"; has "$out" "ya estaba"
out=$(run --verify) || fail "verify: $out"; has "$out" "verificado"
out=$(run) || fail "check applied: $out"; has "$out" "ya aplicado"
echo "ok apply: only the session address goes on; WordPress and the logs never see the token; repeat"
out=$(run --rollback) || fail "rollback: $out"; sleep 1; old rollback; [ "$(code '/checkout/?session=a.b.c')" = 404 ] || fail "rollback: still redirecting"
out=$(run --rollback) || fail "second rollback: $out"; has "$out" "no estaba"; echo "ok rollback"
# A rollback whose reload failed leaves the old file on disk and the redirect live: the retry has to finish it.
out=$(run --apply) || fail "apply again: $out"; sleep 1
out=$(RELOAD_FAIL=1 run --rollback) && fail "rollback with a failed reload"; has "$out" "ALTO"; old rollback-reload
[ "$(code '/checkout/?session=a.b.c')" = 302 ] || fail "rehearsal: the redirect should still be served"
out=$(run --rollback) || fail "retried rollback: $out"; [ "$(code '/checkout/?session=a.b.c')" = 404 ] || fail "retried rollback: still redirecting: $out"
old retried-rollback; echo "ok rollback retried after a failed reload"

out=$(RELOAD_FAIL=1 run --apply) && fail "apply with a failed reload"; has "$out" "ALTO"; old reload
out=$(INTERRUPT=1 run --apply) && fail "interrupted apply succeeded"; has "$out" "ALTO"; old interrupted
sed -i "s/return 302 https:\/\/bakata.store\/cart\/;/return 500;/" $NGX/sites-enabled/bakata-prod-mvp-admin.conf; nginx -s reload; sleep 1
out=$(run --apply) && fail "apply with a failed check"; has "$out" "no responden como deben: /checkout/"; has "$out" "ALTO"; old check-failed
sed -i "s/return 500;/return 302 https:\/\/bakata.store\/cart\/;/" $NGX/sites-enabled/bakata-prod-mvp-admin.conf; nginx -s reload; sleep 1
echo "ok a failed reload, a failed check and an interruption restore the previous file"
out=$(flock -x /tmp/ops.lock bash $SCRIPT --apply 2>&1) && fail "apply while locked"; old locked
out=$(flock -x /tmp/show.lock bash $SCRIPT --apply 2>&1) && fail "apply while showcase.sh runs"; old showcase-locked
out=$(HOST=other run --apply) && fail "another host"; old host
out=$(run --nope) && fail "unknown mode"; out=$(run --apply x) && fail "extra argument"; old usage
echo "# other" >> /tmp/pkg/bakata-prod-sales.conf; out=$(run --apply) && fail "apply of another package"; has "$out" "no es el esperado"; old package
echo "# changed by hand" >> $REAL; sum=$(sha256sum $REAL)
out=$(run) && fail "check accepted an unknown file"; has "$out" "INESPERADA"
for mode in --apply --rollback; do out=$(run $mode) && fail "$mode over an unknown file"; [ "$sum" = "$(sha256sum $REAL)" ] || fail "$mode changed it"; done
echo "ok refusals"
echo "install-checkout-session-redirect rehearsal passed."
