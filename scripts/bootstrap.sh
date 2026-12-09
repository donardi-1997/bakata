#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ ! -f .env ]]; then
  echo "Copia .env.example a .env y configura las contraseñas locales." >&2
  exit 1
fi
ci_browser=false
if [[ $# -gt 0 ]]; then
  [[ $# == 1 && "$1" == --ci-isolated-browser ]] || exit 2
  [[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
  [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]
  case "${GITHUB_JOB:-}" in
    browser_admin|browser_catalog|browser_commerce|browser_product_account|serial_browser_admin|serial_browser_catalog|serial_browser_commerce|serial_browser_product_account) ;;
    *) exit 2 ;;
  esac
  [[ "${COMPOSE_PROJECT_NAME:-}" == "bci-${GITHUB_RUN_ID}-${GITHUB_JOB}" ]]
  [[ ! -L .env ]]
  ci_browser=true
fi
bash scripts/install-fonts.sh
docker compose config --quiet
cli_args=()
if [[ "$ci_browser" == true ]]; then
  # Pull only the pinned CLI image while DB/WordPress start. Both processes
  # are joined before WP-CLI; no mutable volumes or credentials are cached.
  started=$SECONDS
  (
    pull_started=$SECONDS
    pull_rc=0
    timeout --kill-after=5s 60s docker compose --profile tools pull cli || pull_rc=$?
    printf 'BCI_TIMING cli_prefetch_seconds=%s exit=%s\n' "$((SECONDS-pull_started))" "$pull_rc"
    exit "$pull_rc"
  ) &
  pull_pid=$!
  health_rc=0
  docker compose up -d --wait --wait-timeout 180 db wordpress || health_rc=$?
  health_seconds=$((SECONDS-started))
  pull_rc=0
  wait "$pull_pid" || pull_rc=$?
  timing="BCI_TIMING store_health_seconds=$health_seconds store_start_join_seconds=$((SECONDS-started)) health_exit=$health_rc cli_prefetch_exit=$pull_rc"
  printf '%s\n' "$timing"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '%s\n' "$timing" >> "$GITHUB_STEP_SUMMARY"
  fi
  test "$health_rc" -eq 0
  # Prefetch failure is advisory: the normal digest-pinned compose run
  # still must pull/start successfully. Health was already checked above.
  cli_args=(--no-deps)
else
  docker compose up -d --wait --wait-timeout 180 db wordpress
fi
started=$SECONDS
docker compose run --rm -T "${cli_args[@]}" cli sh -eu -c '
  : "${WP_VERSION:?Define an exact WordPress version in .env}"
  : "${WC_VERSION:?Define an exact WooCommerce version in .env}"
  if ! wp core is-installed; then
    wp core install --url="$WP_URL" --title="$WP_TITLE" --admin_user="$WP_ADMIN_USER" --admin_password="$WP_ADMIN_PASSWORD" --admin_email="$WP_ADMIN_EMAIL" --skip-email
    wp option update timezone_string America/Bogota
    wp option update blogdescription "Descubre soluciones para tu día a día"
    wp rewrite structure "/%postname%/"
    wp option update woocommerce_currency COP
    wp option update woocommerce_default_country CO
  fi
  actual_wp="$(wp core version)"
  if [ "$actual_wp" != "$WP_VERSION" ]; then
    echo "WordPress version mismatch: expected $WP_VERSION, found $actual_wp" >&2
    exit 1
  fi
  if ! wp plugin is-installed woocommerce; then
    wp plugin install woocommerce --version="$WC_VERSION"
  fi
  actual_wc="$(wp plugin get woocommerce --field=version)"
  if [ "$actual_wc" != "$WC_VERSION" ]; then
    echo "WooCommerce version mismatch: expected $WC_VERSION, found $actual_wc" >&2
    exit 1
  fi
  wp plugin activate woocommerce
  wp plugin activate bakata-core
  wp theme activate bakata
  wp rewrite flush
  wp plugin list
  wp theme list
  printf "\nTienda local: %s\n" "$WP_URL"
'
if [[ "$ci_browser" == true ]]; then
  timing="BCI_TIMING wp_bootstrap_seconds=$((SECONDS-started))"
  printf '%s\n' "$timing"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '%s\n' "$timing" >> "$GITHUB_STEP_SUMMARY"
  fi
fi
