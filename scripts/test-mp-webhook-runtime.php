<?php
declare(strict_types=1);

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookSignature.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceipt.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookWorkQueue.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookWorker.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceiver.php';

use Bakata\Core\Payments\MercadoPagoCanonicalPaymentProvider;
use Bakata\Core\Payments\MercadoPagoCanonicalPayment;
use Bakata\Core\Payments\MercadoPagoPaymentOrderReconciler;
use Bakata\Core\Payments\MercadoPagoWebhookEnqueueResult as Enqueue;
use Bakata\Core\Payments\MercadoPagoWebhookPaymentValidator;
use Bakata\Core\Payments\MercadoPagoWebhookReceipt;
use Bakata\Core\Payments\MercadoPagoWebhookReceiver;
use Bakata\Core\Payments\MercadoPagoWebhookWorkFailure;
use Bakata\Core\Payments\MercadoPagoWebhookWorkItem;
use Bakata\Core\Payments\MercadoPagoWebhookWorkQueue;
use Bakata\Core\Payments\MercadoPagoWebhookWorker;

function webhookCheck(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException('Failed: ' . $message);
    }
}

function webhookRejects(callable $call, string $message): void
{
    try {
        $call();
    } catch (RuntimeException) {
        return;
    }
    throw new RuntimeException('Expected webhook rejection: ' . $message);
}

function webhookSignedHeader(string $secret, int $timestamp, string $paymentId, string $requestId): string
{
    $manifest = 'id:' . strtolower($paymentId) . ';request-id:' . $requestId . ';ts:' . $timestamp . ';';
    return 'ts=' . $timestamp . ',v1=' . hash_hmac('sha256', $manifest, $secret);
}

final class WebhookMemoryQueue implements MercadoPagoWebhookWorkQueue
{
    public array $rows = [];

    public function enqueue(
        string $paymentId,
        string $requestId,
        DateTimeImmutable $now,
    ): Enqueue {
        $key = hash('sha256', 'scope|' . $requestId);
        $fingerprint = hash('sha256', 'scope|' . $paymentId . '|' . $requestId);
        if (isset($this->rows[$key])) {
            if (!hash_equals($this->rows[$key]['fingerprint'], $fingerprint)) {
                throw new RuntimeException('Mercado Pago webhook delivery identity conflict.');
            }
            return Enqueue::Duplicate;
        }
        $this->rows[$key] = [
            'fingerprint' => $fingerprint,
            'payment_id' => $paymentId,
            'state' => 'queued',
            'attempts' => 0,
            'available_at' => $now->getTimestamp(),
            'lease_token' => '',
            'lease_until' => 0,
            'reason' => null,
        ];
        return Enqueue::Queued;
    }

    public function claimDue(DateTimeImmutable $now, int $limit): array
    {
        $claimed = [];
        foreach ($this->rows as $key => &$row) {
            if (count($claimed) >= $limit) {
                break;
            }
            if (!in_array($row['state'], ['queued', 'retry', 'processing'], true)
                || $row['available_at'] > $now->getTimestamp()
                || $row['lease_until'] > $now->getTimestamp()
                || $row['attempts'] >= 5) {
                continue;
            }
            $row['state'] = 'processing';
            $row['attempts']++;
            $row['lease_token'] = bin2hex(random_bytes(16));
            $row['lease_until'] = $now->getTimestamp() + 120;
            $claimed[] = new MercadoPagoWebhookWorkItem(
                $key,
                $row['payment_id'],
                $row['attempts'],
                $row['lease_token'],
            );
        }
        unset($row);
        return $claimed;
    }

    public function complete(MercadoPagoWebhookWorkItem $item, DateTimeImmutable $now): bool
    {
        if (!$this->owns($item)) {
            return false;
        }
        $this->rows[$item->deliveryKey]['state'] = 'completed';
        $this->rows[$item->deliveryKey]['lease_token'] = '';
        $this->rows[$item->deliveryKey]['lease_until'] = 0;
        return true;
    }

