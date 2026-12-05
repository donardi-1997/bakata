<?php
declare(strict_types=1);

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookSignature.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Webhooks/ReceiptLedger.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceipt.php';

use Bakata\Core\Payments\MercadoPagoWebhookReceipt;
use Bakata\Core\Payments\MercadoPagoWebhookSignature;
use Bakata\Core\Webhooks\ReceiptLedger;
use Bakata\Core\Webhooks\ReceiptResult;

function mpCheck(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

function signedHeader(
    string $secret,
    int $timestamp,
    ?string $dataId,
    ?string $requestId,
    bool $reverse = false,
): string {
    $parts = [];
    if ($dataId !== null && $dataId !== '') {
        $parts[] = 'id:' . strtolower($dataId);
    }
    if ($requestId !== null && $requestId !== '') {
        $parts[] = 'request-id:' . $requestId;
    }
    $parts[] = 'ts:' . $timestamp;
    $signature = hash_hmac('sha256', implode(';', $parts) . ';', $secret);
    return $reverse
        ? 'v1=' . $signature . ', ts=' . $timestamp
        : 'ts=' . $timestamp . ',v1=' . $signature;
}

function rejects(callable $call, string $message): void
{
    try {
        $call();
    } catch (RuntimeException $error) {
        mpCheck(
            $error->getMessage() === 'Mercado Pago webhook signature rejected.',
            'Signature failures must use one sanitized error.',
        );
        return;
    }
    throw new RuntimeException($message);
}

final class MpMemoryReceiptLedger implements ReceiptLedger
{
    /** @var array<string, string> */
    public array $rows = [];

    public function claim(string $key, string $fingerprint, DateTimeImmutable $now): ReceiptResult
    {
        if (isset($this->rows[$key])) {
            if (!hash_equals($this->rows[$key], $fingerprint)) {
                throw new RuntimeException('Receipt identity conflict.');
            }
            return ReceiptResult::Duplicate;
        }
        $this->rows[$key] = $fingerprint;
        return ReceiptResult::Recorded;
    }

    public function matches(string $key, string $fingerprint): bool
    {
        return isset($this->rows[$key]) && hash_equals($this->rows[$key], $fingerprint);
    }
}

function receiptRejects(callable $call, string $expected, string $message): void
{
    try {
        $call();
    } catch (RuntimeException $error) {
        mpCheck($error->getMessage() === $expected, $message);
        return;
    }
    throw new RuntimeException($message);
}

$secret = 'synthetic-webhook-secret-for-bpr-fixtures';
$nowMilliseconds = 1_796_470_800_000;
$dataId = 'ORD01ABCDEF123';
$requestId = 'fixture-request-001';
$valid = 'ts=1796470800000,v1=d353b9115418f9e9ec9311bd8353aa1e9b96b9880b3ca895d11fe934a3f004a3';
mpCheck(
    signedHeader($secret, $nowMilliseconds, $dataId, $requestId) === $valid,
    'The independent HMAC-SHA256 fixture must match the canonical manifest.',
);

mpCheck(
    MercadoPagoWebhookSignature::verify(
        ' extra=ignored, ' . str_replace(',', ', ', $valid),
        $requestId,
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'A valid provider signature with optional unknown header metadata should pass.',
);
mpCheck(
    MercadoPagoWebhookSignature::verify(
        signedHeader($secret, $nowMilliseconds, $dataId, $requestId, true),
        $requestId,
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'Signature field order and whitespace must not change the canonical manifest.',
);
mpCheck(
    MercadoPagoWebhookSignature::verify(
        signedHeader($secret, $nowMilliseconds, null, null),
        null,
        null,
        $secret,
        $nowMilliseconds,
    ),
    'Optional manifest fields must be omitted when the provider does not send them.',
);

rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        $valid, $requestId, $dataId, 'different-synthetic-secret', $nowMilliseconds,
    ),
    'Wrong secret must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        $valid, $requestId, 'ORD01CHANGED', $secret, $nowMilliseconds,
    ),
    'A changed query data.id must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        $valid, 'different-request-id', $dataId, $secret, $nowMilliseconds,
    ),
    'A changed request ID must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        signedHeader($secret, $nowMilliseconds - 300_001, $dataId, $requestId),
        $requestId,
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'A stale signed event must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        signedHeader($secret, $nowMilliseconds + 300_001, $dataId, $requestId),
        $requestId,
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'A future signed event outside the tolerance must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        'ts=' . $nowMilliseconds . ',ts=' . $nowMilliseconds . ',v1=' . str_repeat('a', 64),
        $requestId,
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'Duplicate signature fields must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        'ts=' . $nowMilliseconds . ',v1=' . strtoupper(str_repeat('a', 64)),
        $requestId,
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'Malformed signatures must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        $valid,
        "request-id\ninjected",
        $dataId,
        $secret,
        $nowMilliseconds,
    ),
    'Header injection must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        $valid, $requestId, $dataId, '', $nowMilliseconds,
    ),
    'An absent secret must be rejected.',
);
rejects(
    static fn() => MercadoPagoWebhookSignature::verify(
        $valid, $requestId, $dataId, $secret, $nowMilliseconds, 600_001,
    ),
    'An unbounded replay tolerance must be rejected.',
);

