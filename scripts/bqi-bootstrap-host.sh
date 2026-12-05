#!/usr/bin/env bash
# Idempotently prepare a newly created BQI Ubuntu 24.04 amd64 host.
# The fixed dated Ubuntu snapshot makes package resolution repeatable.
set -Eeuo pipefail
umask 077

[[ $EUID == 0 ]] || { echo 'BQI host bootstrap must run as root.' >&2; exit 1; }
exec 9>/run/lock/bqi-qa-ops.lock
flock -w 300 9 || { echo 'Another BQI QA operation holds the host lock.' >&2; exit 75; }
repo=/opt/bqi/qa/repo
[[ -d "$repo/.git" ]] || { echo 'Expected the SHA-verified BQI checkout.' >&2; exit 1; }
[[ -r /var/lib/bqi/stack.env ]] || { echo 'Missing CloudFormation QA identity file.' >&2; exit 1; }
grep -qx 'environment=qa' /var/lib/bqi/stack.env || { echo 'Refusing a non-QA host.' >&2; exit 1; }
grep -qx 'region=us-east-1' /var/lib/bqi/stack.env || { echo 'Unexpected AWS region.' >&2; exit 1; }
[[ "$(git -C "$repo" rev-parse --is-inside-work-tree)" == true ]]

. /etc/os-release
[[ "${ID:-}" == ubuntu && "${VERSION_ID:-}" == 24.04 ]] || {
  echo 'Only Ubuntu 24.04 is supported.' >&2
  exit 1
}
[[ "$(dpkg --print-architecture)" == amd64 ]] || {
  echo 'Only x86_64/amd64 is supported.' >&2
  exit 1
}

root=/opt/bqi/qa/repo
install -d -o root -g root -m 0755 /etc/apt/sources.list.d /etc/bqi /var/www/letsencrypt
extra_apt_sources=$(find /etc/apt/sources.list.d -maxdepth 1 -type f \
  ! -name 'ubuntu.sources' -print -quit)
[[ -z "$extra_apt_sources" ]] || {
  echo 'Unexpected third-party apt source on the fresh QA AMI; refusing mutable package inputs.' >&2
  exit 1
}
install -o root -g root -m 0644 "$root/infra/bqi/ubuntu-snapshot.sources" \
  /etc/apt/sources.list.d/ubuntu.sources
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Check-Valid-Until=false update
apt-get -y --no-install-recommends install \
  apache2-utils awscli ca-certificates certbot curl docker-compose-v2 docker.io \
  git nginx openssl python3 python3-boto3 ufw util-linux

systemctl enable --now docker.service nginx.service
if ! systemctl is-active --quiet amazon-ssm-agent.service; then
  echo 'Amazon SSM Agent is not active in the reviewed Ubuntu AMI; refusing to open an alternate admin path.' >&2
  exit 1
fi

# Exactly 2 GiB; repeat-safe and persists across stop/start and reboot.
if ! swapon --noheadings --show=NAME | grep -Fxq /swapfile; then
  if [[ ! -e /swapfile ]]; then
    fallocate -l 2G /swapfile
    chmod 0600 /swapfile
    mkswap /swapfile >/dev/null
  fi
  swapon /swapfile
fi
grep -qE '^[[:space:]]*/swapfile[[:space:]]' /etc/fstab ||
  printf '/swapfile none swap sw 0 0\n' >> /etc/fstab
cat > /etc/sysctl.d/90-bqi-qa.conf <<'EOF'
vm.swappiness=10
net.ipv4.tcp_syncookies=1
EOF
sysctl --system >/dev/null

# No SSH ingress. Docker-published application ports are loopback-only; UFW
# allows only host Nginx and ACME. Docker networks are independently isolated.
ufw default deny incoming
ufw default allow outgoing
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable
if systemctl is-active --quiet ssh.service; then
  systemctl disable --now ssh.service
fi

install -d -o root -g root -m 0700 /var/lib/bqi /var/backups/bqi-qa /run/lock
source /var/lib/bqi/stack.env
[[ "${backup_bucket:-}" =~ ^bakata-qa-backups-[0-9]{12}-us-east-1$ ]] || {
  echo 'CloudFormation backup bucket name does not match the QA contract.' >&2
  exit 1
}