    public function defer(
        MercadoPagoWebhookWorkItem $item,
        DateTimeImmutable $now,
        string $reasonCode,
        bool $retryable,
    ): int {
        if (!$this->owns($item)) {
            return 0;
        }
        $row = &$this->rows[$item->deliveryKey];
        $row['reason'] = $reasonCode;
        $row['lease_token'] = '';
        $row['lease_until'] = 0;
        if ($retryable && $item->attempt < 5) {
            $delay = [30, 120, 600, 1800][$item->attempt - 1];
            $row['state'] = 'retry';
            $row['available_at'] = $now->getTimestamp() + $delay;
            return $row['available_at'];
        }
        $row['state'] = $retryable ? 'dead' : 'blocked';
        return 0;
    }

    private function owns(MercadoPagoWebhookWorkItem $item): bool
    {
        return isset($this->rows[$item->deliveryKey])
            && $this->rows[$item->deliveryKey]['state'] === 'processing'
            && hash_equals($this->rows[$item->deliveryKey]['lease_token'], $item->leaseToken);
    }
}

final class FixtureWebhookProvider implements MercadoPagoCanonicalPaymentProvider
{
    public array $payments = [];
    public array $failuresRemaining = [];
    public array $fetches = [];

    public function fetch(string $paymentId): MercadoPagoCanonicalPayment
    {
        $this->fetches[] = $paymentId;
        if (($this->failuresRemaining[$paymentId] ?? 0) > 0) {
            $this->failuresRemaining[$paymentId]--;
            throw new MercadoPagoWebhookWorkFailure('provider-temporary-error', true);
        }
        if (!isset($this->payments[$paymentId])) {
            throw new MercadoPagoWebhookWorkFailure('provider-resource-unavailable', false);
        }
        return new MercadoPagoCanonicalPayment($this->payments[$paymentId], '123456789999');
    }
}

final class FixtureWebhookReconciler implements MercadoPagoPaymentOrderReconciler
{
    public array $applied = [];
    public array $history = [];

    public function reconcile(string $paymentId, array $payment, string $sellerId): void
    {
        webhookCheck($sellerId === '123456789999', 'provider passes the verified seller identity to correlation');
        $status = $payment['status'] ?? '';
        if (!in_array($status, [
            'approved', 'pending', 'in_process', 'rejected', 'cancelled',
            'refunded', 'charged_back', 'in_mediation',
        ], true)) {
            throw new MercadoPagoWebhookWorkFailure('payment-status-unsupported', false);
        }
        $this->history[] = ['payment_id' => $paymentId, 'status' => $status];
        $this->applied[$paymentId] = [
            'status' => $status,
            'refunded' => $payment['transaction_amount_refunded'] ?? 0,
        ];
    }
}

$nowMilliseconds = 1_796_470_800_000;
$now = new DateTimeImmutable('@' . intdiv($nowMilliseconds, 1000));
$secret = 'synthetic-checkout-pro-webhook-secret-0123456789';
$queue = new WebhookMemoryQueue();
$receiver = new MercadoPagoWebhookReceiver(
    new MercadoPagoWebhookReceipt(null, 'qa.fixture.checkout-pro'),
    $queue,
    $secret,
);

$paymentId = '123456789001';
$requestId = 'fixture-mp-request-1';
$body = json_encode([
    'action' => 'payment.updated',
    'type' => 'payment',
    'data' => ['id' => $paymentId],
], JSON_THROW_ON_ERROR);
$signature = webhookSignedHeader($secret, $nowMilliseconds, $paymentId, $requestId);
$accepted = $receiver->receive(
    'POST',
    'data.id=' . $paymentId . '&type=payment&source_news=webhooks',
    $body,
    $signature,
    $requestId,
    $nowMilliseconds,
);
webhookCheck($accepted['status'] === 'queued', 'valid official Webhook enqueued durably');
webhookCheck(preg_match('/\A[a-f0-9]{64}\z/D', $accepted['correlation_id']) === 1, 'response exposes only hashed correlation');
$duplicate = $receiver->receive(
    'POST',
    'source_news=webhooks&type=payment&data.id=' . $paymentId,
    $body,
    $signature,
    $requestId,
    $nowMilliseconds,
);
webhookCheck($duplicate['status'] === 'duplicate', 'same request ID does not create another work item');
webhookRejects(
    static fn() => $receiver->receive(
        'POST', 'data.id=' . $paymentId . '&type=payment', $body,
        webhookSignedHeader('wrong-secret', $nowMilliseconds, $paymentId, 'bad-signature'),
        'bad-signature', $nowMilliseconds,
    ),
    'invalid HMAC rejected before enqueue',
);
webhookRejects(
    static fn() => $receiver->receive(
        'POST', 'data.id=' . $paymentId . '&type=payment&source_news=ipn', $body,
        $signature, $requestId, $nowMilliseconds,
    ),
    'IPN selector rejected',
);
webhookRejects(
    static fn() => $receiver->receive(
        'POST', 'data.id=' . $paymentId . '&type=payment',
        '{"type":"payment","data":{"id":"123456789009"}}',
        $signature, $requestId, $nowMilliseconds,
    ),
    'body/query resource mismatch rejected',
);
webhookCheck(count($queue->rows) === 1, 'invalid deliveries never enter durable work queue');