// Official provider examples use ten-digit Unix seconds; preserve the
// exact signed timestamp text while normalizing only the replay comparison.
$seconds = intdiv($nowMilliseconds, 1000);
$secondsSignature = signedHeader($secret, $seconds, $dataId, $requestId);
mpCheck(MercadoPagoWebhookSignature::verify(
    $secondsSignature, $requestId, $dataId, $secret, $nowMilliseconds + 999
), 'Ten-digit Unix seconds must pass with a valid signature.');
mpCheck(MercadoPagoWebhookSignature::verify(
    signedHeader($secret, $seconds - 300, $dataId, $requestId),
    $requestId, $dataId, $secret, $nowMilliseconds
), 'Exact inclusive replay boundary must remain valid for seconds.');
rejects(static fn() => MercadoPagoWebhookSignature::verify(
    $secondsSignature, $requestId, $dataId, $secret, $nowMilliseconds + 300001
), 'Expired seconds timestamp accepted.');
rejects(static fn() => MercadoPagoWebhookSignature::verify(
    signedHeader($secret, $seconds + 301, $dataId, $requestId),
    $requestId, $dataId, $secret, $nowMilliseconds
), 'Future seconds timestamp accepted.');
rejects(static fn() => MercadoPagoWebhookSignature::verify(
    str_replace('ts=' . $seconds, 'ts=' . $nowMilliseconds, $secondsSignature),
    $requestId, $dataId, $secret, $nowMilliseconds
), 'Changing timestamp units without resigning must fail.');
foreach (['0179647080', '17964708000', '179647080000', '17964708000000'] as $invalidTs) {
    rejects(static fn() => MercadoPagoWebhookSignature::verify(
        'ts=' . $invalidTs . ',v1=' . str_repeat('a', 64),
        $requestId, $dataId, $secret, $nowMilliseconds
    ), 'Ambiguous timestamp width or leading zero accepted.');
}
$secondsLedger = new MpMemoryReceiptLedger();
$secondsReceipt = new MercadoPagoWebhookReceipt($secondsLedger, 'qa.seconds.fixture');
$numericPayment = '123456789012';
mpCheck($secondsReceipt->receivePaymentQuery(
    'POST', 'data.id=' . $numericPayment . '&type=payment',
    signedHeader($secret, $seconds, $numericPayment, $requestId),
    $requestId, $secret, $nowMilliseconds
)['status'] === 'recorded', 'Seconds signature must pass the strict payment boundary.');
mpCheck($secondsReceipt->receivePaymentQuery(
    'POST', 'data.id=' . $numericPayment . '&type=payment',
    signedHeader($secret, $nowMilliseconds, $numericPayment, $requestId),
    $requestId, $secret, $nowMilliseconds
)['status'] === 'duplicate', 'Timestamp units must not change delivery identity.');

