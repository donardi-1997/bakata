<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

defined('ABSPATH') || exit;

/**
 * QA-only recovery for Checkout Pro orders whose browser return omitted a payment ID.
 *
 * It discovers an approved payment by the persisted preference, validates the
 * seller/reference/amount/currency, then delegates status and stock changes to
 * the official Mercado Pago WooCommerce reconciliation path.
 */
final class PreferenceRecovery
{
    private const HOOK = 'bakata_mp_preference_recovery';
    private const SCHEDULE = 'bakata_mp_every_five_minutes';
    private const GATEWAY = 'woo-mercado-pago-basic';
    private const PREFERENCE_META = '_Mercado_Pago_Preference_IDs';
    private const PAYMENT_META = '_Mercado_Pago_Payment_IDs';
    private const ATTEMPTS_META = '_bakata_mp_preference_recovery_attempts';
    private const EXPECTED_APP_ID = '6096362535288103';
    private const MAX_ATTEMPTS = 12;
    private const MAX_ORDERS_PER_RUN = 3;
    private const API_TIMEOUT = 10;

    public static function register(): void
    {
        add_filter('cron_schedules', [self::class, 'cronSchedules']);
        add_action('init', [self::class, 'schedule'], 40);
        add_action(self::HOOK, [self::class, 'run']);
    }

    public static function cronSchedules(array $schedules): array
    {
        $schedules[self::SCHEDULE] = [
            'interval' => 300,
            'display' => 'Bakatá Mercado Pago QA recovery every five minutes',
        ];

        return $schedules;
    }

    public static function schedule(): void
    {
        if (!self::isQaSite() || wp_next_scheduled(self::HOOK)) {
            return;
        }

        // Let the existing five-minute systemd runner execute it on its next
        // pass; never require an opportunistic public request to start recovery.
        wp_schedule_event(time() - 1, self::SCHEDULE, self::HOOK);
    }

    public static function run(): void
    {
        if (!self::isQaSite() || !function_exists('wc_get_orders')) {
            return;
        }

        $mercadopago = $GLOBALS['mercadopago'] ?? null;
        if (
            !is_object($mercadopago)
            || !isset($mercadopago->sellerConfig, $mercadopago->hooks->order)
            || !method_exists($mercadopago->sellerConfig, 'getCredentialsAccessToken')
            || !method_exists($mercadopago->sellerConfig, 'isTestUser')
            || !method_exists($mercadopago->hooks->order, 'syncOrderStatus')
            || !$mercadopago->sellerConfig->isTestUser()
        ) {
            return;
        }

        $token = (string) $mercadopago->sellerConfig->getCredentialsAccessToken();
        if (self::applicationId($token) !== self::EXPECTED_APP_ID) {
            return;
        }

        $seller = self::apiGet('/users/me', $token);
        $sellerId = (string) ($seller['id'] ?? '');
        if (
            $sellerId === ''
            || !in_array('test_user', (array) ($seller['tags'] ?? []), true)
        ) {
            return;
        }

        $orders = wc_get_orders([
            'status' => ['pending'],
            'payment_method' => self::GATEWAY,
            'limit' => 20,
            'orderby' => 'date',
            'order' => 'ASC',
            'return' => 'objects',
            'meta_query' => [[
                'key' => self::PREFERENCE_META,
                'compare' => 'EXISTS',
            ]],
        ]);

        $processed = 0;
        foreach ((array) $orders as $order) {
            if ($processed >= self::MAX_ORDERS_PER_RUN || !$order instanceof \WC_Order) {
                break;
            }
            if (
                $order->get_payment_method() !== self::GATEWAY
                || $order->is_paid()
                || !self::isSyntheticOrder($order)
                || self::hasPaymentIds($order)
            ) {
                continue;
            }

            $preferenceIds = self::preferenceIds($order);
            if (count($preferenceIds) < 1 || count($preferenceIds) > 2) {
                continue;
            }

            $processed++;
            self::recoverOrder($order, $preferenceIds, $sellerId, $token, $mercadopago->hooks->order);
        }
    }

