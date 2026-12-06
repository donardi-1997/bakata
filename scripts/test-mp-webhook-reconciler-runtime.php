<?php
declare(strict_types=1);

use Bakata\Core\Payments\MercadoPagoWebhookRuntime;
use Bakata\Core\Payments\MercadoPagoWebhookWorkFailure;
use Bakata\Core\Payments\WooCommerceMercadoPagoWebhookReconciler;

if (!defined('ABSPATH')
    || !defined('WP_CLI')
    || !WP_CLI
    || getenv('BAKATA_MP_RECONCILER_RUNTIME_FIXTURE') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)) {
    throw new RuntimeException('Refusing Mercado Pago reconciler fixtures outside disposable local WP-CLI.');
}

if (function_exists('bqi_qa_mp_webhook_enabled') || function_exists('bqi_qa_mp_policy')) {
    throw new RuntimeException('Refusing to override an installed QA payment policy.');
}

if (!function_exists('bqi_qa_mp_webhook_enabled')) {
    function bqi_qa_mp_webhook_enabled(): bool
    {
        return getenv('BAKATA_MP_RECONCILER_RUNTIME_FIXTURE') === '1';
    }
}

if (!function_exists('bqi_qa_mp_policy')) {
    function bqi_qa_mp_policy(): array
    {
        return [
            'allowed_skus' => [$GLOBALS['bakata_mp_reconciler_allowed_sku']],
            'max_item_quantity' => 3,
            'max_order_total' => 250000,
        ];
    }
}

function mp_reconciler_runtime_check(bool $condition, string $label): void
{
    if (!$condition) {
        throw new RuntimeException('Mercado Pago reconciler runtime check failed: ' . $label);
    }
    ++$GLOBALS['bakata_mp_reconciler_checks'];
}

function mp_reconciler_runtime_product(string $name, string $sku, int $stock): int
{
    if (wc_get_product_id_by_sku($sku)) {
        throw new RuntimeException('Synthetic Mercado Pago fixture SKU collision.');
    }

    $product = new WC_Product_Simple();
    $product->set_name($name);
    $product->set_status('draft');
    $product->set_catalog_visibility('hidden');
    $product->set_sku($sku);
    $product->set_regular_price('59900');
    $product->set_price('59900');
    $product->set_manage_stock(true);
    $product->set_stock_quantity($stock);
    $productId = $product->save();
    if ($productId <= 0) {
        throw new RuntimeException('Could not create a synthetic Mercado Pago product.');
    }

    return $productId;
}

function mp_reconciler_runtime_order(
    int $productId,
    string $preferenceId,
    string $paymentMethod = 'woo-mercado-pago-basic',
    ?int $extraProductId = null,
    ?string $existingPaymentId = null,
): WC_Order {
    $order = wc_create_order(['status' => 'pending']);
    if (!$order instanceof WC_Order) {
        throw new RuntimeException('Could not create a synthetic WooCommerce order.');
    }

    $order->set_payment_method($paymentMethod);
    $order->set_currency('COP');
    $order->set_transaction_id('synthetic-existing-transaction');
    $order->add_product(wc_get_product($productId), 1);
    if ($extraProductId !== null) {
        $order->add_product(wc_get_product($extraProductId), 1);
    }
    $order->update_meta_data('_Mercado_Pago_Preference_IDs', $preferenceId);
    if ($existingPaymentId !== null) {
        $order->update_meta_data('_Mercado_Pago_Payment_IDs', $existingPaymentId);
    }
    $order->calculate_totals(false);
    $order->save();

    return $order;
}

