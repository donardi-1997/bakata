<?php
declare(strict_types=1);

/**
 * Received WhatsApp files: one bounded pass under its own lease, run by a system timer inside the container.
 *
 * Command line only: no HTTP and no WP-Cron. It never sends anything and leaves inbox, automations, outbox and
 * campaigns alone. Prints one JSON line of counts (no file names, no addresses, no tokens).
 * Usage: php bcc-media.php (no arguments; PHP must expose the argument count before WordPress loads).
 * Exit codes: 0 pass done (or the kill switch is on), 1 failure, 64 not a command line or usage error,
 * 69 WordPress or plugin missing, 75 another media pass holds the lease, 78 WP-Cron was enabled by the caller or the loaded configuration did not
 * keep it disabled.
 */

if (PHP_SAPI !== 'cli') {
    fwrite(STDERR, "cli-required\n");
    exit(64);
}

// argc also exists when variables_order omits $_SERVER; an unknown count is not safe to run.
if (($GLOBALS['argc'] ?? null) !== 1) {
    fwrite(STDERR, "usage: php bcc-media.php (no arguments)\n");
    exit(64);
}

$wpLoad = dirname(__DIR__, 4) . '/wp-load.php';
if (!is_file($wpLoad)) {
    fwrite(STDERR, "wp-load-missing\n");
    exit(69);
}

// A caller that already enabled either cron path is refused before WordPress is loaded.
if (defined('DISABLE_WP_CRON') && !DISABLE_WP_CRON) {
    fwrite(STDERR, "wp-cron-enabled\n");
    exit(78);
}
if (defined('DOING_CRON') && !DOING_CRON) {
    fwrite(STDERR, "wp-cron-enabled\n");
    exit(78);
}
// WordPress 6.9 registers wp_cron on shutdown from init only while DOING_CRON is undefined. Defining it now keeps
// wp-config from enabling that hook later, even if it tries to redefine the constant.
if (!defined('DISABLE_WP_CRON')) {
    define('DISABLE_WP_CRON', true);
}
if (!defined('DOING_CRON')) {
    define('DOING_CRON', true);
}
// wp-config may declare them too. Keep the values set above without logging the expected redefinition warnings.
$cronGuard = static function (int $severity, string $message): bool {
    return $severity === E_WARNING && (
        str_starts_with($message, 'Constant DISABLE_WP_CRON already defined')
        || str_starts_with($message, 'Constant DOING_CRON already defined')
    );
};
set_error_handler($cronGuard);
try {
    require $wpLoad;
} finally {
    restore_error_handler();
}

// Defence in depth: no media work if the final WordPress configuration does not have cron disabled.
if (!defined('DISABLE_WP_CRON') || !DISABLE_WP_CRON) {
    fwrite(STDERR, "wp-cron-enabled\n");
    exit(78);
}

if (!class_exists(\Bakata\Core\WhatsApp\Runtime::class) || !method_exists(\Bakata\Core\WhatsApp\Runtime::class, 'runMedia')) {
    fwrite(STDERR, "plugin-missing\n");
    exit(69);
}

try {
    $result = \Bakata\Core\WhatsApp\Runtime::runMedia();
} catch (\Throwable $e) {
    fwrite(STDERR, 'media-failed:' . get_class($e) . "\n");
    exit(1);
}

fwrite(STDOUT, json_encode($result, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n");
$skipped = $result['skipped'] ?? null;
if ($skipped === 'lease') {
    exit(75);
}
exit(($skipped !== null && $skipped !== 'kill_switch') || ($result['errors'] ?? []) !== [] || isset($result['skipped_after']) ? 1 : 0);
