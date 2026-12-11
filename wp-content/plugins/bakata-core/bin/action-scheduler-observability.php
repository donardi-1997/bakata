#!/usr/bin/env php
<?php
declare(strict_types=1);

/**
 * Fixed, read-only Action Scheduler observation for Control Bakatá.
 *
 * Contract: bakata-action-scheduler-v1. It accepts no arguments and runs only
 * in CLI. STDIN may carry the bounded runner status document, either bare
 * (bakata-scheduler-status-v1) or wrapped as
 * {"status": {...}, "observed_at": <trusted epoch>}; nothing else is read.
 *
 * Exit codes: 0 captured (counts may be null), 3 database unavailable,
 * 64 usage, 69 WordPress bootstrap unavailable.
 */

if (PHP_SAPI !== 'cli') {
    fwrite(STDERR, "cli-required\n");
    exit(64);
}
if ($argc > 1) {
    fwrite(STDERR, "arguments-not-accepted\n");
    exit(64);
}

$wpLoad = dirname(__DIR__, 4) . '/wp-load.php';
if (!is_file($wpLoad)) {
    fwrite(STDERR, "wp-load-missing\n");
    exit(69);
}

$runner = '';
if (!stream_isatty(STDIN)) {
    $runner = (string) stream_get_contents(STDIN, 65537);
    if (strlen($runner) > 65536) {
        fwrite(STDERR, "runner-status-too-large\n");
        exit(64);
    }
}

require $wpLoad;
require_once __DIR__ . '/../src/WhatsApp/Store.php';
require_once __DIR__ . '/../src/Observability/ActionScheduler.php';

$reader = new \Bakata\Core\Observability\ActionSchedulerReader(
    new \Bakata\Core\WhatsApp\WpdbDb($GLOBALS['wpdb']),
    new \Bakata\Core\WhatsApp\SystemClock()
);
$result = $reader->capture($runner);
fwrite(STDOUT, json_encode($result['document'], JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n");
exit($result['exit']);