$mpLedger = new MpMemoryReceiptLedger();
$mpScope = 'qa.store-fixture.seller-fixture';
$mpReceipt = new MercadoPagoWebhookReceipt($mpLedger, $mpScope);
$deliveryId = 'fixture-payment-2401';
$deliveryRequestId = 'fixture-delivery-2401';
$deliverySignature = signedHeader($secret, $nowMilliseconds, $deliveryId, $deliveryRequestId);
$recordedReceipt = $mpReceipt->receive(
    $deliverySignature,
    $deliveryRequestId,
    $deliveryId,
    $secret,
    $nowMilliseconds,
);
mpCheck($recordedReceipt['status'] === 'recorded', 'A verified first delivery should claim one receipt.');
mpCheck(
    preg_match('/\A[a-f0-9]{64}\z/D', $recordedReceipt['correlation_id']) === 1,
    'Delivery traceability must be a bounded one-way correlation hash.',
);
$replayedReceipt = $mpReceipt->receive(
    $deliverySignature,
    $deliveryRequestId,
    $deliveryId,
    $secret,
    $nowMilliseconds,
);
mpCheck($replayedReceipt['status'] === 'duplicate', 'An identical signed delivery must be idempotent.');
$laterSignatureForSameRequest = signedHeader(
    $secret,
    $nowMilliseconds - 1000,
    $deliveryId,
    $deliveryRequestId,
);
mpCheck(
    $mpReceipt->receive(
        $laterSignatureForSameRequest,
        $deliveryRequestId,
        $deliveryId,
        $secret,
        $nowMilliseconds,
    )['status'] === 'duplicate',
    'A second valid envelope with the same request ID must retain its receipt identity.',
);
receiptRejects(
    static fn() => $mpReceipt->receive(
        signedHeader($secret, $nowMilliseconds, 'fixture-payment-changed', $deliveryRequestId),
        $deliveryRequestId,
        'fixture-payment-changed',
        $secret,
        $nowMilliseconds,
    ),
    'Receipt identity conflict.',
    'One delivery request ID cannot be rebound to a different payment ID.',
);
receiptRejects(
    static fn() => $mpReceipt->receive(
        signedHeader($secret, $nowMilliseconds - 300_001, $deliveryId, 'fixture-stale-delivery'),
        'fixture-stale-delivery',
        $deliveryId,
        $secret,
        $nowMilliseconds,
    ),
    'Mercado Pago webhook signature rejected.',
    'An expired signed delivery must fail before claiming a receipt.',
);
receiptRejects(
    static fn() => $mpReceipt->receive(
        $deliverySignature,
        null,
        $deliveryId,
        $secret,
        $nowMilliseconds,
    ),
    'Mercado Pago webhook delivery receipt rejected.',
    'A delivery without a signed request ID must fail closed.',
);
$otherScopeReceipt = (new MercadoPagoWebhookReceipt(
    $mpLedger,
    'qa.other-store-fixture.seller-fixture',
))->receive($deliverySignature, $deliveryRequestId, $deliveryId, $secret, $nowMilliseconds);
mpCheck($otherScopeReceipt['status'] === 'recorded', 'Delivery receipt keys must be isolated by trusted scope.');
mpCheck(
    $otherScopeReceipt['correlation_id'] !== $recordedReceipt['correlation_id'],
    'Trace identifiers must not collide across trusted scopes.',
);
mpCheck(count($mpLedger->rows) === 2, 'Replays, expired events and identity conflicts must not add receipts.');
$newRequestId = 'fixture-delivery-2402';
$newRequestSignature = signedHeader($secret, $nowMilliseconds, $deliveryId, $newRequestId);
mpCheck(
    $mpReceipt->receive($newRequestSignature, $newRequestId, $deliveryId, $secret, $nowMilliseconds)['status'] === 'recorded',
    'A different signed request ID remains a distinct receipt; provider retry semantics are not inferred.',
);
$rowKeys = array_keys($mpLedger->rows);
foreach ($rowKeys as $rowKey) {
    mpCheck(preg_match('/\A[a-f0-9]{64}\z/D', $rowKey) === 1, 'Receipt keys must be irreversible hashes.');
}
foreach ($mpLedger->rows as $fingerprint) {
    mpCheck(preg_match('/\A[a-f0-9]{64}\z/D', $fingerprint) === 1, 'Receipt fingerprints must be irreversible hashes.');
}
$receiptOutput = json_encode($recordedReceipt, JSON_THROW_ON_ERROR);
foreach ([$deliveryId, $deliveryRequestId, $secret, $mpScope] as $privateValue) {
    mpCheck(!str_contains($receiptOutput, $privateValue), 'Receipt output must omit raw identifiers, scope and secret.');
}

