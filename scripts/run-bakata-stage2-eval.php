<?php
declare(strict_types=1);
// BOS compute over the full ~10k population peaks above a 128M limit
// (measured 152MB on the bench workstation); raise it for this CLI run.
ini_set('memory_limit', '512M');
/*
 * One-shot runner for the stage-2 commercial evaluation (BOS indexes,
 * Pareto layers and per-scenario profitability over stage-1 aptos).
 *
 * The production WP image carries no WP-CLI binary (verified on host:
 * `wp` not found, exit 127), so this mirrors the proven bootstrap of
 * scripts/run-bakata-prequal-eval.php: load WordPress as www-data,
 * act as the administrator user, then run install() + runAll() on the
 * STORED catalog observations and stage-1 results only. Zero
 * provider/Dropi queries are made.
 *
 * Usage (inside the WP container, as www-data):
 *   docker cp scripts/run-bakata-stage2-eval.php <WP_CONTAINER>:/tmp/run-bakata-stage2-eval.php
 *   docker exec --user 33:33 <WP_CONTAINER> php -d display_errors=0 /tmp/run-bakata-stage2-eval.php > stage2-eval-out.json
 *
 * Output: single JSON object on stdout with the runAll summary,
 * countsByLayer for the stored stage-2 results, gate counts from
 * summarize(), and wall seconds. Any failure exits non-zero with a
 * sanitized STDERR label (exception class + message truncated to
 * 300 chars, control chars stripped).
 */

define('WP_USE_THEMES', false);
define('DOING_CRON', true);
$_SERVER['HTTP_HOST'] = 'bakata.store';
$_SERVER['HTTPS'] = 'on';
$_SERVER['REQUEST_METHOD'] = 'GET';
require '/var/www/html/wp-load.php';
wp_set_current_user(1);
if (!current_user_can('manage_options')) { fwrite(STDERR, "capability denied\n"); exit(2); }

if (!class_exists('Bakata\\Core\\Intelligence\\CommercialStage2Store')
    || !class_exists('Bakata\\Core\\Intelligence\\CommercialProfitability')
    || !class_exists('Bakata\\Core\\Intelligence\\OpportunityScore')) {
    fwrite(STDERR, "stage-2 classes unavailable in deployed artefact\n");
    exit(3);
}

$started = time();
try {
    $store = new \Bakata\Core\Intelligence\CommercialStage2Store($GLOBALS['wpdb']);
    $store->install();
    $summary = $store->runAll(100);
    $countsByLayer = $store->countsByLayer();
    $gates = $store->summarize()['gates'];
    echo json_encode([
        'summary' => $summary,
        'counts_by_layer' => $countsByLayer,
        'gates' => $gates,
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
