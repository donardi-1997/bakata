<?php
/**
 * Create one idempotent local demo order using WooCommerce CRUD APIs.
 * Run with: wp eval-file /opt/bakata/scripts/smoke-demo-order.php
 */

if (! defined('WP_CLI') || ! WP_CLI) {
    exit("This script must run through WP-CLI.\n");
}

if (! class_exists('WooCommerce')) {
    WP_CLI::error('WooCommerce must be active before creating the demo order.');
}

$existing_orders = wc_get_orders([
    'limit' => 1,
    'return' => 'objects',
    'meta_key' => '_bakata_demo_order',
    'meta_value' => '1',
]);

if ($existing_orders) {
    WP_CLI::success(sprintf('Demo order already exists: #%d', $existing_orders[0]->get_id()));
    return;
}

$product_id = wc_get_product_id_by_sku('BAK-DEMO-001');
$product = $product_id ? wc_get_product($product_id) : false;

if (! $product) {
    WP_CLI::error('BAK-DEMO-001 is missing. Run seed-demo-catalog.php first.');
}

$order = wc_create_order(['created_via' => 'bakata-demo']);

if (is_wp_error($order)) {
    WP_CLI::error($order->get_error_message());
}

$order->set_billing_first_name('Cliente');
$order->set_billing_last_name('Prueba');
$order->set_billing_email('cliente-prueba@example.test');
$order->set_billing_phone('3000000000');
$order->set_billing_country('CO');
$order->set_billing_address_1('Dirección de prueba 123');
$order->set_billing_city('Bogotá');
$order->set_billing_state('DC');
$order->set_billing_postcode('110111');
$order->add_product($product, 1);
$order->set_payment_method('bacs');
$order->set_payment_method_title('Transferencia de prueba');
$order->update_meta_data('_bakata_demo_order', '1');
$order->add_order_note('Pedido ficticio local para validar el flujo WooCommerce. No procesar ni despachar.');
$order->calculate_totals();
$order->set_status('pending');
$order->save();

WP_CLI::success(sprintf('Demo order created: #%d, total %s COP', $order->get_id(), $order->get_total()));