    /**
     * Pure, strict correlation check shared by the runtime worker and its tests.
     */
    public static function isValidApprovedPayment(
        array $wooOrder,
        array $merchantOrder,
        array $payment,
        string $preferenceId,
        string $sellerId,
        string $externalReference,
        string $applicationId
    ): bool {
        $merchantPayments = (array) ($merchantOrder['payments'] ?? []);
        $approvedPayments = array_values(array_filter(
            $merchantPayments,
            static fn ($row): bool => (string) (((array) $row)['status'] ?? '') === 'approved'
        ));

        $merchantOrderId = (string) ($merchantOrder['id'] ?? '');
        $paymentOrderId = (string) (($payment['order']['id'] ?? '') ?: '');
        $merchantCurrency = (string) ($merchantOrder['currency_id'] ?? '');
        $paymentApplicationId = (string) ($payment['application_id'] ?? '');
        $paymentPreferenceId = (string) ($payment['preference_id'] ?? '');
        $refunded = $payment['transaction_amount_refunded'] ?? null;

        return count($approvedPayments) === 1
            && (string) (((array) $approvedPayments[0])['id'] ?? '') === (string) ($payment['id'] ?? '')
            && ctype_digit((string) ($payment['id'] ?? ''))
            && $merchantOrderId !== ''
            && $paymentOrderId === $merchantOrderId
            && (string) ($merchantOrder['preference_id'] ?? '') === $preferenceId
            && (string) ($merchantOrder['external_reference'] ?? '') === $externalReference
            && (string) (($merchantOrder['collector']['id'] ?? '') ?: '') === $sellerId
            && in_array((string) ($merchantOrder['status'] ?? ''), ['closed'], true)
            && in_array((string) ($merchantOrder['order_status'] ?? ''), ['paid'], true)
            && self::sameAmount($merchantOrder['total_amount'] ?? null, $wooOrder['total'] ?? null)
            && ($merchantCurrency === '' || $merchantCurrency === (string) ($wooOrder['currency'] ?? ''))
            && (string) ($payment['collector_id'] ?? '') === $sellerId
            && (string) ($payment['external_reference'] ?? '') === $externalReference
            && (string) ($payment['status'] ?? '') === 'approved'
            && self::sameAmount($payment['transaction_amount'] ?? null, $wooOrder['total'] ?? null)
            && (string) ($payment['currency_id'] ?? '') === (string) ($wooOrder['currency'] ?? '')
            && is_numeric($refunded)
            && (float) $refunded === 0.0
            && ($paymentApplicationId === '' || $paymentApplicationId === $applicationId)
            && ($paymentPreferenceId === '' || $paymentPreferenceId === $preferenceId);
    }

    private static function recoverOrder(
        \WC_Order $order,
        array $preferenceIds,
        string $sellerId,
        string $token,
        object $nativeOrderHook
    ): void {
        $lockKey = 'bakata_mp_pref_recovery_' . $order->get_id();
        $lockValue = wp_generate_uuid4() . ':' . (time() + 120);
        if (!self::acquireLock($lockKey, $lockValue)) {
            return;
        }

        try {
            $attempts = (int) $order->get_meta(self::ATTEMPTS_META, true);
            if ($attempts >= self::MAX_ATTEMPTS) {
                return;
            }
            $order->update_meta_data(self::ATTEMPTS_META, $attempts + 1);
            $order->save();

            $expectedReference = 'WCQA-' . $order->get_id();
            $wooData = [
                'total' => (string) $order->get_total(),
                'currency' => (string) $order->get_currency(),
            ];
            $validated = [];

            foreach ($preferenceIds as $preferenceId) {
                $result = self::apiGet(
                    '/merchant_orders/search?preference_id=' . rawurlencode($preferenceId),
                    $token
                );
                if (!is_array($result) || !isset($result['elements'], $result['total']) || !is_array($result['elements'])) {
                    return;
                }
                $total = filter_var($result['total'], FILTER_VALIDATE_INT);
                if ($total === false || $total !== count($result['elements'])) {
                    return;
                }
                if ($total === 0) {
                    continue;
                }
                if ($total !== 1) {
                    return;
                }

                $merchantOrder = (array) $result['elements'][0];
                if (
                    (string) ($merchantOrder['preference_id'] ?? '') !== $preferenceId
                    || (string) ($merchantOrder['external_reference'] ?? '') !== $expectedReference
                    || (string) (($merchantOrder['collector']['id'] ?? '') ?: '') !== $sellerId
                    || !self::sameAmount($merchantOrder['total_amount'] ?? null, $wooData['total'])
                    || count((array) ($merchantOrder['payments'] ?? [])) !== 1
                ) {
                    return;
                }

                $merchantPayment = (array) $merchantOrder['payments'][0];
                if ((string) ($merchantPayment['status'] ?? '') !== 'approved') {
                    continue;
                }
                $paymentId = (string) ($merchantPayment['id'] ?? '');
                if (!ctype_digit($paymentId)) {
                    return;
                }
                $payment = self::apiGet('/v1/payments/' . rawurlencode($paymentId), $token);
                if (!is_array($payment)) {
                    return;
                }
                if (!self::isValidApprovedPayment(
                    $wooData,
                    $merchantOrder,
                    $payment,
                    $preferenceId,
                    $sellerId,
                    $expectedReference,
                    self::EXPECTED_APP_ID
                )) {
                    return;
                }
                $validated[] = $paymentId;
            }

            if (count($validated) !== 1) {
                return;
            }

            $freshOrder = wc_get_order($order->get_id());
            if (
                !$freshOrder instanceof \WC_Order
                || $freshOrder->get_status() !== 'pending'
                || $freshOrder->is_paid()
                || self::hasPaymentIds($freshOrder)
            ) {
                return;
            }

            // Persist only the discovered provider ID via WooCommerce CRUD.
            // The official plugin remains responsible for payment/status/stock reconciliation.
            $freshOrder->update_meta_data(self::PAYMENT_META, $validated[0]);
            $freshOrder->save();
            $nativeOrderHook->syncOrderStatus($freshOrder);

            $reconciled = wc_get_order($order->get_id());
            if ($reconciled instanceof \WC_Order && $reconciled->is_paid()) {
                wc_get_logger()->info(
                    'Approved sandbox payment recovered by preference correlation.',
                    ['source' => 'bakata-mp-preference-recovery', 'order_id' => (int) $order->get_id()]
                );
            }
        } catch (\Throwable $exception) {
            wc_get_logger()->warning(
                'Sandbox preference recovery deferred; no order state was changed directly.',
                ['source' => 'bakata-mp-preference-recovery', 'order_id' => (int) $order->get_id()]
            );
        } finally {
            if ((string) get_option($lockKey, '') === $lockValue) {
                delete_option($lockKey);
            }
        }
    }