$statuses = [
    'pending' => ['status' => 'pending', 'transaction_amount_refunded' => 0],
    'in_process' => ['status' => 'in_process', 'transaction_amount_refunded' => 0],
    'approved' => ['status' => 'approved', 'transaction_amount_refunded' => 0],
    'rejected' => ['status' => 'rejected', 'transaction_amount_refunded' => 0],
    'cancelled' => ['status' => 'cancelled', 'transaction_amount_refunded' => 0],
    'partial-refund' => ['status' => 'approved', 'transaction_amount_refunded' => 1000],
    'full-refund' => ['status' => 'refunded', 'transaction_amount_refunded' => 10000],
    'charged-back' => ['status' => 'charged_back', 'transaction_amount_refunded' => 10000],
];
$statusQueue = new WebhookMemoryQueue();
$provider = new FixtureWebhookProvider();
$reconciler = new FixtureWebhookReconciler();
foreach ($statuses as $name => $payment) {
    $id = (string) (123456789100 + count($provider->payments));
    $canonical = $payment + [
        'id' => $id,
        'collector_id' => '123456789999',
        'application_id' => '6096362535288103',
        'live_mode' => false,
        'external_reference' => 'WCQA-7',
        'preference_id' => 'fixture-preference',
        'currency_id' => 'COP',
        'transaction_amount' => 10000,
    ];
    webhookCheck(
        MercadoPagoWebhookPaymentValidator::rejectionCode(
            $id,
            $canonical,
            '123456789999',
            '6096362535288103',
            'WCQA-7',
            'fixture-preference',
            'COP',
            10000,
        ) === null,
        'canonical seller/app/order/preference/amount binding accepts ' . $name,
    );
    $expectedWooStatuses = MercadoPagoWebhookPaymentValidator::expectedWooStatuses($payment['status']);
    $expectedStatusMap = [
        'pending' => ['pending'],
        'in_process' => ['on-hold'],
        'approved' => ['processing', 'completed'],
        'rejected' => ['failed'],
        'cancelled' => ['cancelled'],
        'refunded' => ['refunded'],
        'charged_back' => ['refunded'],
    ];
    webhookCheck(
        $expectedWooStatuses === ($expectedStatusMap[$payment['status']] ?? []),
        'payment status maps to the pinned native Woo transition for ' . $name,
    );
    $provider->payments[$id] = $payment;
    $statusQueue->enqueue($id, 'status-' . $name, $now);
}
$validCanonical = [
    'id' => '123456789199',
    'collector_id' => '123456789999',
    'application_id' => '6096362535288103',
    'live_mode' => false,
    'external_reference' => 'WCQA-7',
    'preference_id' => 'fixture-preference',
    'currency_id' => 'COP',
    'transaction_amount' => 10000,
    'transaction_amount_refunded' => 0,
    'status' => 'approved',
];
$expectedBindingFailures = [
    ['collector_id', '123456789998', 'canonical-seller-mismatch'],
    ['application_id', 'other-app', 'canonical-application-or-environment-mismatch'],
    ['live_mode', true, 'canonical-application-or-environment-mismatch'],
    ['external_reference', 'WCQA-8', 'external-reference-invalid'],
    ['preference_id', 'other-preference', 'preference-correlation-mismatch'],
    ['currency_id', 'USD', 'payment-amount-or-currency-mismatch'],
    ['transaction_amount', 9999, 'payment-amount-or-currency-mismatch'],
    ['transaction_amount_refunded', 10001, 'payment-refund-total-invalid'],
    ['status', 'unknown', 'payment-status-unsupported'],
    ['id', '123456789198', 'canonical-payment-id-mismatch'],
    ['status', 'refunded', 'full-refund-total-mismatch'],
];
foreach ($expectedBindingFailures as [$field, $value, $expectedCode]) {
    $mutated = $validCanonical;
    $mutated[$field] = $value;
    webhookCheck(
        MercadoPagoWebhookPaymentValidator::rejectionCode(
            '123456789199',
            $mutated,
            '123456789999',
            '6096362535288103',
            'WCQA-7',
            'fixture-preference',
            'COP',
            10000,
        ) === $expectedCode,
        'canonical payment rejects mutation of ' . $field,
    );
}
webhookCheck(
    MercadoPagoWebhookPaymentValidator::paymentIdentityCompatible('123456789199', []),
    'first canonical payment can bind to an order with no payment ID',
);
webhookCheck(
    MercadoPagoWebhookPaymentValidator::paymentIdentityCompatible(
        '123456789199',
        ['123456789199'],
    ),
    'redelivery keeps an already-bound single payment ID',
);
webhookCheck(
    !MercadoPagoWebhookPaymentValidator::paymentIdentityCompatible(
        '123456789199',
        ['123456789198', '123456789199'],
    ),
    'reconciliation refuses to overwrite a multi-payment order ledger',
);
$partialRefundSnapshot = $validCanonical + ['status_detail' => 'partially_refunded'];
$partialRefundSnapshot['transaction_amount_refunded'] = 1000;
webhookCheck(
    MercadoPagoWebhookPaymentValidator::refundLedgerRejectionCode(
        $partialRefundSnapshot,
        1000,
        'processing',
        true,
    ) === null,
    'already reconciled partial refund is idempotently accepted',
);
webhookCheck(
    MercadoPagoWebhookPaymentValidator::refundLedgerRejectionCode(
        $partialRefundSnapshot,
        0,
        'processing',
        true,
    ) === 'refund-ledger-mismatch',
    'new partial refund awaits native Woo refund context instead of inventing one',
);
$fullRefundSnapshot = $validCanonical;
$fullRefundSnapshot['status'] = 'refunded';
$fullRefundSnapshot['transaction_amount_refunded'] = 10000;
webhookCheck(
    MercadoPagoWebhookPaymentValidator::refundLedgerRejectionCode(
        $fullRefundSnapshot,
        10000,
        'refunded',
        false,
    ) === null,
    'already reconciled full refund remains idempotent',
);
webhookCheck(
    MercadoPagoWebhookPaymentValidator::refundLedgerRejectionCode(
        $fullRefundSnapshot,
        10000,
        'processing',
        true,
    ) === 'refund-status-not-reconciled',
    'full refund without native Woo transition is blocked',
);
$worker = new MercadoPagoWebhookWorker($statusQueue, $provider, $reconciler);
$summary = $worker->run($now, 25);
webhookCheck($summary['completed'] === count($statuses), 'all payment/refund states completed via worker');
webhookCheck(count($reconciler->applied) === count($statuses), 'native adapter seam received every canonical state');
webhookCheck($reconciler->applied['123456789105']['refunded'] === 1000, 'partial refund amount retained');
webhookCheck($reconciler->applied['123456789106']['status'] === 'refunded', 'full refund state retained');
webhookCheck($reconciler->applied['123456789107']['status'] === 'charged_back', 'chargeback state retained');

