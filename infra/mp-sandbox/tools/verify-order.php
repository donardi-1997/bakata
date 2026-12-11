<?php
declare(strict_types=1);
/**
 * Verify one Mercado Pago Checkout Pro sandbox order against the canonical API.
 *
 * Runs inside the isolated WordPress container (the only service with egress
 * under the sandbox guard):
 *
 *   docker compose exec -T wordpress php /tools/verify-order.php <order_id> [--sync]
 *   docker compose exec -T wordpress php /tools/verify-order.php --self-test
 *
 * The return URL is never accepted as proof. It prints only order/payment
 * identifiers, amounts, statuses and failure codes; it never prints tokens,
 * public keys, buyer data or full provider payloads.
 */
if (PHP_SAPI !== 'cli') {
    fwrite(STDERR, "CLI only.\n");
    exit(2);
}

function bakata_mp_sandbox_expected_statuses(string $paymentStatus): array
{
    return match ($paymentStatus) {
        'approved' => ['processing', 'completed'],
        'pending' => ['pending'],
        'in_process', 'in_mediation' => ['on-hold'],
        'rejected' => ['failed'],
        'cancelled' => ['cancelled'],
        'refunded', 'charged_back' => ['refunded'],
        default => [],
    };
}

/**
 * Normalize bounded sandbox COP amounts to integer hundredths of a peso.
 * Never round away a fractional-cent discrepancy or accept non-finite values.
 */
function bakata_mp_sandbox_minor_units(mixed $value): ?int
{
    if (is_string($value)) {
        if (preg_match('/\A[0-9]{1,6}(?:\.[0-9]{1,2})?\z/D', $value) !== 1) {
            return null;
        }
    } elseif (!is_int($value) && !is_float($value)) {
        return null;
    }
    $number = (float) $value;
    if (!is_finite($number) || $number < 0 || $number > 300000) {
        return null;
    }
    $scaled = $number * 100;
    $minor = round($scaled);
    if (abs($scaled - $minor) > 0.00000001) {
        return null;
    }
    return (int) $minor;
}

/**
 * Pure comparison used by the runtime and by --self-test.
 *
 * @param array<string,mixed> $payment
 * @param array<string,mixed> $order
 * @return list<string>
 */
