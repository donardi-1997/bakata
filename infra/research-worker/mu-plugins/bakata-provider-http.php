<?php
/**
 * Plugin Name: Bakatá provider HTTP access
 * Description: Allows only the commercial Dropi connector to reach api.dropi.co over HTTPS under /integrations/, keeping the global HTTP block for every other caller and host.
 */
declare(strict_types=1);

defined('ABSPATH') || exit;

if (!defined('WP_ACCESSIBLE_HOSTS')) {
    define('WP_ACCESSIBLE_HOSTS', 'api.dropi.co');
}

add_filter('pre_http_request', static function (mixed $pre, array $args, string $url): mixed {
    if (parse_url($url, PHP_URL_HOST) !== 'api.dropi.co') {
        return $pre;
    }
    if ($pre !== false) {
        return $pre;
    }
    $connector = false;
    foreach (debug_backtrace(DEBUG_BACKTRACE_IGNORE_ARGS, 40) as $frame) {
        if (str_contains($frame['file'] ?? '', '/plugins/wc-dropi-integration/')) {
            $connector = true;
            break;
        }
    }
    if (!$connector) {
        return new WP_Error('bakata_provider_http_denied',
            'HTTP externo reservado al conector comercial autorizado.', ['status' => 403]);
    }
    $scheme = parse_url($url, PHP_URL_SCHEME);
    $path = parse_url($url, PHP_URL_PATH) ?: '';
    if ($scheme !== 'https' || !str_starts_with($path, '/integrations/')) {
        return new WP_Error('bakata_provider_http_denied',
            'Ruta de proveedor no autorizada.', ['status' => 403]);
    }
    return $pre;
}, 1, 3);
