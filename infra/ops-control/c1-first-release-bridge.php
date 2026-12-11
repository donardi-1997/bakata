<?php
/**
 * Candidate for explicit maintenance enrollment only. Not part of normal
 * WordPress deployment. Install as a reviewed root-owned MU loader with
 * the exact pinned companion guard, outside the immutable release tree.
 * No authorization, installation, provider calls or queue invocation.
 */
declare(strict_types=1);

defined('ABSPATH') || exit;

(static function (): void {
    $deny = static function (): never {
        wp_die('Scheduler containment unavailable.', '', ['response' => 503]);
        exit;
    };
    $guard = \Bakata\Core\Observability\C1SchedulerContainment::class;
    $pin = 'b01094e9a84ef3a20ded8d76e8ff71b303d0529e042a3b092fa20671363dbb79';
    $companion = __DIR__ . '/bakata-c1-bridge/guard.php';
    $native = WP_PLUGIN_DIR . '/bakata-core/src/Observability/C1SchedulerContainment.php';

    // Require the companion even when the native guard exists. An incomplete
    // installation never silently becomes a different protection profile.
    $matches = static function (string $file) use ($pin): bool {
        return is_file($file) && !is_link($file)
            && hash_file('sha256', $file) === $pin;
    };
    if (!$matches($companion) || class_exists($guard, false)
        || !defined('DISABLE_WP_CRON') || DISABLE_WP_CRON !== true
        || !defined('WP_HTTP_BLOCK_EXTERNAL') || WP_HTTP_BLOCK_EXTERNAL !== true) {
        $deny();
    }
    // No fallback for a present but unreviewed native implementation.
    if (file_exists($native) || is_link($native)) {
        if (!$matches($native)) {
            $deny();
        }
        $selected = $native;
    } else {
        $selected = $companion;
    }
    if (defined('BAKATA_C1_DISABLE_ASYNC_RUNNER')) {
        if (BAKATA_C1_DISABLE_ASYNC_RUNNER !== true) {
            $deny();
        }
    } else {
        define('BAKATA_C1_DISABLE_ASYNC_RUNNER', true);
    }
    require_once $selected;
    if (!class_exists($guard, false)
        || (new ReflectionClass($guard))->getFileName() !== $selected) {
        $deny();
    }
    // Native core will later require_once the same native path and register
    // identical callbacks. On the old release there is no second class file.
    $guard::register();
})();