function bakata_mp_sandbox_payment_failures(
    array $payment,
    array $order,
    string $sellerId,
    string $applicationId
): array {
    $failures = [];
    $paymentId = (string) ($payment['id'] ?? '');
    $paymentIds = $order['payment_ids'] ?? [];
    if (!is_array($paymentIds) || count($paymentIds) !== 1 || (string) $paymentIds[0] !== $paymentId) {
        $failures[] = 'payment-identity-mismatch';
    }
    if ($sellerId === '' || (string) ($payment['collector_id'] ?? '') !== $sellerId) {
        $failures[] = 'seller-mismatch';
    }
    if ($applicationId === '' || (string) ($payment['application_id'] ?? '') !== $applicationId) {
        $failures[] = 'application-mismatch';
    }
    if (($payment['live_mode'] ?? null) !== false) {
        $failures[] = 'live-mode-not-false';
    }
    if ((string) ($payment['external_reference'] ?? '') !== 'WCQA-' . (int) ($order['order_id'] ?? 0)) {
        $failures[] = 'external-reference-mismatch';
    }
    if ((string) ($order['preference_id'] ?? '') === ''
        || (string) ($payment['preference_id'] ?? '') !== (string) $order['preference_id']) {
        $failures[] = 'preference-mismatch';
    }
    if ((string) ($payment['currency_id'] ?? '') !== 'COP'
        || (string) ($order['currency'] ?? '') !== 'COP') {
        $failures[] = 'currency-mismatch';
    }
    $paymentTotal = bakata_mp_sandbox_minor_units($payment['transaction_amount'] ?? null);
    $orderTotal = bakata_mp_sandbox_minor_units($order['total'] ?? null);
    $paymentRefund = bakata_mp_sandbox_minor_units($payment['transaction_amount_refunded'] ?? null);
    $orderRefund = bakata_mp_sandbox_minor_units($order['refunded'] ?? null);
    if ($paymentTotal === null || $orderTotal === null || $paymentTotal <= 0 || $orderTotal <= 0) {
        $failures[] = 'amount-invalid';
    }
    if ($paymentTotal === null || $orderTotal === null || $paymentTotal !== $orderTotal) {
        $failures[] = 'amount-mismatch';
    }
    if ($paymentRefund === null || $orderRefund === null
        || ($paymentTotal !== null && $paymentRefund > $paymentTotal)
        || ($orderTotal !== null && $orderRefund > $orderTotal)) {
        $failures[] = 'refund-amount-invalid';
    }
    if ($paymentRefund === null || $orderRefund === null || $paymentRefund !== $orderRefund) {
        $failures[] = 'refund-ledger-mismatch';
    }
    $status = (string) ($payment['status'] ?? '');
    $expected = bakata_mp_sandbox_expected_statuses($status);
    if ($expected === []) {
        $failures[] = 'payment-status-unsupported';
    } elseif (!in_array((string) ($order['status'] ?? ''), $expected, true)) {
        $failures[] = 'woo-status-mismatch';
    }
    if ($status === 'approved') {
        if (($order['date_paid'] ?? false) !== true) {
            $failures[] = 'date-paid-missing';
        }
        if (($order['stock_reduced'] ?? false) !== true) {
            $failures[] = 'stock-not-reduced';
        }
    }
    if ($status === 'refunded'
        && ($paymentRefund === null || $orderTotal === null || $paymentRefund !== $orderTotal)) {
        $failures[] = 'full-refund-total-mismatch';
    }
    if ($status === 'approved' && $paymentTotal !== null && $paymentTotal > 0
        && $paymentRefund === $paymentTotal) {
        $failures[] = 'fully-refunded-payment-still-approved';
    }
    $skus = $order['skus'] ?? [];
    if (!is_array($skus) || $skus === []
        || array_diff($skus, ['QA-SYN-001', 'QA-SYN-002', 'QA-SYN-003']) !== []) {
        $failures[] = 'catalog-not-synthetic';
    }
    return array_values(array_unique($failures));
}

/** Only a successful canonical API response may establish payment evidence. */
function bakata_mp_sandbox_canonical_body(int $httpStatus, string $body): ?array
{
    if ($httpStatus !== 200) {
        return null;
    }
    $decoded = json_decode($body, true);
    return is_array($decoded) && $decoded !== [] && !array_is_list($decoded) ? $decoded : null;
}

function bakata_mp_sandbox_sync_failures(bool $requested, string $result): array
{
    return $requested && $result !== 'ok' ? ['native-sync-failed'] : [];
}

