#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ ! -f .env ]]; then
  echo "Copia .env.example a .env y configura las contraseñas locales." >&2
  exit 1
fi
docker compose config --quiet
docker compose up -d db wordpress
for ((i=0; i<90; i++)); do
  if docker compose exec -T wordpress test -f /var/www/html/wp-config.php &&
     docker compose exec -T wordpress test -f /var/www/html/wp-includes/version.php &&
     docker compose exec -T wordpress test -f /var/www/html/.htaccess; then
    break
  fi
  if ((i == 89)); then
    echo "WordPress no terminó su inicialización; revisa docker compose logs wordpress." >&2
    exit 1
  fi
  sleep 2
done
docker compose run --rm -T cli sh -eu -c '
  if ! wp core is-installed --url="$WP_URL"; then
    wp core install --url="$WP_URL" --title="$WP_TITLE" --admin_user="$WP_ADMIN_USER" --admin_password="$WP_ADMIN_PASSWORD" --admin_email="$WP_ADMIN_EMAIL" --skip-email
    wp option update timezone_string America/Bogota --url="$WP_URL"
    wp option update blogdescription "Descubre soluciones para tu día a día" --url="$WP_URL"
    wp rewrite structure "/%postname%/" --url="$WP_URL"
    wp option update woocommerce_currency COP --url="$WP_URL"
    wp option update woocommerce_default_country CO --url="$WP_URL"
  fi
  if ! wp plugin is-installed woocommerce --url="$WP_URL"; then
    if [ -n "$WC_VERSION" ]; then
      wp plugin install woocommerce --version="$WC_VERSION" --url="$WP_URL"
    else
      wp plugin install woocommerce --url="$WP_URL"
    fi
  fi
  wp plugin activate woocommerce --url="$WP_URL"
  wp plugin activate bakata-core --url="$WP_URL"
  wp theme activate bakata --url="$WP_URL"
  wp rewrite flush --url="$WP_URL"
  wp plugin list --url="$WP_URL"
  wp theme list --url="$WP_URL"
  printf "\nTienda local: %s\n" "$WP_URL"
'
