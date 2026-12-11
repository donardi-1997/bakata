<?php
declare(strict_types=1);
$filters = [];
function add_filter($hook, $callback, $priority): void {
    $GLOBALS['filters'][] = [$hook, $callback, $priority];
}
require __DIR__.'/../wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php';
use Bakata\Core\Observability\C1SchedulerContainment;
$mode = $argv[1] ?? '';
if ($mode === 'enabled') define('BAKATA_C1_DISABLE_ASYNC_RUNNER', true);
if ($mode === 'false') define('BAKATA_C1_DISABLE_ASYNC_RUNNER', false);
C1SchedulerContainment::register();
if ($mode === 'enabled') {
    if (count($filters) !== 1 || $filters[0][0] !== 'action_scheduler_allow_async_request_runner'
        || $filters[0][2] !== PHP_INT_MAX || call_user_func($filters[0][1], true) !== false) {
        exit(2);
    }
} elseif (count($filters) !== 0) {
    exit(3);
}
echo "C1_SCHEDULER_CONTAINMENT {$mode} PASS\n";