/** @param list<int> $productIds */
function mp_reconciler_runtime_snapshot(int $orderId, array $productIds): array
{
    $order = wc_get_order($orderId);
    if (!$order instanceof WC_Order) {
        throw new RuntimeException('Synthetic WooCommerce fixture order disappeared.');
    }

    $lines = [];
    foreach ($order->get_items('line_item') as $item) {
        $product = $item->get_product();
        $itemData = $item->get_data();
        $line = array_intersect_key($itemData, array_flip([
            'id',
            'name',
            'product_id',
            'variation_id',
            'quantity',
            'tax_class',
            'subtotal',
            'subtotal_tax',
            'total',
            'total_tax',
            'taxes',
        ]));
        $line['metadata'] = array_map(
            static fn (WC_Meta_Data $meta): array => $meta->get_data(),
            $item->get_meta_data(),
        );
        $line['sku'] = $product ? (string) $product->get_sku() : '';
        $lines[] = $line;
    }

    sort($productIds);
    $stock = [];
    foreach (array_values(array_unique($productIds)) as $productId) {
        $product = wc_get_product($productId);
        if (!$product instanceof WC_Product) {
            throw new RuntimeException('Synthetic WooCommerce fixture product disappeared.');
        }
        $stock[] = [
            'product_id' => $productId,
            'managed' => (bool) $product->get_manage_stock(),
            'quantity' => $product->get_stock_quantity(),
            'status' => (string) $product->get_stock_status(),
        ];
    }

    return [
        'status' => (string) $order->get_status(),
        'transaction_id' => (string) $order->get_transaction_id(),
        'payment_ids' => $order->get_meta('_Mercado_Pago_Payment_IDs', true),
        'preference_ids' => $order->get_meta('_Mercado_Pago_Preference_IDs', true),
        'total' => (string) $order->get_total(),
        'refunded' => (string) $order->get_total_refunded(),
        'lines' => $lines,
        'stock' => $stock,
    ];
}

function mp_reconciler_runtime_payment(WC_Order $order, string $paymentId, string $preferenceId): array
{
    return [
        'id' => $paymentId,
        'collector_id' => '123456789999',
        'application_id' => MercadoPagoWebhookRuntime::APPLICATION_ID,
        'live_mode' => false,
        'external_reference' => 'WCQA-' . $order->get_id(),
        'preference_id' => $preferenceId,
        'currency_id' => 'COP',
        'transaction_amount' => $order->get_total(),
        'transaction_amount_refunded' => 0,
        'status' => 'pending',
        'date_created' => '2026-12-06T12:00:00Z',
        'transaction_details' => ['total_paid_amount' => 0],
    ];
}

/**
 * @param list<int> $productIds
 * @param array<string, mixed> $payment
 */
function mp_reconciler_runtime_reject_without_mutation(
    WooCommerceMercadoPagoWebhookReconciler $reconciler,
    WC_Order $order,
    array $payment,
    string $sellerId,
    string $expectedReason,
    array $productIds,
    string $label,
): void {
    $before = mp_reconciler_runtime_snapshot((int) $order->get_id(), $productIds);
    try {
        $reconciler->reconcile((string) $payment['id'], $payment, $sellerId);
    } catch (MercadoPagoWebhookWorkFailure $failure) {
        mp_reconciler_runtime_check($failure->reasonCode === $expectedReason, $label . ' rejects with expected reason');
        mp_reconciler_runtime_check(
            mp_reconciler_runtime_snapshot((int) $order->get_id(), $productIds) === $before,
            $label . ' leaves status, transaction, payment metadata, stock and line items unchanged',
        );
        return;
    }

    throw new RuntimeException('Expected Mercado Pago reconciler rejection: ' . $label);
}

require_once ABSPATH . 'wp-admin/includes/plugin.php';

$GLOBALS['bakata_mp_reconciler_checks'] = 0;
$pluginFile = WP_PLUGIN_DIR . '/woocommerce-mercadopago/woocommerce-mercadopago.php';
$pluginData = get_plugin_data($pluginFile, false, false);
mp_reconciler_runtime_check(($pluginData['Version'] ?? '') === '8.11.0', 'pinned Mercado Pago plugin version');
mp_reconciler_runtime_check(
    !is_plugin_active('woocommerce-mercadopago/woocommerce-mercadopago.php'),
    'provider plugin remains inactive',
);
mp_reconciler_runtime_check(
    class_exists(\MercadoPago\Woocommerce\Notification\WebhookNotification::class)
        && method_exists(
            \MercadoPago\Woocommerce\Notification\WebhookNotification::class,
            'handleSuccessfulRequestInternal',
        ),
    'pinned native notification handler is loaded',
);
mp_reconciler_runtime_check(
    isset($GLOBALS['mercadopago'])
        && $GLOBALS['mercadopago'] instanceof \MercadoPago\Woocommerce\WoocommerceMercadoPago
        && $GLOBALS['mercadopago']->booted(),
    'pinned plugin runtime booted without plugin activation',
);

// The runtime class requires a non-empty gate secret, but this sentinel is
// synthetic, process-local and never used to sign or send a request.
putenv('BQI_QA_MP_WEBHOOK_SECRET=mp-reconciler-fixture-only-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx');
$GLOBALS['bakata_mp_reconciler_allowed_sku'] = 'MP-CI-SYN-' . strtoupper(bin2hex(random_bytes(5)));