$paymentLedger = new MpMemoryReceiptLedger();
$paymentReceipt = new MercadoPagoWebhookReceipt($paymentLedger, 'qa.fixture.payment');
$numericId = '123456789012';
$numericRequest = 'fixture-payment-request';
$numericSignature = signedHeader($secret, $nowMilliseconds, $numericId, $numericRequest);
$paymentQuery = 'data.id=' . $numericId . '&type=payment';
$first = $paymentReceipt->receivePaymentQuery('POST', $paymentQuery, $numericSignature, $numericRequest, $secret, $nowMilliseconds);
mpCheck($first['status'] === 'recorded', 'Exact payment query should claim a receipt.');
$again = $paymentReceipt->receivePaymentQuery('POST', 'type=payment&data.id=' . $numericId, $numericSignature, $numericRequest, $secret, $nowMilliseconds);
mpCheck($again['status'] === 'duplicate', 'Field order must not change receipt identity.');
foreach ([
    ['GET', $paymentQuery],
    ['POST', 'data_id=' . $numericId . '&type=payment'],
    ['POST', 'data%2Eid=' . $numericId . '&type=payment'],
    ['POST', $paymentQuery . '&data.id=' . $numericId],
    ['POST', $paymentQuery . '&type=payment'],
    ['POST', $paymentQuery . '&id=' . $numericId],
    ['POST', 'data.id[]=' . $numericId . '&type=payment'],
    ['POST', 'data.id=0&type=payment'],
    ['POST', 'data.id=01&type=payment'],
    ['POST', 'data.id=12%33&type=payment'],
    ['POST', 'id=' . $numericId . '&topic=merchant_order&source_news=ipn'],
    ['POST', 'data.id=' . $numericId . '&type=merchant_order'],
    ['POST', 'data.id=' . $numericId],
    ['POST', $paymentQuery . '&'],
    ['POST', str_repeat('a', 513)],
] as [$method, $query]) {
    receiptRejects(
        static fn() => $paymentReceipt->receivePaymentQuery($method, $query, $numericSignature, $numericRequest, $secret, $nowMilliseconds),
        'Mercado Pago webhook delivery receipt rejected.',
        'Invalid payment query accepted.',
    );
}
receiptRejects(
    static fn() => $paymentReceipt->receivePaymentQuery('POST', 'data.id=987654321&type=payment', $numericSignature, $numericRequest, $secret, $nowMilliseconds),
    'Mercado Pago webhook signature rejected.',
    'Modified signed resource must be rejected.',
);
mpCheck(count($paymentLedger->rows) === 1, 'Invalid queries must not claim additional receipts.');

echo "BPR Mercado Pago callback gate tests passed: HMAC, expiry, replay receipt, scope isolation, idempotency and sanitized traceability (no provider or WooCommerce writes).\n";