function bakata_mp_sandbox_self_test(): int
{
    $order = [
        'order_id' => 12, 'total' => 59900.0, 'currency' => 'COP',
        'status' => 'processing', 'payment_ids' => ['111'], 'preference_id' => 'pref-1',
        'refunded' => 0.0, 'date_paid' => true, 'stock_reduced' => true,
        'skus' => ['QA-SYN-001'],
    ];
    $payment = [
        'id' => '111', 'collector_id' => '3898725550',
        'application_id' => '6096362535288103', 'live_mode' => false,
        'external_reference' => 'WCQA-12', 'preference_id' => 'pref-1',
        'currency_id' => 'COP', 'transaction_amount' => 59900.0,
        'transaction_amount_refunded' => 0.0, 'status' => 'approved',
    ];
    $cases = 0;
    $check = static function (bool $condition, string $label) use (&$cases): void {
        $cases++;
        if (!$condition) {
            throw new RuntimeException('self-test failed: ' . $label);
        }
    };
    $failures = static fn (array $changedPayment, array $changedOrder = []) => bakata_mp_sandbox_payment_failures(
        $changedPayment + $payment,
        $changedOrder + $order,
        '3898725550',
        '6096362535288103',
    );
    $check($failures([]) === [], 'valid canonical payment accepted');
    $mutations = [
        ['payment', 'collector_id', '1', 'seller-mismatch'],
        ['payment', 'application_id', 'other', 'application-mismatch'],
        ['payment', 'live_mode', true, 'live-mode-not-false'],
        ['payment', 'external_reference', 'WCQA-13', 'external-reference-mismatch'],
        ['payment', 'preference_id', 'other', 'preference-mismatch'],
        ['payment', 'currency_id', 'USD', 'currency-mismatch'],
        ['payment', 'transaction_amount', 1, 'amount-mismatch'],
        ['payment', 'transaction_amount_refunded', 1000, 'refund-ledger-mismatch'],
        ['payment', 'status', 'unknown', 'payment-status-unsupported'],
        ['order', 'status', 'pending', 'woo-status-mismatch'],
        ['order', 'date_paid', false, 'date-paid-missing'],
        ['order', 'stock_reduced', false, 'stock-not-reduced'],
        ['order', 'skus', ['OTHER-SKU'], 'catalog-not-synthetic'],
        ['order', 'payment_ids', ['111', '222'], 'payment-identity-mismatch'],
    ];
    foreach ($mutations as [$target, $field, $value, $expected]) {
        $changedPayment = $target === 'payment' ? [$field => $value] : [];
        $changedOrder = $target === 'order' ? [$field => $value] : [];
        $check(in_array($expected, $failures($changedPayment, $changedOrder), true), $expected);
    }
    $expectedMap = [
        'approved' => ['processing', 'completed'], 'pending' => ['pending'],
        'in_process' => ['on-hold'], 'rejected' => ['failed'],
        'cancelled' => ['cancelled'], 'refunded' => ['refunded'],
        'charged_back' => ['refunded'], 'unknown' => [],
    ];
    foreach ($expectedMap as $status => $expected) {
        $check(bakata_mp_sandbox_expected_statuses($status) === $expected, 'status map ' . $status);
    }
    foreach ([0, -1, 300001, INF, NAN, '5e4', '59900.001', 59900.001, true] as $invalidTotal) {
        $check(in_array('amount-invalid', $failures(
            ['transaction_amount' => $invalidTotal], ['total' => $invalidTotal]
        ), true), 'reject invalid total');
    }
    foreach ([-1, 60000, NAN, '0.001'] as $invalidRefund) {
        $check(in_array('refund-amount-invalid', $failures(
            ['transaction_amount_refunded' => $invalidRefund], ['refunded' => $invalidRefund]
        ), true), 'reject invalid refund');
    }
    $check($failures(['transaction_amount' => 59900.01], ['total' => '59900.01']) === [], 'exact decimal amount');
    $check(in_array('amount-mismatch', $failures(['transaction_amount' => 59900.01]), true), 'one cent mismatch');
    $check($failures(['transaction_amount_refunded' => 1000], ['refunded' => '1000.00']) === [], 'valid partial refund');
    $check(in_array('fully-refunded-payment-still-approved', $failures(
        ['transaction_amount_refunded' => 59900], ['refunded' => 59900]
    ), true), 'approved with full refund');
    $check($failures(['transaction_amount_refunded' => 59900, 'status' => 'refunded'],
        ['refunded' => 59900, 'status' => 'refunded']) === [], 'valid full refund');
    $check(in_array('full-refund-total-mismatch', $failures(
        ['transaction_amount_refunded' => 1000, 'status' => 'refunded'],
        ['refunded' => 1000, 'status' => 'refunded']
    ), true), 'refunded with partial amount');
    $body = '{"id":"111","status":"approved"}';
    $check(bakata_mp_sandbox_canonical_body(200, $body) === ['id' => '111', 'status' => 'approved'], 'HTTP 200 object');
    foreach ([201, 302, 401, 404, 429, 500] as $httpStatus) {
        $check(bakata_mp_sandbox_canonical_body($httpStatus, $body) === null, 'reject HTTP ' . $httpStatus);
    }
    foreach (['not json', 'null', '[]', '{}', '[1,2]'] as $invalidBody) {
        $check(bakata_mp_sandbox_canonical_body(200, $invalidBody) === null, 'reject invalid canonical body');
    }
    $check(bakata_mp_sandbox_sync_failures(false, 'not-requested') === [], 'no sync requested');
    $check(bakata_mp_sandbox_sync_failures(true, 'ok') === [], 'sync succeeded');
    $check(bakata_mp_sandbox_sync_failures(true, 'error:RuntimeException') === ['native-sync-failed'], 'requested sync failed');
    $check(bakata_mp_sandbox_sync_failures(true, 'not-requested') === ['native-sync-failed'], 'requested sync missing');
    echo json_encode(['self_test' => 'ok', 'cases' => $cases], JSON_THROW_ON_ERROR), PHP_EOL;
    return 0;
}