    private static function apiGet(string $path, string $token): ?array
    {
        if (!str_starts_with($path, '/') || str_starts_with($path, '//')) {
            return null;
        }
        $response = wp_remote_get('https://api.mercadopago.com' . $path, [
            'timeout' => self::API_TIMEOUT,
            'redirection' => 0,
            'sslverify' => true,
            'headers' => [
                'Authorization' => 'Bearer ' . $token,
                'Accept' => 'application/json',
            ],
        ]);
        if (is_wp_error($response) || wp_remote_retrieve_response_code($response) !== 200) {
            return null;
        }
        $data = json_decode(wp_remote_retrieve_body($response), true);

        return is_array($data) ? $data : null;
    }

    private static function applicationId(string $token): string
    {
        $parts = explode('-', $token);
        if (count($parts) < 5 || !in_array($parts[0], ['APP_USR', 'TEST'], true) || !ctype_digit($parts[1])) {
            return '';
        }

        return $parts[1];
    }

    private static function isQaSite(): bool
    {
        return function_exists('wp_get_environment_type')
            && wp_get_environment_type() === 'staging'
            && get_option('siteurl') === 'https://qa.bakata.store'
            && function_exists('bqi_qa_mp_sandbox_enabled')
            && bqi_qa_mp_sandbox_enabled() === true;
    }

    private static function isSyntheticOrder(\WC_Order $order): bool
    {
        $items = $order->get_items('line_item');
        if (!is_array($items) || $items === []) {
            return false;
        }
        foreach ($items as $item) {
            $product = $item->get_product();
            if (!$product || !preg_match('/\AQA-SYN-[A-Z0-9_-]{1,48}\z/', (string) $product->get_sku())) {
                return false;
            }
        }

        return true;
    }

    private static function hasPaymentIds(\WC_Order $order): bool
    {
        $ids = $order->get_meta(self::PAYMENT_META, false);
        if (!is_array($ids)) {
            $ids = [$ids];
        }
        foreach ($ids as $id) {
            if ($id instanceof \WC_Meta_Data) {
                $id = $id->get_data()['value'] ?? '';
            }
            if (is_array($id)) {
                foreach ($id as $nested) {
                    if (trim((string) $nested) !== '') {
                        return true;
                    }
                }
            } elseif (trim((string) $id) !== '') {
                return true;
            }
        }

        return false;
    }

    private static function preferenceIds(\WC_Order $order): array
    {
        $ids = [];
        self::collectPreferenceIds($order->get_meta(self::PREFERENCE_META, false), $ids);

        return array_values(array_unique($ids));
    }

    private static function collectPreferenceIds($value, array &$ids): void
    {
        if ($value instanceof \WC_Meta_Data) {
            $value = $value->get_data()['value'] ?? null;
        }
        if (is_array($value)) {
            foreach ($value as $nested) {
                self::collectPreferenceIds($nested, $ids);
            }
            return;
        }
        if (!is_string($value)) {
            return;
        }
        foreach (explode(',', $value) as $candidate) {
            $candidate = trim($candidate);
            if (preg_match('/\A[A-Za-z0-9_-]{1,128}\z/', $candidate)) {
                $ids[$candidate] = $candidate;
            }
        }
    }

    private static function sameAmount($left, $right): bool
    {
        return is_numeric($left)
            && is_numeric($right)
            && abs((float) $left - (float) $right) < 0.00001;
    }

    private static function acquireLock(string $key, string $value): bool
    {
        if (add_option($key, $value, '', false)) {
            return true;
        }
        $existing = (string) get_option($key, '');
        $parts = explode(':', $existing);
        $expires = isset($parts[1]) ? (int) $parts[1] : PHP_INT_MAX;
        if ($expires > time()) {
            return false;
        }
        delete_option($key);

        return add_option($key, $value, '', false);
    }
}
