<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use DateTimeImmutable;
use DateTimeZone;
use RuntimeException;
use Throwable;

/** Public ingress is registered only by a separate, fail-closed QA approval. */
final class MercadoPagoWebhookRuntime
{
    public const ROUTE = '/bakata/v1/mercadopago/payment';
    public const HOOK = 'bakata_mp_webhook_process';
    public const POLL_HOOK = 'bakata_mp_webhook_poll';
    private const SCOPE = 'qa.bakata.store.checkout-pro';
    public const APPLICATION_ID = '6096362535288103';
    private const MAX_BODY_BYTES = 16384;

    public static function register(): void
    {
        add_filter('cron_schedules', [self::class, 'cronSchedules']);
        add_action('init', [self::class, 'schedulePoll'], 40);
        add_action('rest_api_init', [self::class, 'registerRoute']);
        add_action(self::HOOK, [self::class, 'runWorker']);
        add_action(self::POLL_HOOK, [self::class, 'runWorker']);
        if (defined('WP_CLI') && WP_CLI && class_exists('\\WP_CLI')) {
            \WP_CLI::add_command(
                'bakata-mp-webhook-install',
                static function (array $args, array $assocArgs): void {
                    if ($args !== [] || $assocArgs !== []) {
                        \WP_CLI::error('This command does not accept arguments.');
                    }
                    $host = wp_parse_url(home_url(), PHP_URL_HOST);
                    if (wp_get_environment_type() !== 'staging' || $host !== 'qa.bakata.store') {
                        \WP_CLI::error('Webhook schema installation is limited to the Bakatá QA site.');
                    }
                    global $wpdb;
                    if (!isset($wpdb) || !$wpdb instanceof \wpdb) {
                        \WP_CLI::error('WordPress database connection unavailable.');
                    }
                    (new WpMercadoPagoWebhookWorkQueue($wpdb, self::SCOPE))->install();
                    \WP_CLI::success('Mercado Pago QA webhook inbox schema is ready; no runtime approval was changed.');
                },
            );
        }
    }

    public static function cronSchedules(array $schedules): array
    {
        $schedules['bakata_mp_webhook_every_five_minutes'] = [
            'interval' => 300,
            'display' => 'Bakatá Mercado Pago webhook retry poll',
        ];
        return $schedules;
    }

    public static function schedulePoll(): void
    {
        if (!self::enabled()
            || !function_exists('wp_next_scheduled')
            || !function_exists('wp_schedule_event')
            || wp_next_scheduled(self::POLL_HOOK)) {
            return;
        }
        wp_schedule_event(
            time() + 60,
            'bakata_mp_webhook_every_five_minutes',
            self::POLL_HOOK,
        );
    }

    public static function enabled(): bool
    {
        return function_exists('bqi_qa_mp_webhook_enabled')
            && bqi_qa_mp_webhook_enabled() === true
            && self::secret() !== '';
    }

    public static function registerRoute(): void
    {
        if (!self::enabled()) {
            return;
        }
        register_rest_route('bakata/v1', '/mercadopago/payment', [
            'methods' => 'POST',
            'callback' => [self::class, 'receive'],
            // The public capability boundary is the provider HMAC below.
            'permission_callback' => static fn (): bool => true,
        ]);
    }

