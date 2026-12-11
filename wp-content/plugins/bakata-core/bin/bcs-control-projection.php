#!/usr/bin/env php
<?php
declare(strict_types=1);

/**
 * Fixed, read-only export of the BCS Control projection for Control Bakatá.
 *
 * Replaces the wp-cli dependency: WordPress production containers have PHP but
 * not necessarily the wp binary. It accepts no arguments, starts no network
 * listener, writes nothing and prints only the already-aggregated option.
 *
 * Exit codes: 0 ok, 3 unavailable, 4 too large, 5 invalid contract,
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

require $wpLoad;
require_once __DIR__ . '/../src/WhatsApp/Config.php';
require_once __DIR__ . '/../src/WhatsApp/Control.php';

$stored = function_exists('get_option') ? get_option('bakata_bcs_control_projection', false) : false;
$result = \Bakata\Core\WhatsApp\ControlProjection::cliPayload(is_array($stored) ? $stored : null);

if ($result['json'] !== null) {
    fwrite(STDOUT, $result['json'] . "\n");
}
if ($result['error'] !== null) {
    fwrite(STDERR, $result['error'] . "\n");
}
exit($result['exit']);