$arguments = array_slice($argv, 1);
$selfTest = in_array('--self-test', $arguments, true);
$sync = in_array('--sync', $arguments, true);
$orderId = 0;
foreach ($arguments as $argument) {
    if (preg_match('/\A[1-9][0-9]{0,8}\z/D', $argument) === 1) {
        $orderId = (int) $argument;
    }
}

if ($selfTest) {
    exit(bakata_mp_sandbox_self_test());
}

require '/var/www/html/wp-load.php';

if ($orderId === 0) {
    fwrite(STDERR, "usage: verify-order.php <order_id> [--sync] | --self-test\n");
    exit(2);
}
if (!function_exists('bakata_mp_sandbox_ready') || !bakata_mp_sandbox_ready()) {
    fwrite(STDERR, "sandbox identity is not ready (test mode, test_user or test token missing)\n");
    exit(2);
}
$order = wc_get_order($orderId);
if (!$order) {
    fwrite(STDERR, "order not found\n");
    exit(2);
}
if ($order->get_payment_method() !== 'woo-mercado-pago-basic') {
    fwrite(STDERR, "order is not a Mercado Pago Checkout Pro order\n");
    exit(2);
}

$syncResult = 'not-requested';
if ($sync) {
    $mp = $GLOBALS['mercadopago'] ?? null;
    if (!is_object($mp) || !isset($mp->hooks->order)
        || !method_exists($mp->hooks->order, 'syncOrderStatus')) {
        fwrite(STDERR, "native Mercado Pago order reconciliation is unavailable\n");
        exit(2);
    }
    try {
        $mp->hooks->order->syncOrderStatus($order);
        $syncResult = 'ok';
    } catch (Throwable $error) {
        $syncResult = 'error:' . get_class($error);
    }
    $order = wc_get_order($orderId);
}

$token = get_option('_mp_access_token_test', '');
$applicationId = (string) get_option('_mp_client_id', '');
$request = static function (string $path) use ($token) {
    return wp_remote_get('https://api.mercadopago.com' . $path, [
        'timeout' => 20,
        'redirection' => 0,
        'sslverify' => true,
        'reject_unsafe_urls' => true,
        'headers' => ['Authorization' => 'Bearer ' . $token],
    ]);
};

$sellerResponse = $request('/users/me');
$seller = is_wp_error($sellerResponse)
    ? []
    : bakata_mp_sandbox_canonical_body((int) wp_remote_retrieve_response_code($sellerResponse), (string) wp_remote_retrieve_body($sellerResponse));
$seller = is_array($seller) ? $seller : [];
$sellerId = (string) ($seller['id'] ?? '');
$sellerTags = is_array($seller['tags'] ?? null) ? $seller['tags'] : [];

