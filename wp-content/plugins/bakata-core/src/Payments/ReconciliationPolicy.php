<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use InvalidArgumentException;

/**
 * Pure fail-closed policy for environment-aware payment reconciliation.
 *
 * It does not call a provider or mutate a WooCommerce order. A provider adapter
 * must authenticate/fetch the canonical payment and an HPOS-compatible adapter
 * must supply durable lease/receipt state before acting on an approved result.
 */
final readonly class ReconciliationPolicy
{
    private const ENVIRONMENTS = ['development', 'qa', 'staging', 'production'];
    private const MAX_MINOR = 1_000_000_000_000;
    private const ALLOWED_TRANSPORT = [
        'ok', 'timeout', 'throttled', 'server-error', 'client-error', 'ambiguous',
    ];

    private function __construct(
        private string $environment,
        private string $mode,
        private string $sellerId,
        private bool $sellerIsTest,
        private string $referencePrefix,
        private int $maxAttempts,
    ) {}

    public static function fromConfig(array $config): self
    {
        $required = [
            'environment', 'mode', 'seller_id', 'seller_is_test',
            'reference_prefix', 'max_attempts',
        ];
        $keys = array_keys($config);
        sort($keys);
        $expected = $required;
        sort($expected);
        if ($keys !== $expected) {
            throw new InvalidArgumentException('Invalid reconciliation policy configuration.');
        }

        $environment = $config['environment'];
        $mode = $config['mode'];
        $sellerId = $config['seller_id'];
        $sellerIsTest = $config['seller_is_test'];
        $prefix = $config['reference_prefix'];
        $attempts = $config['max_attempts'];

        if (!is_string($environment) || !in_array($environment, self::ENVIRONMENTS, true)
            || !is_string($mode) || !in_array($mode, ['sandbox', 'live'], true)
            || !is_string($sellerId) || !preg_match('/\A[A-Za-z0-9_-]{1,64}\z/D', $sellerId)
            || !is_bool($sellerIsTest)
            || !is_string($prefix) || !preg_match('/\A[A-Z][A-Z0-9-]{0,15}\z/D', $prefix)
            || !is_int($attempts) || $attempts < 1 || $attempts > 5) {
            throw new InvalidArgumentException('Invalid reconciliation policy configuration.');
        }

        $expectedMode = $environment === 'production' ? 'live' : 'sandbox';
        if ($mode !== $expectedMode || $sellerIsTest !== ($expectedMode === 'sandbox')) {
            throw new InvalidArgumentException('Payment mode does not match the environment.');
        }
        if ($environment === 'production' && preg_match('/\A(?:QA|TEST|SBX)/', $prefix)) {
            throw new InvalidArgumentException('Production reference namespace is not allowed.');
        }

        return new self($environment, $mode, $sellerId, $sellerIsTest, $prefix, $attempts);
    }

    /**
     * Evaluate a provider-authenticated snapshot against a Woo CRUD snapshot.
     *
     * `controls` is supplied by adapters backed by durable, atomic coordination;
     * it must never be copied directly from an HTTP request.
     */
    public function evaluate(array $order, array $payment, array $controls): array
    {
        $reason = 'invalid-input';
        $retryable = false;
        $alert = null;
        $status = 'blocked';
        $sideEffect = false;

        if (!$this->validOrder($order) || !$this->validPayment($payment) || !$this->validControls($controls)) {
            return $this->result($status, $reason, false, 'reconciliation-input-invalid', false, $order, $payment);
        }

        $attempt = $controls['attempt'];
        $transport = $controls['transport'];
        if ($transport !== 'ok') {
            $transient = in_array($transport, ['timeout', 'throttled', 'server-error'], true);
            $retryable = $transient && $attempt < $this->maxAttempts;
            $reason = $transport === 'ambiguous' ? 'provider-result-ambiguous' : 'provider-read-failed';
            $status = $retryable ? 'retry' : 'blocked';
            $alert = $retryable ? null : ($transport === 'ambiguous'
                ? 'payment-reconciliation-uncertain' : 'payment-provider-unavailable');
            return $this->result($status, $reason, $retryable, $alert, false, $order, $payment);
        }

        if (!$controls['signature_verified']) {
            return $this->result('blocked', 'provider-authentication-failed', false,
                'payment-authentication-failed', false, $order, $payment);
        }
        if ($payment['seller_id'] !== $this->sellerId
            || $payment['seller_is_test'] !== $this->sellerIsTest) {
            return $this->result('blocked', 'seller-identity-mismatch', false,
                'payment-seller-mismatch', false, $order, $payment);
        }
        if ($order['currency'] !== 'COP' || $payment['currency'] !== $order['currency']) {
            return $this->result('blocked', 'currency-mismatch', false,
                'payment-currency-mismatch', false, $order, $payment);
        }
        $expectedReference = $this->reference($order['id']);
        if ($order['reference'] !== $expectedReference || $payment['reference'] !== $expectedReference) {
            return $this->result('blocked', 'reference-mismatch', false,
                'payment-reference-mismatch', false, $order, $payment);
        }
        if ($order['amount_minor'] !== $payment['amount_minor']) {
            return $this->result('blocked', 'amount-mismatch', false,
                'payment-amount-mismatch', false, $order, $payment);
        }
        if ($order['paid'] || !in_array($order['status'], ['pending', 'on-hold'], true)) {
            return $this->result('noop', 'order-not-reconcilable', false, null,
                false, $order, $payment);
        }
        if ($controls['receipt_state'] === 'conflict') {
            return $this->result('blocked', 'receipt-identity-conflict', false,
                'payment-receipt-conflict', false, $order, $payment);
        }
        if ($controls['receipt_state'] === 'matching') {
            return $this->result('duplicate', 'matching-receipt-already-claimed', false,
                null, false, $order, $payment);
        }
        if (!$controls['lease_acquired']) {
            $retryable = $attempt < $this->maxAttempts;
            return $this->result($retryable ? 'retry' : 'blocked', 'reconciliation-lease-busy',
                $retryable, $retryable ? null : 'payment-reconciliation-contention',
                false, $order, $payment);
        }
        if ($payment['status'] !== 'approved') {
            return $this->result('defer', 'payment-not-approved', false, null,
                false, $order, $payment);
        }

        $reason = 'validated-approved-payment';
        $status = 'eligible-for-native-woocommerce-reconciliation';
        $sideEffect = true;
        return $this->result($status, $reason, false, null, $sideEffect, $order, $payment);
    }

    private function reference(int $orderId): string
    {
        return $this->referencePrefix . '-' . $orderId;
    }

    private function validOrder(array $order): bool
    {
        return $this->hasExactKeys($order, [
            'id', 'reference', 'amount_minor', 'currency', 'status', 'paid',
        ]) && is_int($order['id']) && $order['id'] > 0
            && is_string($order['reference'])
            && is_int($order['amount_minor']) && $order['amount_minor'] > 0
            && $order['amount_minor'] <= self::MAX_MINOR
            && is_string($order['currency'])
            && is_string($order['status'])
            && is_bool($order['paid']);
    }

    private function validPayment(array $payment): bool
    {
        return $this->hasExactKeys($payment, [
            'event_id', 'seller_id', 'seller_is_test', 'reference',
            'amount_minor', 'currency', 'status',
        ]) && is_string($payment['event_id'])
            && preg_match('/\A[0-9]{1,32}\z/D', $payment['event_id'])
            && is_string($payment['seller_id'])
            && is_bool($payment['seller_is_test'])
            && is_string($payment['reference'])
            && is_int($payment['amount_minor']) && $payment['amount_minor'] > 0
            && $payment['amount_minor'] <= self::MAX_MINOR
            && is_string($payment['currency'])
            && in_array($payment['status'], ['approved', 'pending', 'in_process', 'rejected', 'cancelled'], true);
    }

    private function validControls(array $controls): bool
    {
        return $this->hasExactKeys($controls, [
            'signature_verified', 'lease_acquired', 'receipt_state', 'attempt', 'transport',
        ]) && is_bool($controls['signature_verified'])
            && is_bool($controls['lease_acquired'])
            && in_array($controls['receipt_state'], ['absent', 'matching', 'conflict'], true)
            && is_int($controls['attempt']) && $controls['attempt'] >= 1
            && $controls['attempt'] <= $this->maxAttempts
            && in_array($controls['transport'], self::ALLOWED_TRANSPORT, true);
    }

    private function result(
        string $status,
        string $reason,
        bool $retryable,
        ?string $alert,
        bool $sideEffect,
        array $order,
        array $payment,
    ): array {
        $eventId = is_string($payment['event_id'] ?? null)
            && preg_match('/\A[0-9]{1,32}\z/D', $payment['event_id'])
            ? $payment['event_id']
            : null;
        $correlationId = $eventId === null
            ? null
            : hash('sha256', implode("\n", [
                'bakata-payment-reconciliation-v1',
                $this->environment,
                $this->mode,
                $this->sellerId,
                $eventId,
            ]));
        return [
            'status' => $status,
            'reason_code' => $reason,
            'retryable' => $retryable,
            'alert_code' => $alert,
            'native_reconciliation_eligible' => $sideEffect,
            'log' => [
                'environment' => $this->environment,
                'mode' => $this->mode,
                'reason_code' => $reason,
                'order_ref_sha256' => hash('sha256', is_string($order['reference'] ?? null) ? $order['reference'] : ''),
                'event_id_sha256' => hash('sha256', is_string($payment['event_id'] ?? null) ? $payment['event_id'] : ''),
                'correlation_id' => $correlationId,
            ],
        ];
    }

    private function hasExactKeys(array $value, array $expected): bool
    {
        $keys = array_keys($value);
        sort($keys);
        sort($expected);
        return $keys === $expected;
    }
}
