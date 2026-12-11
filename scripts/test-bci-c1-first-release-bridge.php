<?php
declare(strict_types=1);
// Synthetic hook fixture; no WordPress, database, provider or host access.
define('ABSPATH', __DIR__);
define('WP_PLUGIN_DIR', $argv[1] . '/plugins');
$mode = $argv[2];
if ($mode !== 'cron-disabled-missing') define('DISABLE_WP_CRON', true);
if ($mode !== 'http-unblocked') define('WP_HTTP_BLOCK_EXTERNAL', true);
if ($mode === 'flag-false') define('BAKATA_C1_DISABLE_ASYNC_RUNNER', false);
if ($mode === 'direct-cron') define('DOING_CRON', true);
$filters = [];
$actions = [];
function add_filter($name, $callback, $priority): void {
    $GLOBALS['filters'][$name][$priority][implode('::', $callback)] = $callback;
}
function add_action($name, $callback, $priority): void {
    $GLOBALS['actions'][$name][$priority][implode('::', $callback)] = $callback;
}
function apply_filters($name, $value): mixed {
    foreach ($GLOBALS['filters'][$name] ?? [] as $callbacks) {
        foreach ($callbacks as $callback) $value = $callback($value);
    }
    return $value;
}
function has_action($name, $callback): int|false {
    foreach ($GLOBALS['actions'][$name] ?? [] as $priority => $callbacks) {
        if (isset($callbacks[implode('::', $callback)])) return $priority;
    }
    return false;
}
final class Denied extends RuntimeException {}
function wp_die($message, $title, $args): never {
    if ($args !== ['response' => 503]) exit(9);
    throw new Denied();
}
use Bakata\Core\Observability\C1SchedulerContainment as Guard;
$native = WP_PLUGIN_DIR . '/bakata-core/src/Observability/C1SchedulerContainment.php';
$companion = $argv[1] . '/mu-plugins/bakata-c1-bridge/guard.php';
$expected = in_array($mode, ['legacy', 'native'], true);
if ($mode === 'preloaded') require_once $companion;
try {
    require $argv[1] . '/mu-plugins/000-bakata-c1-first-release.php';
    if (!$expected) exit(2);
    $origin = (new ReflectionClass(Guard::class))->getFileName();
    if ($origin !== ($mode === 'native' ? $native : $companion)) exit(3);
    if ($mode === 'native') {
        require_once $native;
        Guard::register();
    }
    if (count(Guard::evidence()) !== 6 || in_array(false, Guard::evidence(), true)) exit(4);
    if (count($GLOBALS['filters']['action_scheduler_allow_async_request_runner'][PHP_INT_MAX]) !== 1) exit(5);
    foreach (['wp_ajax_as_async_request_queue_runner','wp_ajax_nopriv_as_async_request_queue_runner'] as $hook) {
        if (count($GLOBALS['actions'][$hook][PHP_INT_MIN]) !== 1) exit(6);
        try { Guard::denyRequest(); exit(7); } catch (Denied) {}
    }
} catch (Denied) {
    if ($expected) exit(8);
}
echo "C1_FIRST_RELEASE_BRIDGE {$mode} PASS\n";