    public static function receive(\WP_REST_Request $request): \WP_REST_Response
    {
        if (!self::enabled() || $request->get_method() !== 'POST') {
            return new \WP_REST_Response(['error' => 'not_found'], 404);
        }
        $body = $request->get_body();
        if (!is_string($body) || strlen($body) < 2 || strlen($body) > self::MAX_BODY_BYTES) {
            return new \WP_REST_Response(['error' => 'invalid_request'], 400);
        }

        $rawQuery = (string) ($_SERVER['QUERY_STRING'] ?? '');
        try {
            global $wpdb;
            if (!isset($wpdb) || !$wpdb instanceof \wpdb) {
                return new \WP_REST_Response(['error' => 'temporarily_unavailable'], 503);
            }
            $queue = new WpMercadoPagoWebhookWorkQueue($wpdb, self::SCOPE);
            $receiver = new MercadoPagoWebhookReceiver(
                self::receipt(),
                $queue,
                self::secret(),
            );
            $accepted = $receiver->receive(
                'POST',
                $rawQuery,
                $body,
                (string) $request->get_header('x-signature'),
                self::singleHeader($request, 'x-request-id'),
                (int) floor(microtime(true) * 1000),
            );
            if (!self::scheduleWorker(5)) {
                // Keep the durable queue row. Mercado Pago retries; an identical
                // retry may schedule it without creating another work item.
                return new \WP_REST_Response(['error' => 'temporarily_unavailable'], 503);
            }

            if (function_exists('wc_get_logger')) {
                wc_get_logger()->info(
                    'Authenticated Mercado Pago payment delivery accepted.',
                    [
                        'source' => 'bakata-mp-webhook',
                        'correlation_id' => $accepted['correlation_id'],
                        'duplicate' => $accepted['status'] === 'duplicate',
                    ],
                );
            }
            return new \WP_REST_Response(['received' => true], 200);
        } catch (RuntimeException $error) {
            $message = $error->getMessage();
            $status = match ($message) {
                'Mercado Pago webhook signature rejected.' => 401,
                'Mercado Pago webhook delivery receipt rejected.' => 400,
                'Mercado Pago webhook delivery identity conflict.' => 409,
                default => 503,
            };
            if ($status === 503 && function_exists('wc_get_logger')) {
                wc_get_logger()->warning(
                    'Mercado Pago notification intake deferred.',
                    ['source' => 'bakata-mp-webhook', 'reason_code' => 'queue-unavailable'],
                );
            }
            return new \WP_REST_Response(['error' => 'notification_not_accepted'], $status);
        } catch (Throwable) {
            return new \WP_REST_Response(['error' => 'temporarily_unavailable'], 503);
        }
    }

    public static function runWorker(): void
    {
        if (!self::enabled() || !isset($GLOBALS['wpdb'])) {
            return;
        }
        try {
            $queue = new WpMercadoPagoWebhookWorkQueue($GLOBALS['wpdb'], self::SCOPE);
            $provider = self::provider();
            $reconciler = new WooCommerceMercadoPagoWebhookReconciler();
            $worker = new MercadoPagoWebhookWorker($queue, $provider, $reconciler);
            $summary = $worker->run(new DateTimeImmutable('now', new DateTimeZone('UTC')), 5);
            if (array_sum($summary) > 0) {
                if (function_exists('wc_get_logger')) {
                    wc_get_logger()->info(
                        'Mercado Pago notification worker pass completed.',
                        ['source' => 'bakata-mp-webhook', ...$summary],
                    );
                }
                self::scheduleWorker(($summary['retried'] ?? 0) > 0 ? 30 : 5);
            }
        } catch (Throwable) {
            if (function_exists('wc_get_logger')) {
                wc_get_logger()->warning(
                    'Mercado Pago notification worker unavailable.',
                    ['source' => 'bakata-mp-webhook', 'reason_code' => 'worker-unavailable'],
                );
            }
        }
    }

    private static function receipt(): MercadoPagoWebhookReceipt
    {
        // verifyPaymentQuery() is pure; durable work is stored in its own queue.
        return new MercadoPagoWebhookReceipt(null, self::SCOPE);
    }

    private static function secret(): string
    {
        $secret = getenv('BQI_QA_MP_WEBHOOK_SECRET');
        return is_string($secret) && strlen($secret) >= 32 && strlen($secret) <= 4096
            ? $secret
            : '';
    }

    private static function singleHeader(\WP_REST_Request $request, string $name): ?string
    {
        $value = $request->get_header($name);
        return is_string($value) && $value !== '' ? $value : null;
    }

    private static function scheduleWorker(int $delaySeconds): bool
    {
        if (!function_exists('wp_next_scheduled') || !function_exists('wp_schedule_single_event')) {
            return false;
        }
        if (wp_next_scheduled(self::HOOK)) {
            return true;
        }
        return wp_schedule_single_event(time() + max(5, min(3600, $delaySeconds)), self::HOOK) === true;
    }

    private static function provider(): MercadoPagoCanonicalPaymentProvider
    {
        $mp = $GLOBALS['mercadopago'] ?? null;
        if (!is_object($mp)
            || !isset($mp->sellerConfig)
            || !method_exists($mp->sellerConfig, 'getCredentialsAccessToken')
            || !method_exists($mp->sellerConfig, 'isTestUser')
            || !$mp->sellerConfig->isTestUser()) {
            throw new MercadoPagoWebhookWorkFailure('sandbox-credentials-unavailable', false);
        }
        $token = (string) $mp->sellerConfig->getCredentialsAccessToken();
        if (self::applicationId($token) !== self::APPLICATION_ID) {
            throw new MercadoPagoWebhookWorkFailure('sandbox-application-mismatch', false);
        }
        return new WpMercadoPagoCanonicalPaymentProvider($token, self::APPLICATION_ID);
    }

