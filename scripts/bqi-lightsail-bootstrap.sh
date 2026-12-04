#!/usr/bin/env bash
# Manual QA-only activation. No command here grants an approval.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]]
ip -4 -o addr show | grep -Fq '172.26.4.126/'
[[ $(hostname) == ip-172-26-4-126* ]]
[[ $(realpath "$0") == /opt/bakata-qa/candidate/scripts/bqi-lightsail-bootstrap.sh ]]
cd /opt/bakata-qa/candidate
exec 9>/run/lock/bakata-lightsail-qa.lock
flock -n 9
sha=$(git rev-parse HEAD)
[[ $sha =~ ^[0-9a-f]{40}$ && -z $(git status --porcelain) ]]
# This file must be supplied by the authorized owner/security reviewer out of
# band. The script validates scope, not reviewer identity or authenticity.
# Never generate this approval in the bootstrap or workflow.
approval=/etc/bakata-qa/runtime-approval.json
[[ -f $approval && ! -L $approval && $(stat -c '%u:%a' "$approval") == 0:600 ]]
python3 - "$approval" "$sha" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]))
assert p["decision"]=="QA_ONLY_APPROVED"
assert p["source_sha"]==sys.argv[2]
assert p["target"]=="mi-0a10430256ad6f22d"
assert p["database_image"]=="ghcr.io/dgcosenza/mariadb@sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7"
assert p["wordpress_image"]=="wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
assert p["wpcli_source"]=="wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029"
assert p["woocommerce_sha256"]=="1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09"
assert p["mercadopago_sha256"]=="07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989"
assert isinstance(p["review_reference"],str) and p["review_reference"].strip()
PY
[[ -z $(docker ps -aq) && -z $(docker volume ls -q) ]]
[[ -f /etc/bakata-qa/store.env && $(stat -c '%u:%a' /etc/bakata-qa/store.env) == 0:600 ]]
[[ $(curl --noproxy '*' --resolve qa.bakata.store:443:127.0.0.1 -sS -o /dev/null -w '%{http_code}' https://qa.bakata.store/) == 401 ]]
grep -Fq 'root /var/www/bakata-qa-holding;' /etc/nginx/sites-available/bakata-qa
export QA_FIXTURES_DIR=/opt/bakata-qa/fixtures
archive="$QA_FIXTURES_DIR/woocommerce.11.3.1.zip"
manifest="$QA_FIXTURES_DIR/woocommerce.11.3.1.checksums.json"
python3 scripts/bqi-lightsail-artifact.py "$archive" "$manifest"
mp_archive="$QA_FIXTURES_DIR/woocommerce-mercadopago.8.11.0.zip"
python3 - "$mp_archive" <<'PY'
import os,stat,sys
s=os.stat(sys.argv[1],follow_symlinks=False)
assert stat.S_ISREG(s.st_mode) and s.st_uid==0
assert not s.st_mode & (stat.S_IWGRP|stat.S_IWOTH)
PY
python3 scripts/bqi-lightsail-mp-artifact.py "$mp_archive"
dc() { docker compose -p bakata-lightsail-qa --env-file /etc/bakata-qa/store.env -f infra/bqi-lightsail/compose.yaml "$@"; }
docker network inspect bakata-qa-egress | python3 -c '
import json,sys
n=json.load(sys.stdin)[0]
assert n["Name"]=="bakata-qa-egress" and n["Driver"]=="bridge" and not n["Internal"]
'
install -o root -g root -m 0755 scripts/bqi-lightsail-metadata-egress-guard.sh \
  /usr/local/sbin/bakata-qa-metadata-egress-guard
install -o root -g root -m 0644 infra/systemd/bakata-qa-metadata-egress-guard.service \
  /etc/systemd/system/bakata-qa-metadata-egress-guard.service
systemctl daemon-reload
systemctl enable --now bakata-qa-metadata-egress-guard.service
systemctl is-active --quiet bakata-qa-metadata-egress-guard.service
dc --profile bootstrap config --format json | python3 scripts/bqi-lightsail-validate.py --root "$PWD" --fixtures "$QA_FIXTURES_DIR"
ip -4 route | python3 -c 'import ipaddress,sys; net=ipaddress.ip_network("172.29.240.0/24"); routes=[ipaddress.ip_network(s.split()[0],strict=False) for s in sys.stdin if s.strip() and s.split()[0]!="default"]; assert not any(net.overlaps(r) for r in routes)'
# Only after approval. Host downloads assets; only WordPress receives the
# pre-existing QA sandbox egress bridge. MariaDB and the one-shot CLI stay private.
bash scripts/install-fonts.sh
dc pull db wordpress
dc build cli
# Failure keeps the protected holding page and stops the candidate.
tmp=
failure() {
  rc=$?
  trap - EXIT
  set +e
  if [[ -n $tmp ]]; then rm -rf -- "$tmp"; fi
  if ((rc)); then dc stop --timeout 20 wordpress db || true; fi
  exit "$rc"
}
trap failure EXIT
dc up -d --wait --wait-timeout 180 db wordpress
for ((i=0;i<90;i++)); do
  if dc exec -T wordpress test -s /var/www/html/wp-config.php; then break; fi
  ((i<89)) || exit 1
  sleep 2
done
# Check actual network attachment, not just Compose. No container ports are
# published; only WordPress gets the authorized egress network. MariaDB stays
# on the internal bridge. The QA Guard remains responsible for HTTP/mail policy.
for service in db wordpress; do
  id=$(dc ps -q "$service")
  docker inspect "$id" | python3 -c '
import json,sys
x=json.load(sys.stdin)[0]
n=set(x["NetworkSettings"]["Networks"])
expected={"bakata-lightsail-qa_qa_private"}
if sys.argv[1]=="wordpress": expected.add("bakata-qa-egress")
assert n==expected and not x["HostConfig"]["PortBindings"]
' "$service"
done
# Metadata service access remains forbidden despite WordPress sandbox egress.
dc exec -T wordpress php -r '
$s=@stream_socket_client("tcp://169.254.169.254:80",$e,$m,2);
if ($s !== false) { fclose($s); exit(1); }
'
# Extract only after validating ZIP and publisher manifest. tar streams
# the verified tree into the named volume; no plugin directory overwrite.
tmp=$(mktemp -d)
python3 - "$archive" "$tmp" <<'PY'
import sys,zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    z.extractall(sys.argv[2])
PY
python3 - "$mp_archive" "$tmp" <<'PY'
import sys,zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    z.extractall(sys.argv[2])
PY
dc exec -T --user 0 wordpress test ! -e /var/www/html/wp-content/plugins/woocommerce
tar -C "$tmp" -cf - woocommerce | dc exec -T --user 0 wordpress tar -C /var/www/html/wp-content/plugins -xf -
tar -C "$tmp" -cf - woocommerce-mercadopago | dc exec -T --user 0 wordpress tar -C /var/www/html/wp-content/plugins -xf -
dc exec -T --user 0 wordpress chown -R 33:33 /var/www/html/wp-content/plugins/woocommerce
dc exec -T --user 0 wordpress chown -R 33:33 /var/www/html/wp-content/plugins/woocommerce-mercadopago
rm -rf -- "$tmp"
tmp=
# The administrator password is already in the root-only env file. No
# shell tracing or logging of interpolated Compose configuration.
dc run --rm -T --no-deps cli sh -eu -c '
  test "$(wp core version)" = 7.1.5
  ! wp core is-installed
  wp core install --url=https://qa.bakata.store --title="Bakata QA" --admin_user="$WP_ADMIN_USER" --admin_password="$WP_ADMIN_PASSWORD" --admin_email="$WP_ADMIN_EMAIL" --skip-email
  wp option update timezone_string America/Bogota
  wp option update woocommerce_currency COP
  wp option update woocommerce_default_country CO
  wp option update blog_public 0
  test "$(wp plugin get woocommerce --field=version)" = 11.3.1
  wp plugin activate woocommerce bakata-core woocommerce-mercadopago
  wp theme activate bakata
  wp rewrite structure "/%postname%/"
  wp rewrite flush
  wp eval "
    if (wp_get_environment_type() !== \"staging\" || get_option(\"woocommerce_currency\") !== \"COP\") exit(2);
    if (wc_get_orders([\"limit\"=>1,\"return\"=>\"ids\"])) exit(3);
    if (!is_wp_error(wp_remote_get(\"https://qa.invalid/\")) || wp_mail(\"qa@example.invalid\",\"QA\",\"QA\") !== false) exit(4);
    if (WC()->payment_gateways()->get_available_payment_gateways()) exit(5);
    \$active=(array)get_option(\"active_plugins\"); sort(\$active);
    if (\$active!==[\"bakata-core/bakata-core.php\",\"woocommerce/woocommerce.php\",\"woocommerce-mercadopago/woocommerce-mercadopago.php\"]) exit(6);
  "
'
curl --noproxy '*' --fail --silent --show-error --max-time 15 -H 'Host: qa.bakata.store' -H 'X-Forwarded-Proto: https' http://172.29.240.10/wp-login.php -o /dev/null
install -o root -g root -m 0755 scripts/bqi-lightsail-wp-cron.sh \
  /usr/local/sbin/bqi-lightsail-wp-cron
install -o root -g root -m 0644 infra/systemd/bakata-lightsail-qa-wp-cron.service \
  /etc/systemd/system/bakata-lightsail-qa-wp-cron.service
install -o root -g root -m 0644 infra/systemd/bakata-lightsail-qa-wp-cron.timer \
  /etc/systemd/system/bakata-lightsail-qa-wp-cron.timer
systemctl daemon-reload
systemctl enable --now bakata-lightsail-qa-wp-cron.timer
systemctl start bakata-lightsail-qa-wp-cron.service
systemctl is-active --quiet bakata-lightsail-qa-wp-cron.timer
printf 'QA synthetic installation verified at %s. Holding page retained; proxy cutover needs separate tests.\n' "$sha"
