<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

use WP_Error;
use WP_REST_Request;
use WP_REST_Response;

/**
 * Authenticated producer-to-WordPress snapshot handoff.
 * Stores only the already-minimized IC-07 export, never the producer database.
 */
final class CommercialCenterIngest
{
    private const OPTION = 'bakata_commercial_center_snapshot_v1';
    private const WINDOW = 300;

    public static function register(): void
    {
        add_action('rest_api_init', static function (): void {
            register_rest_route('bakata/v1', '/commercial-center', [
                'methods' => 'POST',
                'permission_callback' => [self::class, 'authenticate'],
                'callback' => [self::class, 'receive'],
            ]);
        });
    }

    private static function error(string $code, int $status): WP_Error
    {
        return new WP_Error($code, 'No se pudo aceptar la instantánea comercial.', ['status' => $status]);
    }

    private static function verifiedBody(WP_REST_Request $request): string|WP_Error
    {
        $body = $request->get_body();
        $key = defined('BAKATA_COMMERCIAL_CENTER_HMAC_KEY')
            ? constant('BAKATA_COMMERCIAL_CENTER_HMAC_KEY') : null;
        $timestamp = $request->get_header('x-bakata-timestamp');
        $signature = $request->get_header('x-bakata-signature');
        if (!is_string($key) || strlen($key) < 32 || !is_string($body)
            || strlen($body) < 1 || strlen($body) > CommercialCenterSnapshot::MAX_BYTES
            || !is_string($timestamp) || !preg_match('/\A[1-9][0-9]{9}\z/D', $timestamp)
            || abs(time() - (int) $timestamp) > self::WINDOW
            || !is_string($signature) || !preg_match('/\Av1=[a-f0-9]{64}\z/D', $signature)) {
            return self::error('bakata_commercial_center_auth', 401);
        }
        $message = "bakata-commercial-center-v1\n{$timestamp}\n".hash('sha256', $body);
        if (!hash_equals('v1='.hash_hmac('sha256', $message, $key), $signature)) {
            return self::error('bakata_commercial_center_auth', 401);
        }
        return $body;
    }

    public static function authenticate(WP_REST_Request $request): bool|WP_Error
    {
        $body = self::verifiedBody($request);
        return is_string($body) ? true : $body;
    }

    public static function receive(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        $body = self::verifiedBody($request);
        if (!is_string($body)) {
            return $body;
        }
        try {
            $snapshot = CommercialCenterSnapshot::decode($body);
        } catch (\Throwable) {
            return self::error('bakata_commercial_center_invalid', 400);
        }

        $existing = get_option(self::OPTION, '');
        if (is_string($existing) && $existing !== '') {
            try {
                $previous = CommercialCenterSnapshot::decode($existing);
            } catch (\Throwable) {
                return self::error('bakata_commercial_center_store_invalid', 503);
            }
            if ($snapshot['as_of'] < $previous['as_of']) {
                return self::error('bakata_commercial_center_stale', 409);
            }
        }
        update_option(self::OPTION, $body, false);
        if (get_option(self::OPTION, null) !== $body) {
            return self::error('bakata_commercial_center_store', 503);
        }
        return new WP_REST_Response(['accepted' => true, 'as_of' => $snapshot['as_of']], 200);
    }

    public static function snapshot(): ?array
    {
        $raw = get_option(self::OPTION, '');
        if (!is_string($raw) || $raw === '') {
            return null;
        }
        try {
            return CommercialCenterSnapshot::decode($raw);
        } catch (\Throwable) {
            return null;
        }
    }
}
