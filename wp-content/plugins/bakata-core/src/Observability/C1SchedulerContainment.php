<?php
declare(strict_types=1);
namespace Bakata\Core\Observability;

/**
 * Explicit prelaunch C1 scheduler containment. Default behaviour is unchanged.
 * This guards native entrypoints, not arbitrary PHP/SQL writers.
 * The bounded host runner is independently gated and is not enabled here.
 */
final class C1SchedulerContainment
{
    private const FILTER = 'action_scheduler_allow_async_request_runner';
    private const AJAX = [
        'wp_ajax_as_async_request_queue_runner',
        'wp_ajax_nopriv_as_async_request_queue_runner',
    ];

    public static function enabled(): bool
    {
        return defined('BAKATA_C1_DISABLE_ASYNC_RUNNER') && BAKATA_C1_DISABLE_ASYNC_RUNNER === true;
    }

    public static function register(): void
    {
        if (!self::enabled()) {
            return;
        }
        // DISABLE_WP_CRON prevents spawning but not direct wp-cron.php calls.
        // This plugin is loaded before the core cron dispatcher executes jobs.
        if (defined('DOING_CRON') && DOING_CRON === true) {
            self::denyRequest();
        }
        add_filter(self::FILTER, [self::class, 'deny'], PHP_INT_MAX);
        // Also refuse direct requests to the native AS dispatch endpoint.
        foreach (self::AJAX as $hook) {
            add_action($hook, [self::class, 'denyRequest'], PHP_INT_MIN);
        }
    }

    public static function deny(mixed $allowed): bool
    {
        return false;
    }

    public static function denyRequest(): never
    {
        wp_die('Scheduler temporarily unavailable.', '', ['response' => 503]);
        // Preserve fail-closed behaviour even if a custom wp_die handler returns.
        exit;
    }

    /**
     * Effective hook/constant observation from an already bootstrapped runtime.
     * No queue calls, scheduling, database reads, or network I/O. Not a host
     * attestation; a private, separately authorized caller must bind the runtime
     * identity and prove actual route denial in a disposable native fixture.
     */
    public static function evidence(): array
    {
        return [
            'enabled' => self::enabled(),
            'cron_disabled' => defined('DISABLE_WP_CRON') && DISABLE_WP_CRON === true,
            'http_block_external' => defined('WP_HTTP_BLOCK_EXTERNAL') && WP_HTTP_BLOCK_EXTERNAL === true,
            'async_denied' => apply_filters(self::FILTER, true) === false,
            'authenticated_ajax_guard' => has_action(self::AJAX[0], [self::class, 'denyRequest']) === PHP_INT_MIN,
            'anonymous_ajax_guard' => has_action(self::AJAX[1], [self::class, 'denyRequest']) === PHP_INT_MIN,
        ];
    }
}
