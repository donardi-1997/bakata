<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use Bakata\Core\Webhooks\ReceiptLedger;
use DateTimeImmutable;
use InvalidArgumentException;
use RuntimeException;

/**
 * Authenticated delivery-receipt gate only.
 *
 * It requires trusted adapter configuration for scope, secret and clock, and
 * query/header values from the same request. It does not fetch a canonical
 * payment, enqueue reconciliation, or mutate WooCommerce. A duplicate receipt
 * means only that this delivery identifier was claimed, not that business work
 * completed.
 */
final class MercadoPagoWebhookReceipt
{
    public function __construct(
        private readonly ReceiptLedger $ledger,
        private readonly string $scope,
    ) {
        if (!preg_match('/\A[a-zA-Z0-9._:-]{1,128}\z/D', $scope)) {
            throw new InvalidArgumentException('Invalid Mercado Pago receipt scope.');
        }
    }

    /**
     * @return array{status: 'recorded'|'duplicate', correlation_id: string}
     */
    public function receive(
        string $signatureHeader,
        ?string $requestId,
        ?string $dataId,
        #[\SensitiveParameter] string $secret,
        int $nowMilliseconds,
        int $toleranceMilliseconds = 300_000,
    ): array {
        if ($requestId === null || $requestId === '' || $dataId === null || $dataId === '') {
            self::reject();
        }

        MercadoPagoWebhookSignature::verify(
            $signatureHeader,
            $requestId,
            $dataId,
            $secret,
            $nowMilliseconds,
            $toleranceMilliseconds,
        );

        $normalizedId = strtolower($dataId);
        $key = $this->digest(['bakata-mp-delivery-key-v1', $this->scope, $requestId]);
        $fingerprint = $this->digest([
            'bakata-mp-delivery-v1', $this->scope, $normalizedId, $requestId,
        ]);
        $receivedAt = new DateTimeImmutable('@' . intdiv($nowMilliseconds, 1000));
        $result = $this->ledger->claim($key, $fingerprint, $receivedAt);

        return [
            'status' => $result->value,
            'correlation_id' => $this->digest([
                'bakata-mp-correlation-v1', $this->scope, $normalizedId, $requestId,
            ]),
        ];
    }

    private function digest(array $values): string
    {
        return hash('sha256', json_encode($values, JSON_THROW_ON_ERROR));
    }

    private static function reject(): never
    {
        throw new RuntimeException('Mercado Pago webhook delivery receipt rejected.');
    }
}
