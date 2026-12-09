<?php
// Local-only companion to qa/funnel-e2e.mjs: verify the created order, simulate
// the payment confirmation, check idempotency and rehearse cancellation/restock.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)
    || !function_exists('wc_get_order')) {
    throw new RuntimeException('Refusing funnel verification outside isolated CI.');
}
$orderId = (int) getenv('FUNNEL_ORDER_ID');
if ($orderId <= 0) { throw new RuntimeException('FUNNEL_ORDER_ID required.'); }
$products = wc_get_products(['name' => 'CI Funnel Product', 'limit' => 1, 'status' => 'publish', 'return' => 'objects']);
if (!$products) { throw new RuntimeException('Funnel product missing.'); }
$product = $products[0];
$productId = (int) $product->get_id();
$stock = static function () use ($productId): int {
    clean_post_cache($productId);
    return (int) wc_get_product($productId)->get_stock_quantity();
};
$order = wc_get_order($orderId);
if (!$order) { throw new RuntimeException('Order not found.'); }
$items = array_values($order->get_items());
$stockBefore = $stock();
$mailLog = wp_upload_dir()['basedir'] . '/bakata-ci-mail.jsonl';
$mailCount = static fn(): int => is_file($mailLog) ? count(file($mailLog, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES)) : 0;
$mailBefore = $mailCount();
$checks = [
    'single_item' => count($items) === 1,
    'correct_product' => count($items) === 1 && (int) $items[0]->get_product_id() === (int) $product->get_id(),
    'quantity_one' => count($items) === 1 && (int) $items[0]->get_quantity() === 1,
    'currency_cop' => $order->get_currency() === 'COP',
    'colombian_shipping' => $order->get_shipping_country() === 'CO' && $order->get_shipping_state() === 'CO-DC'
        && $order->get_shipping_city() === 'Bogotá' && $order->get_shipping_postcode() === '110111'
        && $order->get_shipping_address_1() === 'Calle de prueba 123'
        && in_array('3000000000', [$order->get_billing_phone(), $order->get_shipping_phone()], true),
    'guest_email' => $order->get_billing_email() === 'funnel-fixture@example.invalid',
    'total_with_shipping' => (int) round((float) $order->get_total() * 100) === 4590000 + 1200000,
    'offline_payment' => $order->get_payment_method() === 'bacs',
    'awaiting_payment' => $order->get_status() === 'on-hold' && !$order->is_paid(),
    'stock_before_is_fixture' => $stockBefore === 4,
];
$adminMail = $mailCount() > 0;
$transaction = 'SIMULATED-' . strtoupper(wp_generate_password(10, false));
$order->payment_complete($transaction);
$paid = wc_get_order($orderId);
$stockPaid = $stock();
$checks['payment_processing'] = $paid->get_status() === 'processing';
$checks['marked_paid'] = $paid->is_paid() && $paid->get_date_paid() !== null;
$checks['transaction_recorded'] = $paid->get_transaction_id() === $transaction;
$checks['stock_reduced_once'] = $stockPaid === 4;
$customerMail = $mailCount() > $mailBefore;
$paid->payment_complete('SIMULATED-DUPLICATE');
$dup = wc_get_order($orderId);
$checks['duplicate_payment_keeps_status'] = $dup->get_status() === 'processing';
$checks['duplicate_payment_no_double_stock'] = $stock() === 4;
$dup->update_status('cancelled', 'Funnel rollback rehearsal');
$rolled = wc_get_order($orderId);
$checks['rollback_cancelled'] = $rolled->get_status() === 'cancelled';
$checks['rollback_restores_stock'] = $stock() === 5;

// Negative lifecycle on a separate synthetic order through Woo CRUD/HPOS only.
$negative = wc_create_order(['status' => 'pending', 'customer_id' => 0]);
$negative->add_product(wc_get_product($productId), 2);
$negative->set_address(['country' => 'CO', 'state' => 'CO-DC', 'city' => 'Bogotá', 'postcode' => '110111'], 'shipping');
$negative->set_payment_method('bacs');
$negative->calculate_totals();
$negative->save();
$negativeId = $negative->get_id();
$stockNegative = $stock();
wc_maybe_reduce_stock_levels($negativeId);
$checks['negative_stock_reduced'] = $stock() === $stockNegative - 2;
wc_get_order($negativeId)->update_status('failed', 'Funnel rejected payment rehearsal');
$checks['rejected_payment_restores_stock'] = $stock() === $stockNegative;
$mailBeforeRetry = $mailCount();
$retry = wc_get_order($negativeId);
$retry->payment_complete('SIMULATED-RETRY');
$checks['retry_after_failure_processing'] = wc_get_order($negativeId)->get_status() === 'processing';
$checks['retry_reduces_stock_once'] = $stock() === $stockNegative - 2;
$checks['retry_notification_created'] = $mailCount() > $mailBeforeRetry;
$mailBeforeDuplicate = $mailCount();
wc_get_order($negativeId)->payment_complete('SIMULATED-RETRY-DUPLICATE');
$checks['duplicate_payment_keeps_negative_status'] = wc_get_order($negativeId)->get_status() === 'processing';
$checks['duplicate_payment_no_duplicate_email'] = $mailCount() === $mailBeforeDuplicate;
wc_get_order($negativeId)->update_status('cancelled', 'Funnel negative rollback');
$checks['cancel_restores_stock'] = $stock() === $stockNegative;
$checks['no_negative_stock'] = $stock() >= 0;

$checks['notification_created'] = $adminMail && $customerMail;
$failed = array_keys(array_filter($checks, static fn(bool $ok): bool => !$ok));
$receipt = ['schema' => 'bakata-funnel-order-receipt-v1', 'order_id' => $orderId,
    'negative_order_id' => $negativeId, 'product_id' => $product->get_id(), 'stock_before' => $stockBefore,
    'stock_after_payment' => $stockPaid, 'stock_after_rollback' => $stock(),
    'transaction' => $transaction, 'checks' => $checks, 'passed' => $failed === [],
    'external_provider_called' => false, 'live_payment' => false];
echo json_encode($receipt, JSON_THROW_ON_ERROR) . "\n";
if ($failed !== []) { throw new RuntimeException('Funnel order checks failed: ' . implode(',', $failed)); }