// Out-of-order deliveries: the work item intentionally carries no event
// status, so every delivery re-reads the current canonical payment. An old
// notification arriving after a newer one can never roll the order back.
$itemProperties = array_map(
    static fn(ReflectionProperty $property): string => $property->getName(),
    (new ReflectionClass(MercadoPagoWebhookWorkItem::class))->getProperties(),
);
webhookCheck(
    $itemProperties === ['deliveryKey', 'paymentId', 'attempt', 'leaseToken'],
    'queue item carries no event status or payload that could be replayed out of order',
);
$outOfOrderQueue = new WebhookMemoryQueue();
$outOfOrderProvider = new FixtureWebhookProvider();
$outOfOrderReconciler = new FixtureWebhookReconciler();
$outOfOrderProvider->payments['123456789204'] = ['status' => 'approved', 'transaction_amount_refunded' => 0];
$outOfOrderQueue->enqueue('123456789204', 'newer-approved-event', $now);
$outOfOrderQueue->enqueue('123456789204', 'older-pending-event', $now);
$outOfOrderSummary = (new MercadoPagoWebhookWorker(
    $outOfOrderQueue,
    $outOfOrderProvider,
    $outOfOrderReconciler,
))->run($now, 5);
webhookCheck($outOfOrderSummary['completed'] === 2, 'both out-of-order deliveries reconcile from canonical state');
webhookCheck(
    $outOfOrderProvider->fetches === ['123456789204', '123456789204'],
    'each delivery refetches the canonical payment instead of trusting event order',
);
$outOfOrderStatuses = array_column(
    array_values(array_filter(
        $outOfOrderReconciler->history,
        static fn(array $row): bool => $row['payment_id'] === '123456789204',
    )),
    'status',
);
webhookCheck(
    $outOfOrderStatuses === ['approved', 'approved'],
    'a stale pending notification never regresses an approved payment',
);