# Generate isolated synthetic-only passwords once and keep them only in SSM
# SecureString plus a root-only env file. Values are hexadecimal to avoid dotenv
# quoting ambiguity. Existing parameters are never overwritten.
get_or_create_secret() {
  local name=$1 value temp
  if value=$(aws ssm get-parameter --name "$name" --with-decryption \
      --query 'Parameter.Value' --output text 2>/dev/null); then
    [[ "$value" =~ ^[A-Za-z0-9._-]{16,128}$ ]] || {
      echo "Invalid value format in isolated QA parameter $name." >&2
      return 1
    }
    printf '%s' "$value"
    return 0
  fi
  value=$(openssl rand -hex 32)
  if ! aws ssm put-parameter --name "$name" --type SecureString --value "$value" \
       --description 'Synthetic BQI QA credential; no production reuse' >/dev/null 2>&1; then
    # A concurrent first bootstrap may have won the create-only race.
    value=$(aws ssm get-parameter --name "$name" --with-decryption \
      --query 'Parameter.Value' --output text)
  fi
  [[ "$value" =~ ^[A-Za-z0-9._-]{16,128}$ ]]
  printf '%s' "$value"
}

db_password=$(get_or_create_secret /bqi/qa/db-password)
db_root_password=$(get_or_create_secret /bqi/qa/db-root-password)
wp_admin_password=$(get_or_create_secret /bqi/qa/wp-admin-password)
nginx_password=$(get_or_create_secret /bqi/qa/nginx-basic-password)
nginx_user=$(get_or_create_secret /bqi/qa/nginx-basic-username)
cat > /etc/bqi/qa.env <<EOF
DB_NAME=bakata_qa
DB_USER=bakata_qa
DB_PASSWORD=$db_password
DB_ROOT_PASSWORD=$db_root_password
WP_URL=https://qa.bakata.store
WP_TITLE=Bakata QA
WP_ADMIN_USER=bqi-qa-admin
WP_ADMIN_EMAIL=qa-operator@example.invalid
WP_ADMIN_PASSWORD=$wp_admin_password
WP_VERSION=7.1.5
WC_VERSION=11.3.1
EOF
chown root:root /etc/bqi/qa.env
chmod 0600 /etc/bqi/qa.env
unset db_password db_root_password wp_admin_password

printf '%s\n' "$nginx_password" | htpasswd -B -i -c /etc/nginx/.htpasswd-bqi-qa "$nginx_user"
chown root:www-data /etc/nginx/.htpasswd-bqi-qa
chmod 0640 /etc/nginx/.htpasswd-bqi-qa
unset nginx_password nginx_user

# Install the HTTP-01 responder first. It exposes no WordPress endpoint.
rm -f /etc/nginx/sites-enabled/default
install -o root -g root -m 0644 "$root/infra/bqi/nginx-qa-http.conf" \
  /etc/nginx/sites-available/bqi-qa-http
install -o root -g root -m 0644 "$root/infra/bqi/nginx-qa-limits.conf" \
  /etc/nginx/conf.d/bqi-qa-limits.conf
ln -sfn /etc/nginx/sites-available/bqi-qa-http /etc/nginx/sites-enabled/bqi-qa-http
nginx -t
systemctl reload nginx

