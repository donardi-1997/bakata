#!/usr/bin/env bash
# Opt-in HTTP-level end-to-end of the WhatsApp BCC against a RUNNING, DISPOSABLE WordPress compose stack.
# Covers what in-process tests cannot: Apache + wp-json routing, real HMAC over HTTP, `wp cron event run`,
# and the admin_post handlers with a real login session, nonces and capabilities.
#
#   BCC_COMPOSE="docker compose -p bccwp --env-file /path/to/vars" BCC_WP_URL=http://localhost:18080 \
#   BCC_ADMIN_USER=... BCC_ADMIN_PASS=... bash scripts/bcc-wp-e2e.sh
#
# It writes test constants to wp-config.php of the stack and leaves live sending OFF (no access token is defined),
# so nothing can reach Meta. Never run it against a real store. See also scripts/test-bcc-wp-e2e.php (wp eval).
set -euo pipefail
: "${BCC_COMPOSE:?docker compose command line for the stack}"
: "${BCC_WP_URL:?e.g. http://localhost:18080}"
: "${BCC_ADMIN_USER:?}"
: "${BCC_ADMIN_PASS:?}"
SECRET="${BCC_APP_SECRET:-e2e-app-secret}"
VERIFY="${BCC_VERIFY_TOKEN:-e2e-verify}"
WORK="$(mktemp -d)"
# Leave the stack as found: the constants below are test-only and would shadow other suites (e.g. test-bcc-runtime.php).
cleanup() { rm -rf "$WORK"; for k in BAKATA_BCC_APP_SECRET BAKATA_BCC_VERIFY_TOKEN BAKATA_BCC_HASH_KEY DISABLE_WP_CRON; do $BCC_COMPOSE --profile tools run --rm -T cli wp config delete "$k" >/dev/null 2>&1 || true; done; }
trap cleanup EXIT
passed=0; failed=0
ok()   { passed=$((passed+1)); echo "ok: $1"; }
bad()  { failed=$((failed+1)); echo "FAIL: $1"; }
check(){ if [ "$1" = "$2" ]; then ok "$3"; else bad "$3 (expected '$2', got '$1')"; fi; }
has()  { if grep -qF -- "$2" <<<"$1"; then ok "$3"; else bad "$3 (missing '$2'; got: $(printf %s "$1" | head -c 160 | tr "\n" " "))"; fi; }
lacks(){ if grep -qF -- "$2" <<<"$1"; then bad "$3 (found '$2')"; else ok "$3"; fi; }
wp()   { $BCC_COMPOSE --profile tools run --rm -T cli wp "$@" 2>/dev/null; }
evalphp() { wp eval "$1"; }
hmac() { printf '%s' "$1" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.* //'; }
rest="$BCC_WP_URL/?rest_route=/bakata-bcc/v1/webhook"

echo "== setup: test constants, live sending OFF"
wp config set BAKATA_BCC_APP_SECRET "$SECRET" --type=constant >/dev/null
wp config set BAKATA_BCC_VERIFY_TOKEN "$VERIFY" --type=constant >/dev/null
wp config set BAKATA_BCC_HASH_KEY e2e-hash-key --type=constant >/dev/null
wp config set DISABLE_WP_CRON true --raw --type=constant >/dev/null
wp option delete bakata_bcc_kill_switch >/dev/null || true
wp option update bakata_bcc_settings '{"live_send":false,"attention_window":"always","phone_number_id":"123456789","waba_id":"987654321","auto_reply":false}' --format=json >/dev/null
evalphp 'global $wpdb; $wpdb->query("UPDATE {$wpdb->prefix}bcc_outbox SET status=\"cancelled\" WHERE status IN (\"queued\",\"retry\",\"sending\")"); $wpdb->query("UPDATE {$wpdb->prefix}bcc_inbox SET status=\"done\" WHERE status IN (\"pending\",\"processing\")");' >/dev/null

echo "== webhook over HTTP"
body=$(curl -s -D "$WORK/hs.hdr" "$rest&hub_mode=subscribe&hub_verify_token=$VERIFY&hub_challenge=abc123")
check "$body" 'abc123' "handshake echoes the bare challenge (Meta rejects a JSON-quoted one)"
has "$(tr -d '\r' < "$WORK/hs.hdr")" 'text/plain' "…as text/plain"
code=$(curl -s -o /dev/null -w '%{http_code}' "$rest&hub_mode=subscribe&hub_verify_token=wrong&hub_challenge=abc123")
check "$code" 403 "handshake with a wrong token is refused"
SFX=$(date +%s)$RANDOM; BSUID="CO.http$SFX"; WAMID="wamid.http.$SFX"
payload=$(printf '{"object":"whatsapp_business_account","entry":[{"changes":[{"field":"messages","value":{"metadata":{"phone_number_id":"123456789"},"contacts":[{"user_id":"%s","profile":{"name":"Cliente HTTP"}}],"messages":[{"from_user_id":"%s","id":"%s","timestamp":"%s","type":"text","text":{"body":"Hola por HTTP"}}]}}]}]}' "$BSUID" "$BSUID" "$WAMID" "$(date +%s)")
sig="sha256=$(hmac "$payload")"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Content-Type: application/json" -H "X-Hub-Signature-256: sha256=$(printf '0%.0s' $(seq 1 64))" --data "$payload" "$rest")
check "$code" 403 "POST with a wrong signature is rejected"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Content-Type: application/json" --data "$payload" "$rest")
check "$code" 403 "POST without a signature is rejected"
resp=$(curl -s -w '\n%{http_code}' -X POST -H "Content-Type: application/json" -H "X-Hub-Signature-256: $sig" --data "$payload" "$rest")
check "$(printf '%s' "$resp" | tail -1)" 200 "signed POST is accepted"
has "$resp" '"accepted":1' "the event is stored once"
resp=$(curl -s -X POST -H "Content-Type: application/json" -H "X-Hub-Signature-256: $sig" --data "$payload" "$rest")
has "$resp" '"accepted":0' "Meta's retry is acknowledged but not stored again"
n=$(evalphp 'global $wpdb; echo (int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {$wpdb->prefix}bcc_messages WHERE wamid=%s","'"$WAMID"'"));')
check "$n" 0 "the webhook alone created no message (it only stores)"

echo "== real WP-CLI cron"
sched=$(wp cron event list --fields=hook,schedule --format=csv)
has "$sched" "bakata_bcc_worker,bakata_bcc_minute" "the worker hook is scheduled every minute"
out=$(wp cron event run bakata_bcc_worker)
has "$out" "Executed" "wp cron event run executes the worker hook"
n=$(evalphp 'global $wpdb; echo (int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {$wpdb->prefix}bcc_messages WHERE wamid=%s","'"$WAMID"'"));')
check "$n" 1 "the cron pass turned the stored event into a conversation message"
n=$(evalphp 'global $wpdb; echo (int)$wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->prefix}bcc_outbox WHERE status=\"sent\" AND source=\"agent\" AND created_at>".(time()-120));')
check "$n" 0 "live sending is off: nothing was sent"

echo "== admin_post handlers with a real session"
SEED='$db=new Bakata\Core\WhatsApp\WpdbDb($GLOBALS["wpdb"]);$s=new Bakata\Core\WhatsApp\Store($db,new Bakata\Core\WhatsApp\SystemClock(),Bakata\Core\WhatsApp\Config::fromWordPress());
$c=$s->contact("CO.adm".substr(md5((string)microtime(true)),0,8),null,"Cliente Admin");$conv=$s->conversation((int)$c["id"]);$s->setMode((int)$conv["id"],"human",null,"e2e");
$db->update("contacts",["last_inbound_at"=>time()],["id"=>(int)$c["id"]]);
$o=$s->enqueue("e2e:amb:".$c["id"],(int)$c["id"],"utility","template",["messaging_product"=>"whatsapp","type"=>"template"],"e2e");$db->update("outbox",["status"=>"ambiguous"],["id"=>(int)$o["id"]]);
echo $conv["id"],":",$o["id"];'
ids=$(evalphp "$SEED"); CONV="${ids%%:*}"; AMB="${ids##*:}"
ADM="$WORK/adm.jar"
code=$(curl -s -c "$ADM" -b "wordpress_test_cookie=WP%20Cookie%20check" -o /dev/null -w '%{http_code}' --data-urlencode "log=$BCC_ADMIN_USER" --data-urlencode "pwd=$BCC_ADMIN_PASS" -d "wp-submit=Log+In&testcookie=1" "$BCC_WP_URL/wp-login.php")
check "$code" 302 "administrator login succeeds"
code=$(curl -s -b "$ADM" -o "$WORK/page.html" -w '%{http_code}' "$BCC_WP_URL/wp-admin/admin.php?page=bakata-bcc-inbox&conversation_id=$CONV")
check "$code" 200 "the BCC screen loads for the administrator"
page=$(cat "$WORK/page.html")
has "$page" "bakata_bcc_reply" "human-mode conversation shows the reply form"
lacks "$page" "<b>Warning</b>" "no PHP warnings in the rendered screen"

# Pull every field of the form whose hidden action is $1 from an HTML file; prints name=value lines.
form_fields() { php -r '$h=file_get_contents($argv[1]);$d=new DOMDocument;@$d->loadHTML("<?xml encoding=\"utf-8\" ?>".$h);foreach($d->getElementsByTagName("form") as $f){$a=false;foreach($f->getElementsByTagName("input") as $i)if($i->getAttribute("name")==="action"&&$i->getAttribute("value")===$argv[2])$a=true;if(!$a)continue;foreach($f->getElementsByTagName("input") as $i)if($i->getAttribute("name")!=="")echo $i->getAttribute("name"),"=",$i->getAttribute("value"),"\n";exit(0);}exit(1);' "$1" "$2"; }
post_form() { # jar action html extra... -> prints "<status> <location>"
  local jar="$1" action="$2" html="$3"; shift 3; local args=() line
  while IFS= read -r line; do args+=(--data-urlencode "$line"); done < <(form_fields "$html" "$action")
  for line in "$@"; do if [[ "$line" == raw:* ]]; then args+=(--data "${line#raw:}"); else args+=(--data-urlencode "$line"); fi; done
  curl -s -b "$jar" -o "$WORK/body.out" -D "$WORK/hdr.out" -w '%{http_code}' "${args[@]}" "$BCC_WP_URL/wp-admin/admin-post.php" | tr -d '\r'; printf ' '; grep -i '^location:' "$WORK/hdr.out" | tr -d '\r' || true; printf '\n'
}
human_count() { evalphp 'global $wpdb; echo (int)$wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->prefix}bcc_outbox WHERE conversation_id='"$CONV"' AND source=\"human\"");'; }

r=$(post_form "$ADM" bakata_bcc_reply "$WORK/page.html" "raw:body=Hola%2C%20soy%20Laura%20de%20Bakat%C3%A1")
has "$r" "bcc_notice=reply_sent" "a valid reply is queued and the operator is redirected with a success notice"
check "$(human_count)" 1 "exactly one human intent exists"
r=$(post_form "$ADM" bakata_bcc_reply "$WORK/page.html" "raw:body=Hola%2C%20soy%20Laura%20de%20Bakat%C3%A1")
has "$r" "bcc_notice=reply_sent" "resubmitting the same form is acknowledged"
check "$(human_count)" 1 "…and did not create a second intent (submission token)"
r=$(post_form "$ADM" bakata_bcc_reply "$WORK/page.html" "raw:body=malformed%FF%FEbytes")
has "$r" "bcc_notice=reply_invalid" "malformed UTF-8 is refused with a validation notice, not a 500"
check "$(human_count)" 1 "…and queued nothing"
r=$(post_form "$ADM" bakata_bcc_reply "$WORK/page.html" "body=Otro texto" "_wpnonce=deadbeef00")
check "${r%% *}" 403 "a forged nonce is rejected with 403"
check "$(human_count)" 1 "…and queued nothing"
nonce_free=$(curl -s -b "$ADM" -o /dev/null -w '%{http_code}' --data-urlencode "action=bakata_bcc_reply" --data-urlencode "conversation_id=$CONV" --data-urlencode "body=sin nonce" "$BCC_WP_URL/wp-admin/admin-post.php")
check "$nonce_free" 403 "a request without a nonce is rejected with 403"
anon=$(curl -s -o "$WORK/anon.out" -D "$WORK/anon.hdr" -w '%{http_code}' --data-urlencode "action=bakata_bcc_reply" --data-urlencode "conversation_id=$CONV" --data-urlencode "body=anonimo" "$BCC_WP_URL/wp-admin/admin-post.php")
lacks "$(cat "$WORK/anon.hdr")" "bcc_notice=reply_sent" "an anonymous request is not accepted (HTTP $anon)"
check "$(human_count)" 1 "…and queued nothing"

# A logged-in user without the capability gets the 403 from the handler guard.
SUB="e2esub$SFX"; wp user create "$SUB" "$SUB@example.test" --role=subscriber --user_pass="e2e-sub-throwaway-$SFX" >/dev/null
SJ="$WORK/sub.jar"; SJ_LIVE="$WORK/none.jar"; : > "$SJ_LIVE"
curl -s -c "$SJ" -b "wordpress_test_cookie=WP%20Cookie%20check" -o /dev/null --data-urlencode "log=$SUB" --data-urlencode "pwd=e2e-sub-throwaway-$SFX" -d "wp-submit=Log+In&testcookie=1" "$BCC_WP_URL/wp-login.php"
scode=$(curl -s -b "$SJ" -o "$WORK/sub.out" -w '%{http_code}' --data-urlencode "action=bakata_bcc_reply" --data-urlencode "conversation_id=$CONV" --data-urlencode "body=subscriber" --data-urlencode "_wpnonce=deadbeef00" "$BCC_WP_URL/wp-admin/admin-post.php")
check "$scode" 403 "a subscriber is refused by the capability guard"
has "$(cat "$WORK/sub.out")" "Acceso no autorizado" "…with the handler's own message"
spage=$(curl -s -b "$SJ" -o /dev/null -w '%{http_code}' "$BCC_WP_URL/wp-admin/admin.php?page=bakata-bcc-inbox")
if [ "$spage" != "200" ]; then ok "the BCC screen is not available to a subscriber (HTTP $spage)"; else bad "the BCC screen loaded for a subscriber"; fi
check "$(human_count)" 1 "…and queued nothing"
wp user delete "$SUB" --yes >/dev/null || true

echo "== chat actions and live updates"
nonce=$(grep -o 'data-nonce="[^"]*"' "$WORK/page.html" | head -1 | cut -d'"' -f2)
live() { curl -s -b "$1" -o "$WORK/live.out" -w '%{http_code}' --data-urlencode "action=$2" --data-urlencode "nonce=$3" --data-urlencode "chat=$CONV" --data-urlencode "last=${4:-0}" "$BCC_WP_URL/wp-admin/admin-ajax.php"; }
check "$(live "$ADM" bakata_bcc_live "$nonce")" 200 "live updates answer the administrator"
has "$(cat "$WORK/live.out")" '"mode":"human"' "…with the state of the open chat"
check "$(live "$ADM" bakata_bcc_live deadbeef00)" 403 "live updates need a valid nonce"
check "$(live "$SJ_LIVE" bakata_bcc_live "$nonce")" 400 "an anonymous request gets nothing"
evalphp '$db=new Bakata\Core\WhatsApp\WpdbDb($GLOBALS["wpdb"]);$s=new Bakata\Core\WhatsApp\Store($db,new Bakata\Core\WhatsApp\SystemClock(),Bakata\Core\WhatsApp\Config::fromWordPress());$s->addMessage($s->conversationById('"$CONV"'),"in","text","hola","customer","e2e.".uniqid(),null,null,"received");' >/dev/null
unread() { evalphp 'global $wpdb; echo (int)$wpdb->get_var("SELECT unread FROM {$wpdb->prefix}bcc_conversations WHERE id='"$CONV"'");'; }
check "$(unread)" 1 "an incoming message counts as unread"
last=$(evalphp 'global $wpdb; echo (int)$wpdb->get_var("SELECT MAX(id) FROM {$wpdb->prefix}bcc_messages WHERE conversation_id='"$CONV"'");')
check "$(live "$ADM" bakata_bcc_read "$nonce" "$last")" 200 "the open chat can be marked as read"
check "$(unread)" 0 "…and stops counting as unread"
r=$(post_form "$ADM" bakata_bcc_tag "$WORK/page.html" "tag=Garantía extendida")
has "$r" "conversation_id=$CONV" "tagging keeps the operator in the chat"
has "$r" "bcc_notice=tagged" "…and confirms it"
r=$(post_form "$ADM" bakata_bcc_erase "$WORK/page.html" "confirm_erase=")
has "$r" "bcc_notice=erase_unconfirmed" "erasing without the confirmation box is refused by the server"
r=$(post_form "$ADM" bakata_bcc_close "$WORK/page.html")
has "$r" "bcc_notice=closed" "a chat can be closed from its header"
r=$(post_form "$ADM" bakata_bcc_reply "$WORK/page.html" "body=Texto para un chat cerrado" "submission_id=$(printf '%032d' 7)")
lacks "$r" "bcc_notice=reply_sent" "a closed chat accepts no reply"

# Ambiguous send resolution and template sync, each from its own section.
curl -s -b "$ADM" -o "$WORK/list.html" "$BCC_WP_URL/wp-admin/admin.php?page=bakata-bcc-inbox&view=estado"
curl -s -b "$ADM" -o "$WORK/templates.html" "$BCC_WP_URL/wp-admin/admin.php?page=bakata-bcc-inbox&view=plantillas"
r=$(post_form "$ADM" bakata_bcc_resolve "$WORK/list.html" "outbox_id=$AMB" "resolution=confirmed_sent")
has "$r" "bcc_notice=resolved" "resolving an ambiguous send redirects with a success notice"
st=$(evalphp 'global $wpdb; echo $wpdb->get_var("SELECT status FROM {$wpdb->prefix}bcc_outbox WHERE id='"$AMB"'");')
check "$st" sent "the ambiguous row was settled as sent"
r=$(post_form "$ADM" bakata_bcc_resolve "$WORK/list.html" "outbox_id=$AMB" "resolution=resend")
has "$r" "bcc_notice=resolve_failed" "a settled row cannot be resolved again"
r=$(post_form "$ADM" bakata_bcc_sync "$WORK/templates.html")
has "$r" "bcc_notice=sync_failed" "template sync without a token fails cleanly (no request, generic notice)"
wp option update bakata_bcc_kill_switch 1 >/dev/null
r=$(post_form "$ADM" bakata_bcc_sync "$WORK/templates.html")
has "$r" "bcc_notice=sync_kill_switch" "template sync under the kill switch says so instead of reporting success"
wp option delete bakata_bcc_kill_switch >/dev/null

echo
echo "BCC WordPress HTTP E2E: $passed passed, $failed failed"
[ "$failed" -eq 0 ]
