<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * CLI-only, read-only export of the stage-3 evidence worksheet for the
 * persisted stage-2 queue. It performs no network access, no scoring and
 * no commercial action; the only write is the single private JSON file
 * passed with --out (refused inside the web root).
 *
 *   wp bakata-stage3 worksheet --layer=1 --operator=<ref> \
 *       --captured-on=YYYY-MM-DD --out=/ruta/privada/hoja.json
 *
 * Without --out the worksheet is printed to stdout.
 */
final class Stage3EvidenceWorksheet
{
    private const PAGE = 200;

    public static function register(): void
    {
        if (defined('WP_CLI') && WP_CLI && class_exists('\\WP_CLI')) {
            \WP_CLI::add_command('bakata-stage3 worksheet', [self::class, 'cliWorksheet']);
        }
    }

    public static function cliWorksheet(array $args, array $assocArgs): void
    {
        if ($args !== []) {
            \WP_CLI::error('This command does not accept arguments.');
        }
        foreach (array_keys($assocArgs) as $key) {
            if (!in_array($key, ['layer', 'operator', 'captured-on', 'out'], true)) {
                \WP_CLI::error('Unknown flag: --' . $key);
            }
        }
        if (!function_exists('current_user_can') || !current_user_can('manage_options')) {
            \WP_CLI::error('Stage-3 worksheet export requires manage_options (use --user=<administrator>).');
        }
        global $wpdb;
        if (!isset($wpdb) || !$wpdb instanceof \wpdb) {
            \WP_CLI::error('WordPress database connection unavailable.');
        }
        $layer = null;
        if (array_key_exists('layer', $assocArgs)) {
            $rawLayer = (string) $assocArgs['layer'];
            if (preg_match('/\A[1-9][0-9]*\z/D', $rawLayer) !== 1) {
                \WP_CLI::error('--layer must be a positive integer.');
            }
            $layer = (int) $rawLayer;
        }
        $operator = (string) ($assocArgs['operator'] ?? '');
        $capturedOn = (string) ($assocArgs['captured-on'] ?? gmdate('Y-m-d'));
        $out = (string) ($assocArgs['out'] ?? '');
        try {
            $store = new CommercialStage2Store($wpdb);
            $rows = [];
            $cursor = null;
            do {
                $page = $store->listQueue($layer, null, null, $cursor, self::PAGE);
                foreach ($page as $row) {
                    $rows[] = $row;
                }
                $cursor = $page === [] ? null : CommercialStage2Store::queueCursorForRow($page[count($page) - 1]);
            } while ($cursor !== null && count($page) === self::PAGE);
            $worksheet = Stage3MarketEvidenceContract::worksheet($rows, $capturedOn, $operator);
        } catch (\Throwable $e) {
            $message = (string) preg_replace('/[\x00-\x1F\x7F]/', '', $e->getMessage());
            if (strlen($message) > 300) {
                $message = substr($message, 0, 300);
            }
            \WP_CLI::error('Stage-3 worksheet failed: ' . get_class($e) . ': ' . $message);
        }
        $json = json_encode($worksheet, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT);
        if (!is_string($json)) {
            \WP_CLI::error('Worksheet encoding failed.');
        }
        $summary = $worksheet['entry_count'] . ' entries ('
            . $worksheet['priority']['pareto_1_first'] . ' layer-1 first, '
            . $worksheet['priority']['remaining_candidate'] . ' remaining)';
        if ($out === '') {
            \WP_CLI::log($json);
            \WP_CLI::success('Stage-3 worksheet prepared: ' . $summary . '.');
            return;
        }
        $dir = realpath(dirname($out));
        if ($dir === false || !is_dir($dir) || !is_writable($dir)) {
            \WP_CLI::error('Output directory must exist and be writable.');
        }
        if (defined('ABSPATH')) {
            $root = realpath(ABSPATH);
            if (is_string($root) && ($dir === $root || str_starts_with(str_replace('\\', '/', $dir) . '/', rtrim(str_replace('\\', '/', $root), '/') . '/'))) {
                \WP_CLI::error('Refusing to write evidence inside the web root; use a private directory.');
            }
        }
        if (file_put_contents($out, $json . "\n", LOCK_EX) === false) {
            \WP_CLI::error('Could not write the worksheet.');
        }
        @chmod($out, 0600);
        \WP_CLI::success('Stage-3 worksheet written: ' . $summary . ' to ' . $out . '.');
    }
}