    private static function applicationId(string $token): string
    {
        $parts = explode('-', $token);
        if (count($parts) < 5
            || !in_array($parts[0], ['APP_USR', 'TEST'], true)
            || !ctype_digit($parts[1])) {
            return '';
        }
        return $parts[1];
    }
}

/** Read-only, test-credential-only client for the canonical payment resource. */
final class WpMercadoPagoCanonicalPaymentProvider implements MercadoPagoCanonicalPaymentProvider
{
    private ?string $sellerId = null;

    public function __construct(
        private readonly string $token,
        private readonly string $applicationId,
    ) {}

    public function fetch(string $paymentId): MercadoPagoCanonicalPayment
    {
        if (!preg_match('/\A[1-9][0-9]{0,31}\z/D', $paymentId)) {
            throw new MercadoPagoWebhookWorkFailure('invalid-payment-id', false);
        }
        $sellerId = $this->sellerId();
        $payment = $this->get('/v1/payments/' . rawurlencode($paymentId));
        if ((string) ($payment['id'] ?? '') !== $paymentId
            || (string) ($payment['collector_id'] ?? '') !== $sellerId
            || (string) ($payment['application_id'] ?? '') !== $this->applicationId
            || ($payment['live_mode'] ?? null) !== false) {
            throw new MercadoPagoWebhookWorkFailure('canonical-payment-identity-mismatch', false);
        }
        return new MercadoPagoCanonicalPayment($payment, $sellerId);
    }

    private function sellerId(): string
    {
        if ($this->sellerId !== null) {
            return $this->sellerId;
        }
        if (MercadoPagoWebhookRuntime::enabled() !== true
            || !preg_match('/\A(?:APP_USR|TEST)-' . preg_quote($this->applicationId, '/') . '-[A-Za-z0-9_-]{16,512}\z/D', $this->token)) {
            throw new MercadoPagoWebhookWorkFailure('sandbox-credentials-invalid', false);
        }
        $user = $this->get('/users/me');
        $id = (string) ($user['id'] ?? '');
        if (!preg_match('/\A[1-9][0-9]{0,31}\z/D', $id)
            || !in_array('test_user', (array) ($user['tags'] ?? []), true)) {
            throw new MercadoPagoWebhookWorkFailure('sandbox-seller-identity-mismatch', false);
        }
        return $this->sellerId = $id;
    }

    private function get(string $path): array
    {
        if (!function_exists('wp_remote_get')
            || !preg_match('#\A/(?:users/me|v1/payments/[1-9][0-9]{0,31})\z#D', $path)) {
            throw new MercadoPagoWebhookWorkFailure('provider-request-not-allowed', false);
        }
        $response = wp_remote_get('https://api.mercadopago.com' . $path, [
            'timeout' => 8,
            'redirection' => 0,
            'sslverify' => true,
            'headers' => [
                'Authorization' => 'Bearer ' . $this->token,
                'Accept' => 'application/json',
            ],
        ]);
        if (is_wp_error($response)) {
            throw new MercadoPagoWebhookWorkFailure('provider-transport-error', true);
        }
        $status = (int) wp_remote_retrieve_response_code($response);
        if ($status === 429 || $status >= 500) {
            throw new MercadoPagoWebhookWorkFailure('provider-temporary-error', true);
        }
        if ($status !== 200) {
            throw new MercadoPagoWebhookWorkFailure('provider-resource-unavailable', false);
        }
        try {
            $data = json_decode((string) wp_remote_retrieve_body($response), true, 32, JSON_THROW_ON_ERROR);
        } catch (\JsonException) {
            throw new MercadoPagoWebhookWorkFailure('provider-response-invalid', true);
        }
        if (!is_array($data)) {
            throw new MercadoPagoWebhookWorkFailure('provider-response-invalid', true);
        }
        return $data;
    }
}

/** Validates every binding before delegating all order/stock/refund mutations to MP's Woo handler. */
final class WooCommerceMercadoPagoWebhookReconciler implements MercadoPagoPaymentOrderReconciler
{
    private const GATEWAY = 'woo-mercado-pago-basic';