mp_reconciler_runtime_check(
    MercadoPagoWebhookRuntime::enabled(),
    'test-only reconciliation gate is scoped to the WP-CLI fixture',
);

$gatewaySettings = get_option('woocommerce_woo-mercado-pago-basic_settings', []);
mp_reconciler_runtime_check(
    !is_array($gatewaySettings)
        || !in_array($gatewaySettings['enabled'] ?? 'no', ['yes', true, 1, '1'], true),
    'Basic gateway setting remains disabled',
);
$credentialOptions = [
    '_mp_access_token_test',
    '_mp_access_token_prod',
    '_mp_public_key_test',
    '_mp_public_key_prod',
    'subscriptions_access_token_test',
    'subscriptions_access_token_prod',
    'subscriptions_public_key_test',
    'subscriptions_public_key_prod',
];
$hasProviderCredentials = false;
foreach ($credentialOptions as $credentialOption) {
    $hasProviderCredentials = $hasProviderCredentials || get_option($credentialOption, '') !== '';
}
mp_reconciler_runtime_check(!$hasProviderCredentials, 'no Mercado Pago credentials are configured');

$woo = WC();
$gateways = $woo->payment_gateways()->payment_gateways();
$gateway = is_array($gateways) ? ($gateways['woo-mercado-pago-basic'] ?? null) : null;
mp_reconciler_runtime_check(
    $gateway instanceof \MercadoPago\Woocommerce\Interfaces\MercadoPagoGatewayInterface
        && !in_array($gateway->enabled, ['yes', true, 1, '1'], true),
    'native Basic gateway is present but disabled',
);

foreach (['beta', 'prod'] as $environment) {
    delete_transient(sha1(sprintf('%senv%spk%s', 'getPaymentMethods', $environment, '')));
}

mp_reconciler_runtime_check(
    ($GLOBALS['bakata_mp_reconciler_http_attempts'] ?? -1) === 0
        && ($GLOBALS['bakata_mp_reconciler_mail_attempts'] ?? -1) === 0,
    'plugin bootstrap made no HTTP or mail attempt',
);

$allowedSku = $GLOBALS['bakata_mp_reconciler_allowed_sku'];
$otherSku = $allowedSku . '-OTHER';
$productIds = [];
$orderIds = [];
$invalidCases = 0;

