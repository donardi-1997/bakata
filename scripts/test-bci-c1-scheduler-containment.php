<?php
declare(strict_types=1);
$filters = [];
$actions = [];
function add_filter($hook, $callback, $priority): void {
    $GLOBALS['filters'][] = [$hook, $callback, $priority];
}
function add_action($hook, $callback, $priority): void {
    $GLOBALS['actions'][] = [$hook, $callback, $priority];
}
function apply_filters($hook, $value): mixed {
    foreach ($GLOBALS['filters'] as [$name, $callback]) {
        if ($name === $hook) $value = call_user_func($callback, $value);
    }
    return $value;
}
function has_action($hook, $callback): int|false {
    foreach ($GLOBALS['actions'] as [$name, $fn, $priority]) {
        if ($name === $hook && $fn === $callback) return $priority;
    }
    return false;
}
final class FixtureDenied extends RuntimeException {}
function wp_die($message, $title, $args): never {
    if ($args !== ['response' => 503]) exit(9);
    throw new FixtureDenied();
}
require __DIR__.'/../wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php';
use Bakata\Core\Observability\C1SchedulerContainment as Guard;
$mode = $argv[1] ?? '';
if ($mode === 'enabled' || $mode === 'cron') define('BAKATA_C1_DISABLE_ASYNC_RUNNER', true);
if ($mode === 'false') define('BAKATA_C1_DISABLE_ASYNC_RUNNER', false);
if ($mode === 'cron') define('DOING_CRON', true);
if ($mode === 'enabled') {
    define('DISABLE_WP_CRON', true);
    define('WP_HTTP_BLOCK_EXTERNAL', true);
}
try {
    Guard::register();
    if ($mode === 'cron') exit(8);
} catch (FixtureDenied) {
    if ($mode !== 'cron') exit(8);
    echo "C1_SCHEDULER_CONTAINMENT cron PASS\n";
    exit(0);
}
if ($mode === 'enabled') {
    if (count($filters) !== 1 || $filters[0][0] !== 'action_scheduler_allow_async_request_runner'
        || $filters[0][2] !== PHP_INT_MAX || call_user_func($filters[0][1], true) !== false) exit(2);
    if (count($actions) !== 2) exit(4);
    foreach (['wp_ajax_as_async_request_queue_runner','wp_ajax_nopriv_as_async_request_queue_runner'] as $hook) {
        if (has_action($hook, [Guard::class, 'denyRequest']) !== PHP_INT_MIN) exit(5);
        try {
            call_user_func([Guard::class, 'denyRequest']);
            exit(6);
        } catch (FixtureDenied) {}
    }
    if (count(Guard::evidence()) !== 6 || in_array(false, Guard::evidence(), true)) exit(7);
} elseif (count($filters) !== 0 || count($actions) !== 0 || Guard::evidence()['enabled']) {
    exit(3);
}
echo "C1_SCHEDULER_CONTAINMENT {$mode} PASS\n";
