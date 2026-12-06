<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use DateTimeImmutable;
use DateTimeZone;
use RuntimeException;

/** HMAC-authenticated HTTP intake into a durable queue; does not call Woo or MP. */
final class MercadoPagoWebhookReceiver
{
    public function __construct(
        private readonly MercadoPagoWebhookReceipt $authenticator,
        private readonly MercadoPagoWebhookWorkQueue $queue,
        private readonly string $secret,
    ) {
        if (strlen($secret) < 32 || strlen($secret) > 4096) {
            throw new RuntimeException('Mercado Pago webhook delivery receipt rejected.');
        }
    }

    /** @return array{status: 'queued'|'duplicate', correlation_id: string} */
    public function receive(
        string $method,
        string $rawQuery,
        string $body,
        string $signatureHeader,
        ?string $requestId,
        int $nowMilliseconds,
    ): array {
        if (strlen($body) < 2 || strlen($body) > 16384) {
            self::reject();
        }
        $verified = $this->authenticator->verifyPaymentQuery(
            $method,
            $rawQuery,
            $signatureHeader,
            $requestId,
            $this->secret,
            $nowMilliseconds,
        );
        self::validateBody($body, $verified['payment_id']);

        $result = $this->queue->enqueue(
            $verified['payment_id'],
            $verified['request_id'],
            new DateTimeImmutable('@' . intdiv($nowMilliseconds, 1000), new DateTimeZone('UTC')),
        );
        return [
            'status' => $result === MercadoPagoWebhookEnqueueResult::Queued ? 'queued' : 'duplicate',
            'correlation_id' => $verified['correlation_id'],
        ];
    }

    private static function validateBody(string $body, string $paymentId): void
    {
        try {
            $payload = json_decode($body, true, 16, JSON_THROW_ON_ERROR);
        } catch (\JsonException) {
            self::reject();
        }
        if (!is_array($payload)
            || ($payload['type'] ?? null) !== 'payment'
            || !is_array($payload['data'] ?? null)) {
            self::reject();
        }
        $bodyId = $payload['data']['id'] ?? null;
        if ((!is_string($bodyId) && !is_int($bodyId))
            || (string) $bodyId !== $paymentId) {
            self::reject();
        }
    }

    private static function reject(): never
    {
        throw new RuntimeException('Mercado Pago webhook delivery receipt rejected.');
    }
}