try {
    $productIds[] = mp_reconciler_runtime_product('Synthetic MP reconciliation fixture', $allowedSku, 9);
    $productIds[] = mp_reconciler_runtime_product('Synthetic non-allowlisted fixture', $otherSku, 4);
    $reconciler = new WooCommerceMercadoPagoWebhookReconciler();

    $preferenceId = 'ci-preference-' . bin2hex(random_bytes(5));
    $validOrder = mp_reconciler_runtime_order($productIds[0], $preferenceId);
    $orderIds[] = (int) $validOrder->get_id();
    $validPaymentId = '123456789001';
    $validPayment = mp_reconciler_runtime_payment($validOrder, $validPaymentId, $preferenceId);
    $validBefore = mp_reconciler_runtime_snapshot((int) $validOrder->get_id(), [$productIds[0]]);
    $reconciler->reconcile($validPaymentId, $validPayment, '123456789999');
    $validAfter = mp_reconciler_runtime_snapshot((int) $validOrder->get_id(), [$productIds[0]]);
    mp_reconciler_runtime_check(
        $validAfter['status'] === 'pending'
            && $validAfter['payment_ids'] === $validPaymentId
            && $validAfter['transaction_id'] === $validBefore['transaction_id']
            && $validAfter['lines'] === $validBefore['lines']
            && $validAfter['stock'] === $validBefore['stock'],
        'valid synthetic correlation reaches the native pending handler without payment or stock reduction',
    );

    $scenarios = [
        [
            'label' => 'malformed external reference',
            'reason' => 'external-reference-invalid',
            'payment' => static function (array $payment): array {
                $payment['external_reference'] = 'not-a-Woo-order';
                return $payment;
            },
        ],
        [
            'label' => 'missing WooCommerce order',
            'reason' => 'woo-order-not-correlated',
            'payment' => static function (array $payment): array {
                $payment['external_reference'] = 'WCQA-999999999';
                return $payment;
            },
        ],
        [
            'label' => 'wrong WooCommerce payment method',
            'reason' => 'woo-order-not-correlated',
            'payment' => static fn (array $payment): array => $payment,
            'method' => 'bacs',
        ],
        [
            'label' => 'non-synthetic line item',
            'reason' => 'woo-order-not-synthetic',
            'payment' => static fn (array $payment): array => $payment,
            'extra_product' => true,
        ],
        [
            'label' => 'preference mismatch',
            'reason' => 'preference-correlation-mismatch',
            'payment' => static function (array $payment): array {
                $payment['preference_id'] = 'another-preference';
                return $payment;
            },
        ],
        [
            'label' => 'conflicting payment identity',
            'reason' => 'payment-id-conflict',
            'payment' => static fn (array $payment): array => $payment,
            'existing_payment_id' => '123456789098',
        ],
        [
            'label' => 'seller mismatch',
            'reason' => 'canonical-seller-mismatch',
            'payment' => static fn (array $payment): array => $payment,
            'seller' => '123456789998',
        ],
        [
            'label' => 'application mismatch',
            'reason' => 'canonical-application-or-environment-mismatch',
            'payment' => static function (array $payment): array {
                $payment['application_id'] = 'other-application';
                return $payment;
            },
        ],
        [
            'label' => 'live-mode payment',
            'reason' => 'canonical-application-or-environment-mismatch',
            'payment' => static function (array $payment): array {
                $payment['live_mode'] = true;
                return $payment;
            },
        ],
        [
            'label' => 'amount mismatch',
            'reason' => 'payment-amount-or-currency-mismatch',
            'payment' => static function (array $payment): array {
                $payment['transaction_amount'] = (float) $payment['transaction_amount'] + 1;
                return $payment;
            },
        ],
        [
            'label' => 'currency mismatch',
            'reason' => 'payment-amount-or-currency-mismatch',
            'payment' => static function (array $payment): array {
                $payment['currency_id'] = 'USD';
                return $payment;
            },
        ],
        [
            'label' => 'refund ledger mismatch',
            'reason' => 'refund-ledger-mismatch',
            'payment' => static function (array $payment): array {
                $payment['transaction_amount_refunded'] = 1;
                return $payment;
            },
        ],
    ];
    mp_reconciler_runtime_check(
        !wc_get_order(999999999),
        'missing-order fixture ID does not identify an existing order',
    );

    foreach ($scenarios as $index => $scenario) {
        $casePreference = 'ci-preference-' . bin2hex(random_bytes(5));
        $extraProductId = ($scenario['extra_product'] ?? false) ? $productIds[1] : null;
        $order = mp_reconciler_runtime_order(
            $productIds[0],
            $casePreference,
            $scenario['method'] ?? 'woo-mercado-pago-basic',
            $extraProductId,
            $scenario['existing_payment_id'] ?? null,
        );
        $orderIds[] = (int) $order->get_id();
        $paymentId = (string) (123456789010 + $index);
        $payment = ($scenario['payment'])(
            mp_reconciler_runtime_payment($order, $paymentId, $casePreference),
        );
        mp_reconciler_runtime_reject_without_mutation(
            $reconciler,
            $order,
            $payment,
            $scenario['seller'] ?? '123456789999',
            $scenario['reason'],
            $productIds,
            $scenario['label'],
        );
        ++$invalidCases;
    }

    mp_reconciler_runtime_check(
        $invalidCases === 12,
        'all twelve rejected scenarios are covered',
    );
    mp_reconciler_runtime_check(
        ($GLOBALS['bakata_mp_reconciler_http_attempts'] ?? -1) === 0
            && ($GLOBALS['bakata_mp_reconciler_mail_attempts'] ?? -1) === 0,
        'reconciliation made no HTTP or mail attempt',
    );
} finally {
    foreach (array_reverse($orderIds) as $orderId) {
        $order = wc_get_order($orderId);
        if ($order instanceof WC_Order) {
            $order->delete(true);
        }
    }
    foreach (array_reverse($productIds) as $productId) {
        $product = wc_get_product($productId);
        if ($product instanceof WC_Product) {
            $product->delete(true);
        }
    }
}

echo 'Mercado Pago 8.11.0 reconciler runtime passed: valid synthetic correlation; '
    . $invalidCases
    . ' rejected snapshots unchanged; plugin not activated, gateway disabled; no HTTP, mail or provider credentials.'
    . PHP_EOL;