token=$(curl --fail --silent --show-error --max-time 3 \
  -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' \
  http://169.254.169.254/latest/api/token)
public_ip=$(curl --fail --silent --show-error --max-time 3 \
  -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)
python3 "$root/scripts/bqi-check-dns.py" "$public_ip"

certbot certonly --non-interactive --agree-tos --register-unsafely-without-email \
  --keep-until-expiring --webroot --webroot-path /var/www/letsencrypt \
  --domain qa.bakata.store
install -o root -g root -m 0644 "$root/infra/bqi/nginx-qa-https.conf" \
  /etc/nginx/sites-available/bqi-qa-https
ln -sfn /etc/nginx/sites-available/bqi-qa-https /etc/nginx/sites-enabled/bqi-qa-https
install -d -o root -g root -m 0755 /etc/letsencrypt/renewal-hooks/deploy
cat > /etc/letsencrypt/renewal-hooks/deploy/bqi-reload-nginx.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
nginx -t
systemctl reload nginx
EOF
chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/bqi-reload-nginx.sh
nginx -t
systemctl reload nginx
systemctl enable --now certbot.timer
certbot renew --dry-run

# The app/database remain on an internal Docker network with no Internet route.
# Only this one-shot, disposable CLI bootstrap profile receives outbound network
# access to fetch the pinned WordPress/WooCommerce distribution and fonts.
ln -sfn /etc/bqi/qa.env "$root/.env"
install -d -o root -g root -m 0755 /usr/local/lib/bqi
install -o root -g root -m 0755 "$root/scripts/bqi-qa-ops-lib.sh" /usr/local/lib/bqi/bqi-qa-ops-lib.sh
install -o root -g root -m 0755 "$root/scripts/bqi-qa-backup.sh" /usr/local/sbin/bqi-qa-backup
install -o root -g root -m 0755 "$root/scripts/bqi-qa-safe-stop.sh" /usr/local/lib/bqi/bqi-qa-safe-stop.sh
install -o root -g root -m 0755 "$root/scripts/bqi-qa-deploy.sh" /usr/local/sbin/bqi-qa-deploy
(
  cd "$root"
  export COMPOSE_FILE="$root/infra/bqi/compose.yaml"
  export COMPOSE_ENV_FILES=/etc/bqi/qa.env
  export COMPOSE_PROJECT_NAME=bakata-bqi-qa
  docker compose --env-file /etc/bqi/qa.env config --quiet
  docker compose --env-file /etc/bqi/qa.env build cli
  bash scripts/bootstrap.sh
)
export COMPOSE_FILE="$root/infra/bqi/compose.yaml"
export COMPOSE_ENV_FILES=/etc/bqi/qa.env
export COMPOSE_PROJECT_NAME=bakata-bqi-qa
docker compose --env-file /etc/bqi/qa.env run --rm -T cli wp eval '
$active = get_option("active_plugins", array());
sort($active);
$expected = array("bakata-core/bakata-core.php", "woocommerce/woocommerce.php");
sort($expected);
if ($active !== $expected) { fwrite(STDERR, "Unexpected active plugins in BQI QA\n"); exit(2); }
foreach (WC()->payment_gateways()->payment_gateways() as $gateway) {
  $settings = get_option("woocommerce_" . $gateway->id . "_settings", array());
  if (($settings["enabled"] ?? "no") === "yes") {
    $settings["enabled"] = "no";
    update_option("woocommerce_" . $gateway->id . "_settings", $settings);
  }
}
if (get_option("woocommerce_currency") !== "COP") { exit(3); }
'

install -d -o root -g root -m 0755 /usr/local/lib/bqi
install -o root -g root -m 0755 "$root/scripts/bqi-qa-ops-lib.sh" /usr/local/lib/bqi/bqi-qa-ops-lib.sh
install -o root -g root -m 0755 "$root/scripts/bqi-qa-backup.sh" /usr/local/sbin/bqi-qa-backup
install -o root -g root -m 0755 "$root/scripts/bqi-qa-safe-stop.sh" /usr/local/lib/bqi/bqi-qa-safe-stop.sh
install -o root -g root -m 0755 "$root/scripts/bqi-qa-deploy.sh" /usr/local/sbin/bqi-qa-deploy
install -o root -g root -m 0644 "$root/infra/bqi/bqi-qa-compose.service" \
  /etc/systemd/system/bqi-qa-compose.service
systemctl daemon-reload
systemctl enable bqi-qa-compose.service

dpkg-query -W -f='${Package}\t${Version}\n' docker.io docker-compose-v2 nginx certbot ufw awscli \
  > /var/lib/bqi/host-package-versions.tsv
chown root:root /var/lib/bqi/host-package-versions.tsv
chmod 0600 /var/lib/bqi/host-package-versions.tsv

curl --fail --silent --show-error --max-time 15 http://127.0.0.1:8080/wp-login.php >/dev/null
source /usr/local/lib/bqi/bqi-qa-ops-lib.sh
bqi_backup_locked
install -o root -g root -m 0600 /dev/null /var/lib/bqi/site-ready
printf 'BQI QA host bootstrap complete; Ubuntu snapshot 20261202T000000Z; no payment or provider integration enabled.\n'