$retryQueue = new WebhookMemoryQueue();
$retryProvider = new FixtureWebhookProvider();
$retryReconciler = new FixtureWebhookReconciler();
$retryQueue->enqueue('123456789201', 'retry-once', $now);
$retryProvider->payments['123456789201'] = ['status' => 'approved', 'transaction_amount_refunded' => 0];
$retryProvider->failuresRemaining['123456789201'] = 1;
$retryWorker = new MercadoPagoWebhookWorker($retryQueue, $retryProvider, $retryReconciler);
webhookCheck($retryWorker->run($now, 5)['retried'] === 1, 'transient provider error receives bounded retry');
webhookCheck($retryWorker->run($now->modify('+29 seconds'), 5)['completed'] === 0, 'retry backoff is honored');
webhookCheck($retryWorker->run($now->modify('+30 seconds'), 5)['completed'] === 1, 'retry completes after backoff');
webhookCheck($retryQueue->rows[array_key_first($retryQueue->rows)]['attempts'] === 2, 'attempt counter persisted across retries');

$deadQueue = new WebhookMemoryQueue();
$deadProvider = new FixtureWebhookProvider();
$deadReconciler = new FixtureWebhookReconciler();
$deadQueue->enqueue('123456789202', 'retry-exhaustion', $now);
$deadProvider->failuresRemaining['123456789202'] = 10;
$deadWorker = new MercadoPagoWebhookWorker($deadQueue, $deadProvider, $deadReconciler);
$runAt = $now;
for ($attempt = 1; $attempt <= 5; $attempt++) {
    $pass = $deadWorker->run($runAt, 1);
    if ($attempt < 5) {
        webhookCheck($pass['retried'] === 1, 'retry remains available before maximum attempts');
        $runAt = $runAt->modify('+' . [30, 120, 600, 1800][$attempt - 1] . ' seconds');
    } else {
        webhookCheck($pass['dead'] === 1, 'retry queue becomes terminal after maximum attempts');
    }
}
webhookCheck(
    $deadQueue->rows[array_key_first($deadQueue->rows)]['state'] === 'dead',
    'exhausted delivery remains durably visible for manual review',
);

$blockedQueue = new WebhookMemoryQueue();
$blockedQueue->enqueue('123456789203', 'identity-block', $now);
$blockedWorker = new MercadoPagoWebhookWorker(
    $blockedQueue,
    new FixtureWebhookProvider(),
    new FixtureWebhookReconciler(),
);
webhookCheck($blockedWorker->run($now, 1)['blocked'] === 1, 'canonical payment absence becomes blocked without retrying forever');
webhookCheck(
    $blockedQueue->rows[array_key_first($blockedQueue->rows)]['state'] === 'blocked',
    'correlation failure remains durable for review',
);

$rawOutput = json_encode($accepted, JSON_THROW_ON_ERROR);
foreach ([$secret, $requestId, $paymentId] as $privateValue) {
    webhookCheck(!str_contains($rawOutput, $privateValue), 'intake response excludes secrets and raw identifiers');
}
echo "Mercado Pago signed inbox/worker: authenticated intake, duplicate identity, eight payment/refund states and bounded retry contracts passed offline.\n";
