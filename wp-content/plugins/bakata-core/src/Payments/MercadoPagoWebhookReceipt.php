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
        private readonly ?ReceiptLedger $ledger,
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
        if ($this->ledger === null) {
            self::reject();
        }
        $result = $this->ledger->claim($key, $fingerprint, $receivedAt);

        return [
            'status' => $result->value,
            'correlation_id' => $this->digest([
                'bakata-mp-correlation-v1', $this->scope, $normalizedId, $requestId,
            ]),
        ];
    }

    /**
     * Strict, offline-tested input boundary for a dedicated payment Webhook.
     * Do not use PHP's normalized $_GET (data.id becomes data_id), a request
     * body ID, or IPN topic/id as a substitute for the signed query ID.
     * Only the caller's trusted, fixed payment endpoint may use this method.
     * The type field is not signed; it never selects the canonical API route.
     * Receipt only, not an HTTP acknowledgement or evidence of reconciliation.
     */
    public function receivePaymentQuery(
        string $method,
        string $rawQuery,
        string $signatureHeader,
        ?string $requestId,
        #[\SensitiveParameter] string $secret,
        int $nowMilliseconds,
    ): array {
        $verified = $this->verifyPaymentQuery(
            $method,
            $rawQuery,
            $signatureHeader,
            $requestId,
            $secret,
            $nowMilliseconds,
        );
        return $this->receive(
            $signatureHeader,
            $verified['request_id'],
            $verified['payment_id'],
            $secret,
            $nowMilliseconds,
        );
    }

    /**
     * Authenticated, side-effect-free parse for a durable asynchronous inbox.
     *
     * @return array{payment_id: string, request_id: string, correlation_id: string}
     */
    public function verifyPaymentQuery(
        string $method,
        string $rawQuery,
        string $signatureHeader,
        ?string $requestId,
        #[\SensitiveParameter] string $secret,
        int $nowMilliseconds,
    ): array {
        if ($method !== 'POST' || strlen($rawQuery) > 512) {
            self::reject();
        }
        $fields = [];
        foreach (explode('&', $rawQuery) as $part) {
            $pair = explode('=', $part, 2);
            if (count($pair) !== 2
                || !in_array($pair[0], ['data.id', 'type', 'source_news'], true)
                || array_key_exists($pair[0], $fields)) {
                self::reject();
            }
            $fields[$pair[0]] = $pair[1];
        }
        // `source_news=webhooks` is the official WooCommerce selector. It is
        // unsigned metadata, so the endpoint still pins `type=payment`, verifies
        // the signed data.id and fetches the canonical payment before any write.
        // IPN and all other aliases/resource selectors are rejected.
        if (!in_array(count($fields), [2, 3], true)) {
            self::reject();
        }
        if (count($fields) === 3 && ($fields['source_news'] ?? '') !== 'webhooks') {
            self::reject();
        }
        if (($fields['type'] ?? '') !== 'payment'
            || !preg_match('/\A[1-9][0-9]{0,31}\z/D', $fields['data.id'] ?? '')) {
            self::reject();
        }
        if ($requestId === null || $requestId === '') {
            self::reject();
        }

        MercadoPagoWebhookSignature::verify(
            $signatureHeader,
            $requestId,
            $fields['data.id'],
            $secret,
            $nowMilliseconds,
        );
        $normalizedId = strtolower($fields['data.id']);
        return [
            'payment_id' => $normalizedId,
            'request_id' => $requestId,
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
