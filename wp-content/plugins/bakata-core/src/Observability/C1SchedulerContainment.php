<?php
declare(strict_types=1);
namespace Bakata\Core\Observability;

/**
 * Explicit prelaunch C1 containment. Default WordPress behaviour is unchanged
 * unless the reviewed runtime defines BAKATA_C1_DISABLE_ASYNC_RUNNER=true.
 * The bounded host runner remains independently gated and is not enabled here.
 */
final class C1SchedulerContainment
{
    public static function register(): void
    {
        if (!defined('BAKATA_C1_DISABLE_ASYNC_RUNNER') || BAKATA_C1_DISABLE_ASYNC_RUNNER !== true) {
            return;
        }
        add_filter('action_scheduler_allow_async_request_runner', [self::class, 'deny'], PHP_INT_MAX);
    }

    public static function deny(mixed $allowed): bool
    {
        return false;
    }
}
