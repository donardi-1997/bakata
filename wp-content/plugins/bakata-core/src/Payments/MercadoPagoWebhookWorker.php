<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use DateTimeImmutable;
use RuntimeException;
use Throwable;

interface MercadoPagoCanonicalPaymentProvider
{
    public function fetch(string $paymentId): MercadoPagoCanonicalPayment;
}

interface MercadoPagoPaymentOrderReconciler
{
    /** Must use WooCommerce CRUD and throw unless native reconciliation completed. */
    public function reconcile(string $paymentId, array $payment, string $sellerId): void;
}

final readonly class MercadoPagoCanonicalPayment
{
    /** @param array<string, mixed> $data */
    public function __construct(
        public array $data,
        public string $sellerId,
    ) {
        if (!preg_match('/\A[1-9][0-9]{0,31}\z/D', $sellerId)) {
            throw new \InvalidArgumentException('Invalid verified Mercado Pago seller ID.');
        }
    }
}

/** Pure binding of a canonical payment response to one expected QA order. */
final class MercadoPagoWebhookPaymentValidator
{
    private const STATUSES = [
        'approved', 'pending', 'in_process', 'rejected', 'cancelled',
        'refunded', 'charged_back', 'in_mediation',
    ];

    /** @return list<string> */
    public static function expectedWooStatuses(string $paymentStatus): array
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

    /** @param list<string> $existingPaymentIds */
    public static function paymentIdentityCompatible(string $paymentId, array $existingPaymentIds): bool
    {
        return $existingPaymentIds === [] || $existingPaymentIds === [$paymentId];
    }

    public static function rejectionCode(
        string $paymentId,
        array $payment,
        string $sellerId,
        string $applicationId,
        string $externalReference,
        string $preferenceId,
        string $currency,
        $orderTotal,
    ): ?string {
        if (!preg_match('/\A[1-9][0-9]{0,31}\z/D', $paymentId)
            || (string) ($payment['id'] ?? '') !== $paymentId) {
            return 'canonical-payment-id-mismatch';
        }
        if ($sellerId === ''
            || (string) ($payment['collector_id'] ?? '') !== $sellerId) {
            return 'canonical-seller-mismatch';
        }
        if ($applicationId === ''
            || (string) ($payment['application_id'] ?? '') !== $applicationId
            || ($payment['live_mode'] ?? null) !== false) {
            return 'canonical-application-or-environment-mismatch';
        }
        if ((string) ($payment['external_reference'] ?? '') !== $externalReference
            || !preg_match('/\AWCQA-[1-9][0-9]{0,8}\z/D', $externalReference)) {
            return 'external-reference-invalid';
        }
        if ($preferenceId === ''
            || (string) ($payment['preference_id'] ?? '') !== $preferenceId) {
            return 'preference-correlation-mismatch';
        }
        if ((string) ($payment['currency_id'] ?? '') !== $currency
            || $currency !== 'COP'
            || !self::sameAmount($payment['transaction_amount'] ?? null, $orderTotal)) {
            return 'payment-amount-or-currency-mismatch';
        }
        $refunded = $payment['transaction_amount_refunded'] ?? null;
        if (!is_numeric($refunded)
            || !is_finite((float) $refunded)
            || (float) $refunded < 0
            || !is_numeric($orderTotal)
            || !is_finite((float) $orderTotal)
            || (float) $refunded > (float) $orderTotal) {
            return 'payment-refund-total-invalid';
        }
        if (!in_array((string) ($payment['status'] ?? ''), self::STATUSES, true)) {
            return 'payment-status-unsupported';
        }
        $status = (string) $payment['status'];
        if ($status === 'refunded'
            && !self::sameAmount($refunded, $orderTotal)) {
            return 'full-refund-total-mismatch';
        }
        return null;
    }

    public static function refundLedgerRejectionCode(
        array $payment,
        $wooRefunded,
        string $wooStatus,
        bool $orderPaid,
    ): ?string {
        $providerRefunded = $payment['transaction_amount_refunded'] ?? null;
        if (!self::sameAmount($providerRefunded, $wooRefunded)) {
            return 'refund-ledger-mismatch';
        }
        $status = (string) ($payment['status'] ?? '');
        if ($status === 'refunded' && $wooStatus !== 'refunded') {
            return 'refund-status-not-reconciled';
        }
        if ($status === 'approved'
            && (float) $providerRefunded > 0
            && !$orderPaid) {
            return 'partial-refund-order-not-paid';
        }
        return null;
    }

    private static function sameAmount($left, $right): bool
    {
        return is_numeric($left) && is_numeric($right)
            && is_finite((float) $left) && is_finite((float) $right)
            && abs((float) $left - (float) $right) < 0.00001;
    }
}

final class MercadoPagoWebhookWorkFailure extends RuntimeException
{
    public function __construct(
        public readonly string $reasonCode,
        public readonly bool $retryable,
    ) {
        parent::__construct('Mercado Pago webhook work did not complete.');
    }
}

/** Bounded worker; external events never mutate an order on the REST request. */
final class MercadoPagoWebhookWorker
{
    public function __construct(
        private readonly MercadoPagoWebhookWorkQueue $queue,
        private readonly MercadoPagoCanonicalPaymentProvider $provider,
        private readonly MercadoPagoPaymentOrderReconciler $reconciler,
    ) {}

    /**
     * @return array{completed: int, retried: int, blocked: int, dead: int}
     */
    public function run(DateTimeImmutable $now, int $limit = 5): array
    {
        $result = ['completed' => 0, 'retried' => 0, 'blocked' => 0, 'dead' => 0];
        foreach ($this->queue->claimDue($now, $limit) as $item) {
            try {
                $snapshot = $this->provider->fetch($item->paymentId);
                $this->reconciler->reconcile(
                    $item->paymentId,
                    $snapshot->data,
                    $snapshot->sellerId,
                );
                if ($this->queue->complete($item, $now)) {
                    $result['completed']++;
                }
            } catch (MercadoPagoWebhookWorkFailure $failure) {
                $availableAt = $this->queue->defer(
                    $item,
                    $now,
                    $failure->reasonCode,
                    $failure->retryable,
                );
                if ($availableAt > 0) {
                    $result['retried']++;
                } elseif ($failure->retryable) {
                    $result['dead']++;
                } else {
                    $result['blocked']++;
                }
            } catch (Throwable) {
                $availableAt = $this->queue->defer(
                    $item,
                    $now,
                    'processing-error',
                    true,
                );
                if ($availableAt > 0) {
                    $result['retried']++;
                } else {
                    $result['dead']++;
                }
            }
        }
        return $result;
    }
}
