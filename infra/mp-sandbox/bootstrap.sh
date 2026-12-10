#!/bin/sh
# Runs INSIDE the isolated wp-cli container. Never prints secrets.
set -eu

: "${WP_URL:?}" "${WP_TITLE:?}" "${WP_ADMIN_USER:?}" "${WP_ADMIN_EMAIL:?}" "${WP_ADMIN_PASSWORD:?}"
: "${WC_VERSION:?}" "${MP_VERSION:?}"

case "$WP_URL" in
  http://127.0.0.1:*|http://localhost:*) ;;
  *) echo "WP_URL must be loopback (127.0.0.1 or localhost)" >&2; exit 2 ;;
esac

if wp core is-installed 2>/dev/null; then
  echo "WordPress already installed; skipping core install."
else
  wp core install --url="$WP_URL" --title="$WP_TITLE" \
    --admin_user="$WP_ADMIN_USER" --admin_email="$WP_ADMIN_EMAIL" \
    --admin_password="$WP_ADMIN_PASSWORD" --skip-email
fi

wp plugin install woocommerce --version="$WC_VERSION" --activate
wp plugin install woocommerce-mercadopago --version="$MP_VERSION" --activate

wp option update woocommerce_currency COP
wp option update woocommerce_default_country CO
wp option update woocommerce_calc_taxes no
wp option update blogdescription "Mercado Pago Checkout Pro sandbox (isolated)"

# HPOS is required by the Checkout Pro validation scenarios.
wp wc hpos enable 2>/dev/null || true
wp rewrite structure '/%postname%/' --hard 2>/dev/null || true
wp cache flush

echo
echo "Sandbox ready: $WP_URL"
echo "Admin user: $WP_ADMIN_USER (password is only in your local .env)"
echo "Mercado Pago plugin: $(wp plugin get woocommerce-mercadopago --field=version 2>/dev/null || echo installed)"
echo "Next: open $WP_URL/wp-admin and link the TEST seller account from the Mercado Pago settings (native OAuth)."
