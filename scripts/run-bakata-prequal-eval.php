<?php
declare(strict_types=1);
/*
 * One-shot runner for the stage-1 commercial prequalification evaluation.
 *
 * The production WP image carries no WP-CLI binary (verified on host:
 * `wp` not found, exit 127), so this mirrors the proven bootstrap of
 * scripts/bk_catalog_stats.php: load WordPress as www-data, act as the
 * administrator user, then run install() + runAll() on the STORED catalog
 * observations only. Zero provider/Dropi queries are made.
 *
 * Usage (inside the WP container, as www-data):
 *   docker cp scripts/run-bakata-prequal-eval.php <WP_CONTAINER>:/tmp/run-bakata-prequal-eval.php
 *   docker exec --user 33:33 <WP_CONTAINER> php -d display_errors=0 /tmp/run-bakata-prequal-eval.php > prequal-eval-out.json
 *
 * Output: single JSON object on stdout with the runAll summary,
 * countsByStatus for the resolved rules version, and wall seconds.
 * Any failure exits non-zero with a sanitized STDERR label
 * (exception class + message truncated to 300 chars, control chars stripped).
 */

define('WP_USE_THEMES', false);
define('DOING_CRON', true);
$_SERVER['HTTP_HOST'] = 'bakata.store';
$_SERVER['HTTPS'] = 'on';
$_SERVER['REQUEST_METHOD'] = 'GET';
require '/var/www/html/wp-load.php';
wp_set_current_user(1);
if (!current_user_can('manage_options')) { fwrite(STDERR, "capability denied\n"); exit(2); }

if (!class_exists('Bakata\\Core\\Intelligence\\CommercialPrequalificationStore')
    || !class_exists('Bakata\\Core\\Intelligence\\CommercialPrequalification')) {
    fwrite(STDERR, "prequalification classes unavailable in deployed artefact\n");
    exit(3);
}

$started = time();
try {
    $store = new \Bakata\Core\Intelligence\CommercialPrequalificationStore($GLOBALS['wpdb']);
    $store->install();
    $summary = $store->runAll(500);
    $counts = $store->countsByStatus();
    $config = \Bakata\Core\Intelligence\CommercialPrequalification::loadConfig()
        ?? \Bakata\Core\Intelligence\CommercialPrequalification::defaultConfig();
    echo json_encode([
        'summary' => $summary,
        'counts_by_status' => $counts,
        'rules_version' => $config['rules_version'] ?? null,
        'config_sha256' => \Bakata\Core\Intelligence\CommercialPrequalification::configSha256($config),
        'wall_seconds' => time() - $started,
    ], JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n";
} catch (\Throwable $e) {
    $message = (string) preg_replace('/[\x00-\x1F\x7F]/', '', $e->getMessage());
    if (strlen($message) > 300) {
        $message = substr($message, 0, 300);
    }
    fwrite(STDERR, 'evaluation failed: ' . get_class($e) . ': ' . $message . "\n");
    exit(3);
}
