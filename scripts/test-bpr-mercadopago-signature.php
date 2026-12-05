<?php
declare(strict_types=1);

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookSignature.php';

use Bakata\Core\Payments\MercadoPagoWebhookSignature;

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

echo "BPR Mercado Pago webhook signature tests passed: HMAC manifest, canonical IDs, freshness, tamper rejection and sanitized failures.\n";