    public function reconcile(string $paymentId, array $payment, string $sellerId): void
    {
        if (MercadoPagoWebhookRuntime::enabled() !== true) {
            throw new MercadoPagoWebhookWorkFailure('qa-approval-revoked', false);
        }
        $reference = (string) ($payment['external_reference'] ?? '');
        if (!preg_match('/\AWCQA-([1-9][0-9]{0,8})\z/D', $reference, $matches)) {
            throw new MercadoPagoWebhookWorkFailure('external-reference-invalid', false);
        }
        $orderId = (int) $matches[1];
        $order = function_exists('wc_get_order') ? wc_get_order($orderId) : null;
        if (!$order instanceof \WC_Order
            || (int) $order->get_id() !== $orderId
            || $order->get_payment_method() !== self::GATEWAY) {
            throw new MercadoPagoWebhookWorkFailure('woo-order-not-correlated', false);
        }
        $policy = function_exists('bqi_qa_mp_policy') ? bqi_qa_mp_policy() : null;
        if (!is_array($policy) || !self::isSyntheticOrder($order, $policy)) {
            throw new MercadoPagoWebhookWorkFailure('woo-order-not-synthetic', false);
        }
        $preferenceId = (string) ($payment['preference_id'] ?? '');
        if ($preferenceId === ''
            || !in_array($preferenceId, self::metaIdentifiers(
                $order->get_meta('_Mercado_Pago_Preference_IDs', false),
                '/\A[A-Za-z0-9_-]{1,128}\z/D',
            ), true)) {
            throw new MercadoPagoWebhookWorkFailure('preference-correlation-mismatch', false);
        }

        $existingPaymentIds = self::metaIdentifiers(
            $order->get_meta('_Mercado_Pago_Payment_IDs', false),
            '/\A[1-9][0-9]{0,31}\z/D',
        );
        if (!MercadoPagoWebhookPaymentValidator::paymentIdentityCompatible($paymentId, $existingPaymentIds)) {
            throw new MercadoPagoWebhookWorkFailure('payment-id-conflict', false);
        }
        $rejectionCode = MercadoPagoWebhookPaymentValidator::rejectionCode(
            $paymentId,
            $payment,
            $sellerId,
            MercadoPagoWebhookRuntime::APPLICATION_ID,
            'WCQA-' . $orderId,
            $preferenceId,
            $order->get_currency(),
            $order->get_total(),
        );
        if ($rejectionCode !== null) {
            throw new MercadoPagoWebhookWorkFailure($rejectionCode, false);
        }
        $status = (string) $payment['status'];
        $refundRejectionCode = MercadoPagoWebhookPaymentValidator::refundLedgerRejectionCode(
            $payment,
            $order->get_total_refunded(),
            $order->get_status(),
            $order->is_paid(),
        );
        if ($refundRejectionCode !== null) {
            // The inspected native notification handler expects additional
            // provider notification context to create Woo refund objects. This
            // adapter does not synthesize it or create a local refund; the item
            // is held for the already-authorized native Woo refund workflow.
            throw new MercadoPagoWebhookWorkFailure($refundRejectionCode, false);
        }

        global $mercadopago;
        if (!is_object($mercadopago)
            || !isset($mercadopago->logs, $mercadopago->orderStatus, $mercadopago->sellerConfig,
                $mercadopago->storeConfig, $mercadopago->helpers->requester)
            || !class_exists(\MercadoPago\Woocommerce\Notification\WebhookNotification::class)
            || !function_exists('WC')) {
            throw new MercadoPagoWebhookWorkFailure('native-gateway-unavailable', true);
        }
        $wc = WC();
        $gateways = is_object($wc) && method_exists($wc, 'payment_gateways')
            ? $wc->payment_gateways()->payment_gateways()
            : [];
        $gateway = is_array($gateways) ? ($gateways[self::GATEWAY] ?? null) : null;
        if (!$gateway instanceof \MercadoPago\Woocommerce\Interfaces\MercadoPagoGatewayInterface) {
            throw new MercadoPagoWebhookWorkFailure('native-gateway-unavailable', true);
        }

        // Reuse the official plugin's Checkout Pro status/refund/inventory
        // behavior, but bypass its unsigned public entry point and raw-payload
        // logging. This method receives only the canonical API response above.
        $handler = new class(
            $gateway,
            $mercadopago->logs,
            $mercadopago->orderStatus,
            $mercadopago->sellerConfig,
            $mercadopago->storeConfig,
            $mercadopago->helpers->requester,
        ) extends \MercadoPago\Woocommerce\Notification\WebhookNotification {
            public int $responseStatus = 0;

            public function setResponse(int $status, string $message): void
            {
                $this->responseStatus = $status;
            }
        };
        $handler->handleSuccessfulRequestInternal($payment, $order);
        $updated = wc_get_order($orderId);
        if ($handler->responseStatus !== 200 || !$updated instanceof \WC_Order) {
            throw new MercadoPagoWebhookWorkFailure('native-reconciliation-incomplete', true);
        }
        $expectedStatuses = MercadoPagoWebhookPaymentValidator::expectedWooStatuses($status);
        if (!in_array($updated->get_status(), $expectedStatuses, true)) {
            throw new MercadoPagoWebhookWorkFailure('native-status-transition-mismatch', false);
        }
        $updatedPaymentIds = self::metaIdentifiers(
            $updated->get_meta('_Mercado_Pago_Payment_IDs', false),
            '/\A[1-9][0-9]{0,31}\z/D',
        );
        if (!in_array($paymentId, $updatedPaymentIds, true)) {
            throw new MercadoPagoWebhookWorkFailure('native-payment-id-not-persisted', true);
        }
        if ($status === 'approved' && !$updated->is_paid()) {
            throw new MercadoPagoWebhookWorkFailure('native-approved-status-not-applied', true);
        }
        if (in_array($status, [
            'pending', 'in_process', 'rejected', 'cancelled', 'in_mediation',
        ], true) && $updated->is_paid()) {
            throw new MercadoPagoWebhookWorkFailure('non-approved-payment-marked-paid', false);
        }
        $providerRefunded = (float) ($payment['transaction_amount_refunded'] ?? 0);
        if ($providerRefunded > 0
            && !self::sameAmount($updated->get_total_refunded(), $providerRefunded)) {
            throw new MercadoPagoWebhookWorkFailure('native-refund-reconciliation-pending', true);
        }
    }

