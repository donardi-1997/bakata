<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use RuntimeException;

/**
 * Verify Mercado Pago's documented x-signature envelope only.
 *
 * This class does not register a callback, fetch a payment, trust the request
 * body, claim a receipt, or mutate WooCommerce. A callback adapter must pass
 * the query data.id and headers from the same request, load the secret from
 * trusted configuration, enforce event/environment policy, and query the
 * canonical payment before reconciliation.
 */
final class MercadoPagoWebhookSignature
{
    private const MAX_HEADER_BYTES = 2048;
    private const MAX_IDENTIFIER_BYTES = 128;
    private const MAX_TOLERANCE_MILLISECONDS = 600_000;

    /**
     * @throws RuntimeException A single sanitized exception for every invalid
     *                           signature, replay, malformed field, or secret.
     */
    public static function verify(
        string $signatureHeader,
        ?string $requestId,
        ?string $dataId,
        #[\SensitiveParameter] string $secret,
        int $nowMilliseconds,
        int $toleranceMilliseconds = 300_000,
    ): bool {
        if (strlen($signatureHeader) < 1
            || strlen($signatureHeader) > self::MAX_HEADER_BYTES
            || strlen($secret) < 1
            || strlen($secret) > 4096
            || $nowMilliseconds < 1
            || $toleranceMilliseconds < 1
            || $toleranceMilliseconds > self::MAX_TOLERANCE_MILLISECONDS) {
            self::reject();
        }

        $normalizedId = self::optionalIdentifier($dataId, true);
        $normalizedRequestId = self::optionalIdentifier($requestId, false);
        [$timestamp, $providedSignature] = self::parseHeader($signatureHeader);

        // Provider documentation describes milliseconds, but its official
        // x-signature example uses a ten-digit Unix-seconds timestamp.
        // Interpret exactly 10 or 13 digits for the replay window only;
        // the original timestamp string remains unchanged in the HMAC.
        $signedAt = filter_var($timestamp, FILTER_VALIDATE_INT);
        if (!is_int($signedAt) || PHP_INT_SIZE < 8) {
            self::reject();
        }
        $signedMilliseconds = strlen($timestamp) === 10 ? $signedAt * 1000 : $signedAt;
        if (abs($nowMilliseconds - $signedMilliseconds) > $toleranceMilliseconds) {
            self::reject();
        }

        $parts = [];
        if ($normalizedId !== null) {
            $parts[] = 'id:' . $normalizedId;
        }
        if ($normalizedRequestId !== null) {
            $parts[] = 'request-id:' . $normalizedRequestId;
        }
        $parts[] = 'ts:' . $timestamp;
        $manifest = implode(';', $parts) . ';';
        $expected = hash_hmac('sha256', $manifest, $secret);

        if (!hash_equals($expected, $providedSignature)) {
            self::reject();
        }
        return true;
    }

    private static function optionalIdentifier(?string $value, bool $lowercase): ?string
    {
        if ($value === null || $value === '') {
            return null;
        }
        if (strlen($value) > self::MAX_IDENTIFIER_BYTES
            || !preg_match('/\A[A-Za-z0-9._:-]+\z/D', $value)) {
            self::reject();
        }
        return $lowercase ? strtolower($value) : $value;
    }

    /** @return array{string, string} */
    private static function parseHeader(string $header): array
    {
        $values = [];
        foreach (explode(',', $header) as $part) {
            $pair = explode('=', trim($part), 2);
            if (count($pair) !== 2) {
                self::reject();
            }
            $key = trim($pair[0]);
            $value = trim($pair[1]);
            if ($key === '' || $value === '') {
                self::reject();
            }
            if (!in_array($key, ['ts', 'v1'], true)) {
                continue;
            }
            if (isset($values[$key])) {
                self::reject();
            }
            $values[$key] = $value;
        }

        if (!isset($values['ts'], $values['v1'])
            || !preg_match('/\A[1-9][0-9]{9}(?:[0-9]{3})?\z/D', $values['ts'])
            || !preg_match('/\A[a-f0-9]{64}\z/D', $values['v1'])) {
            self::reject();
        }
        return [$values['ts'], $values['v1']];
    }

    private static function reject(): never
    {
        throw new RuntimeException('Mercado Pago webhook signature rejected.');
    }
}