$paymentIds = $order->get_meta('_Mercado_Pago_Payment_IDs');
if (is_string($paymentIds)) {
    $paymentIds = array_values(array_filter(preg_split('/[\s,]+/', $paymentIds) ?: []));
}
$paymentIds = is_array($paymentIds) ? array_values(array_map('strval', $paymentIds)) : [];
if ($paymentIds === [] && $order->get_transaction_id() !== '') {
    $paymentIds = [(string) $order->get_transaction_id()];
}
$preferenceIds = $order->get_meta('_Mercado_Pago_Preference_IDs');
if (is_array($preferenceIds)) {
    $preferenceIds = $preferenceIds[0] ?? '';
}
$skus = [];
foreach ($order->get_items() as $item) {
    $product = $item->get_product();
    $skus[] = $product ? (string) $product->get_sku() : 'missing';
}

$snapshot = [
    'order_id' => $orderId,
    'total' => $order->get_total('edit'),
    'currency' => (string) $order->get_currency(),
    'status' => (string) $order->get_status(),
    'payment_ids' => $paymentIds,
    'preference_id' => (string) $preferenceIds,
    'refunded' => $order->get_total_refunded(),
    'date_paid' => $order->get_date_paid() !== null,
    'stock_reduced' => in_array($order->get_meta('_order_stock_reduced'), [true, 'yes', 1, '1'], true),
    'skus' => $skus,
];

$report = [
    'schema' => 'bakata-mp-sandbox-order-v1',
    'order' => $snapshot,
    'sync' => $syncResult,
    'seller' => [
        'id' => $sellerId,
        'site_id' => (string) ($seller['site_id'] ?? ''),
        'test_user' => in_array('test_user', $sellerTags, true),
    ],
    'application_id' => $applicationId,
    'payments' => [],
    'failures' => bakata_mp_sandbox_sync_failures($sync, $syncResult),
];

if ($seller === []) {
    $report['failures'][] = 'seller-read-failed';
}

if (!in_array('test_user', $sellerTags, true)) {
    $report['failures'][] = 'seller-not-test-user';
}
if ((string) ($seller['site_id'] ?? '') !== 'MCO') {
    $report['failures'][] = 'seller-site-not-colombia';
}
if ($paymentIds === []) {
    $report['failures'][] = 'payment-id-missing';
}
foreach ($paymentIds as $paymentId) {
    if (preg_match('/\A[1-9][0-9]{0,31}\z/D', $paymentId) !== 1) {
        $report['failures'][] = 'payment-id-invalid';
        continue;
    }
    $response = $request('/v1/payments/' . $paymentId);
    $payment = is_wp_error($response)
        ? null
        : bakata_mp_sandbox_canonical_body((int) wp_remote_retrieve_response_code($response), (string) wp_remote_retrieve_body($response));
    if (!is_array($payment)) {
        $report['failures'][] = 'payment-read-failed';
        continue;
    }
    $report['payments'][] = [
        'id' => (string) ($payment['id'] ?? ''),
        'status' => (string) ($payment['status'] ?? ''),
        'status_detail' => (string) ($payment['status_detail'] ?? ''),
        'amount' => $payment['transaction_amount'] ?? null,
        'refunded' => $payment['transaction_amount_refunded'] ?? null,
        'currency' => (string) ($payment['currency_id'] ?? ''),
        'external_reference' => (string) ($payment['external_reference'] ?? ''),
    ];
    foreach (bakata_mp_sandbox_payment_failures($payment, $snapshot, $sellerId, $applicationId) as $failure) {
        $report['failures'][] = $failure;
    }
}
$report['failures'] = array_values(array_unique($report['failures']));
$report['ok'] = $report['failures'] === [];
echo wp_json_encode($report, JSON_UNESCAPED_SLASHES), PHP_EOL;
exit($report['ok'] ? 0 : 1);
