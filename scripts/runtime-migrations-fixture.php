<?php
declare(strict_types=1);

// Only the opt-in disposable CLI fixture may load this file.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_MIGRATION_FIXTURE') !== '1'
    || get_option('home') !== 'http://proof.invalid') {
    throw new RuntimeException('Isolated migration fixture required.');
}
$stage = $args[0] ?? '';
if ($stage === 'baseline') {
    if (\Automattic\WooCommerce\Utilities\OrderUtil::custom_orders_table_usage_is_enabled()) {
        throw new RuntimeException('Legacy order storage baseline required.');
    }
    $product = new WC_Product_Simple();
    $product->set_name('Synthetic migration product');
    $product->set_status('draft');
    $product->set_regular_price('10000');
    $product->set_manage_stock(true);
    $product->set_stock_quantity(10);
    $product->save();
    $order = wc_create_order();
    $item = $order->add_product($product, 2);
    $order->set_currency('COP');
    $order->calculate_totals();
    $order->save();
    update_option('bakata_migration_ids', [
        'product' => $product->get_id(), 'baseline_order' => $order->get_id(),
        'baseline_item' => $item,
    ], false);
} elseif ($stage === 'post-backup') {
    $ids = get_option('bakata_migration_ids');
    $order = wc_get_order($ids['baseline_order']);
    $order->payment_complete('local-fixture-payment-1'); // No gateway invocation.
    $new = wc_create_order();
    $new->add_product(wc_get_product($ids['product']), 1);
    $new->set_currency('COP');
    $new->calculate_totals();
    $new->payment_complete('local-fixture-payment-2');
    $refund = wc_create_refund([
        'order_id' => $order->get_id(), 'amount' => '10000',
        'refund_payment' => false, 'restock_items' => true,
        'line_items' => [$ids['baseline_item'] => ['qty' => 1, 'refund_total' => '10000']],
    ]);
    if (is_wp_error($refund)) {
        throw new RuntimeException('Local refund fixture failed.');
    }
    // Durable local receipt + real scheduled work, never a provider webhook.
    add_option('bakata_local_webhook_receipt', ['id' => 'fixture-delivery-1'], '', false);
    $action = as_schedule_single_action(time() + 3600, 'bakata_local_fixture_work', [], 'bakata-proof');
    update_option('bakata_migration_delta', ['order' => $new->get_id(),
        'refund' => $refund->get_id(), 'scheduled_action' => $action], false);
}
$ids = get_option('bakata_migration_ids');
$baseline = wc_get_order($ids['baseline_order']);
$newId = !empty($args[1]) ? (int) $args[1] : (int) (get_option('bakata_migration_delta')['order'] ?? 0);
$new = $newId ? wc_get_order($newId) : false;
$pending = wc_get_container()->get(
    \Automattic\WooCommerce\Internal\DataStores\Orders\DataSynchronizer::class
)->get_current_orders_pending_sync_count();
echo wp_json_encode([
    'wp_code' => $GLOBALS['wp_version'], 'wp_db' => (int) get_option('db_version'),
    'woo_code' => WC_VERSION, 'woo_db' => get_option('woocommerce_db_version'),
    'hpos' => \Automattic\WooCommerce\Utilities\OrderUtil::custom_orders_table_usage_is_enabled(),
    'pending_sync' => $pending,
    'baseline_order_id' => $baseline->get_id(), 'baseline_status' => $baseline->get_status(),
    'baseline_transaction' => $baseline->get_transaction_id(),
    'stock' => wc_get_product($ids['product'])->get_stock_quantity(),
    'new_order_id' => $new ? $new->get_id() : null,
    'new_order_status' => $new ? $new->get_status() : null,
    'refunds' => count($baseline->get_refunds()),
    'local_webhook_receipt' => get_option('bakata_local_webhook_receipt') !== false,
    'delta' => get_option('bakata_migration_delta', null),
], JSON_THROW_ON_ERROR);
