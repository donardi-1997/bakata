<?php
/**
 * Temporary WP-CLI-only bootstrap for the pinned Mercado Pago runtime test.
 *
 * This file is copied into the disposable store's mu-plugins directory by CI
 * and removed before the job ends. It never enables the plugin or a gateway.
 */
if (!defined('ABSPATH') || !defined('WP_CLI') || !WP_CLI) {
    return;
}

if (!defined('DISABLE_WP_CRON')) {
    define('DISABLE_WP_CRON', true);
}

$GLOBALS['bakata_mp_reconciler_http_attempts'] = 0;
$GLOBALS['bakata_mp_reconciler_mail_attempts'] = 0;

$denialLog = getenv('BAKATA_MP_RUNTIME_DENIAL_LOG');
if (!is_string($denialLog) || $denialLog === '') {
    throw new RuntimeException('Mercado Pago runtime test requires its isolated denial log.');
}

$recordDeniedAttempt = static function (string $kind, string $target = '') use ($denialLog): void {
    $entry = $kind . ($target !== '' ? ':' . $target : '') . "\n";
    if (file_put_contents($denialLog, $entry, FILE_APPEND | LOCK_EX) === false) {
        throw new RuntimeException('Could not record a blocked Mercado Pago runtime side effect.');
    }
};

add_filter('pre_http_request', static function ($preempt, $arguments, $url) use ($recordDeniedAttempt) {
    ++$GLOBALS['bakata_mp_reconciler_http_attempts'];
    $host = is_string($url) ? (string) (parse_url($url, PHP_URL_HOST) ?: '') : '';
    $sources = [];
    foreach (debug_backtrace(DEBUG_BACKTRACE_IGNORE_ARGS, 12) as $frame) {
        $file = $frame['file'] ?? '';
        if (is_string($file) && str_contains($file, '/woocommerce-mercadopago/')) {
            $sources[] = basename($file) . ':' . (int) ($frame['line'] ?? 0)
                . ':' . (string) ($frame['function'] ?? '');
            if (count($sources) === 4) {
                break;
            }
        }
    }
    $recordDeniedAttempt('http', strtolower($host) . ($sources !== [] ? ':' . implode('>', $sources) : ''));

    return new WP_Error(
        'bakata_mp_runtime_http_blocked',
        'All HTTP is disabled in the synthetic Mercado Pago runtime test.',
    );
}, PHP_INT_MAX, 3);

add_filter('pre_wp_mail', static function ($preempt) use ($recordDeniedAttempt) {
    ++$GLOBALS['bakata_mp_reconciler_mail_attempts'];
    $recordDeniedAttempt('mail');

    return false;
}, PHP_INT_MAX);

if (getenv('BAKATA_MP_RECONCILER_RUNTIME_FIXTURE') === '1') {
    add_action('plugins_loaded', static function (): void {
        $plugin = WP_PLUGIN_DIR . '/woocommerce-mercadopago/woocommerce-mercadopago.php';
        if (!is_file($plugin)) {
            throw new RuntimeException('Pinned Mercado Pago package is not installed.');
        }

        // Checkout Pro asks for public payment-method metadata while booting.
        // Provide an empty synthetic cache so the native plugin runtime makes
        // no provider request, even before the reconciler is exercised.
        foreach (['beta', 'prod'] as $environment) {
            $cacheKey = sha1(sprintf('%senv%spk%s', 'getPaymentMethods', $environment, ''));
            set_transient($cacheKey, ['data' => [], 'status' => 200], 60);
        }

        // Load the pinned package without activating it. That avoids its
        // activation/onboarding hook while letting its native Woo handler boot.
        require_once $plugin;
    }, PHP_INT_MAX);
}