    private static function isSyntheticOrder(\WC_Order $order, array $policy): bool
    {
        $allowedSkus = $policy['allowed_skus'] ?? null;
        $maximumQuantity = filter_var($policy['max_item_quantity'] ?? null, FILTER_VALIDATE_INT);
        $maximumTotal = $policy['max_order_total'] ?? null;
        $total = $order->get_total();
        if (!is_array($allowedSkus)
            || $allowedSkus === []
            || !is_int($maximumQuantity)
            || $maximumQuantity < 1
            || !is_numeric($maximumTotal)
            || !is_finite((float) $maximumTotal)
            || !is_numeric($total)
            || !is_finite((float) $total)
            || (float) $total <= 0
            || (float) $total > (float) $maximumTotal
            || $order->get_items('line_item') === []) {
            return false;
        }
        foreach ($order->get_items('line_item') as $item) {
            $product = $item->get_product();
            $quantity = $item->get_quantity();
            if (!$product
                || !in_array((string) $product->get_sku(), $allowedSkus, true)
                || !is_numeric($quantity)
                || (float) $quantity < 1
                || (float) $quantity > $maximumQuantity
                || floor((float) $quantity) !== (float) $quantity) {
                return false;
            }
        }
        return true;
    }

    private static function metaIdentifiers($value, string $pattern): array
    {
        $found = [];
        $visit = static function ($item) use (&$visit, &$found, $pattern): void {
            if ($item instanceof \WC_Meta_Data) {
                $item = $item->get_data()['value'] ?? null;
            }
            if (is_array($item)) {
                foreach ($item as $child) {
                    $visit($child);
                }
                return;
            }
            if (!is_string($item)) {
                return;
            }
            foreach (explode(',', $item) as $candidate) {
                $candidate = trim($candidate);
                if (preg_match($pattern, $candidate) === 1) {
                    $found[$candidate] = $candidate;
                }
            }
        };
        $visit($value);
        return array_values($found);
    }

    private static function sameAmount($left, $right): bool
    {
        return is_numeric($left) && is_numeric($right)
            && is_finite((float) $left) && is_finite((float) $right)
            && abs((float) $left - (float) $right) < 0.00001;
    }

}
