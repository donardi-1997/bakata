#!/usr/bin/env php
<?php
declare(strict_types=1);

/**
 * Fixed, read-only Meta sandbox readiness report.
 *
 * Prints requirement names and booleans only: no secret values, no network.
 * Exit codes: 0 ready, 3 prerequisites missing, 64 usage, 69 bootstrap missing.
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

require $wpLoad;
require_once __DIR__ . '/../src/WhatsApp/Config.php';
require_once __DIR__ . '/../src/WhatsApp/Meta.php';

$config = \Bakata\Core\WhatsApp\Config::fromWordPress();
$public = function_exists('rest_url') ? rest_url('bakata-bcc/v1/webhook') : '';
$report = (new \Bakata\Core\WhatsApp\MetaSandboxReadiness($config, $public))->report();
fwrite(STDOUT, json_encode($report, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n");
exit($report['ready'] ? 0 : 3);
