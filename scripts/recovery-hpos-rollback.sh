#!/usr/bin/env bash
# HPOS migration, rollback and database-restore drill.
# Runs only inside the disposable sandbox CLI container created by dev_e2e.
set -euo pipefail

if [[ "${BAKATA_CI_FIXTURES:-}" != 1 ]]; then
  echo 'BAKATA_CI_FIXTURES=1 is required' >&2
  exit 2
fi
host="$(wp option get home | sed -E 's#^https?://([^/:]+).*#\1#')"
if [[ "$host" != localhost && "$host" != 127.0.0.1 ]]; then
  echo "refusing to run outside a localhost sandbox: $host" >&2
  exit 2
fi

marker="recovery-$(date -u +%Y%m%dT%H%M%S)-$$"
wp option update bakata_recovery_marker "$marker" >/dev/null

# Clean up a previous interrupted probe before starting.
old_order="$(wp option get bakata_recovery_order 2>/dev/null || true)"
if [[ -n "$old_order" ]]; then wp post delete "$old_order" --force >/dev/null 2>&1 || true; fi
old_product="$(wp option get bakata_recovery_product 2>/dev/null || true)"
if [[ -n "$old_product" ]]; then wp post delete "$old_product" --force >/dev/null 2>&1 || true; fi

# Create HPOS tables if needed and start from legacy posts storage.
wp wc hpos sync >/dev/null
wp wc hpos disable --with-sync >/dev/null 2>&1 || true
wp wc hpos status | grep -q 'HPOS enabled?: no'

order_id="$(wp eval '
$p = new WC_Product_Simple();
$p->set_name("Recovery probe");
$p->set_regular_price("1000");
$p->set_status("publish");
$p->save();
$o = wc_create_order();
$o->add_product($p, 1);
$o->calculate_totals();
$o->save();
update_option("bakata_recovery_order", $o->get_id(), false);
update_option("bakata_recovery_product", $p->get_id(), false);
echo $o->get_id();
')"
wp wc hpos sync >/dev/null

snapshot=/tmp/bakata-recovery-$$.sql
wp db export "$snapshot" >/dev/null 2>&1
snapshot_bytes="$(wc -c < "$snapshot")"

assert_order() {
  local expected_storage="$1" expected_status="$2"
  wp eval "
\$o = wc_get_order($order_id);
if (!\$o) { throw new RuntimeException('order missing'); }
\$storage = \Automattic\WooCommerce\Utilities\OrderUtil::custom_orders_table_usage_is_enabled() ? 'hpos' : 'posts';
if (\$storage !== '$expected_storage') { throw new RuntimeException('storage ' . \$storage); }
if (\$o->get_status() !== '$expected_status') { throw new RuntimeException('status ' . \$o->get_status()); }
echo 'ORDER_OK ' . \$storage . ' ' . \$o->get_status() . PHP_EOL;
"
}

assert_order posts pending
wp wc hpos enable >/dev/null
assert_order hpos pending

wp eval "\$o = wc_get_order($order_id); \$o->set_status('completed'); \$o->save();" >/dev/null
assert_order hpos completed

wp wc hpos sync >/dev/null
wp wc hpos disable --with-sync >/dev/null
assert_order posts completed

wp post delete "$order_id" --force >/dev/null
wp eval "if (wc_get_order($order_id)) { throw new RuntimeException('order still present'); }" >/dev/null
echo 'ORDER_DELETED'

wp db import "$snapshot" >/dev/null 2>&1
assert_order posts pending
test "$(wp option get bakata_recovery_marker)" = "$marker"
echo "DB_RESTORED marker=$marker snapshot_bytes=$snapshot_bytes order_id=$order_id"

wp post delete "$order_id" --force >/dev/null 2>&1 || true
product_id="$(wp option get bakata_recovery_product 2>/dev/null || true)"
if [[ -n "$product_id" ]]; then wp post delete "$product_id" --force >/dev/null 2>&1 || true; fi
wp option delete bakata_recovery_order >/dev/null 2>&1 || true
wp option delete bakata_recovery_product >/dev/null 2>&1 || true
wp option delete bakata_recovery_marker >/dev/null 2>&1 || true
wp wc hpos sync >/dev/null
rm -f "$snapshot"
echo 'RECOVERY_DRILL_OK'
