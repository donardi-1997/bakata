<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * CLI-only, read-only export of the stage-3 evidence worksheet for the
 * persisted stage-2 queue. It performs no network access, no scoring and
 * no commercial action; the only write is the single private JSON file
 * passed with --out (refused inside the web root, refused over links).
 *
 *   wp bakata-stage3 worksheet --layer=1 --operator=<ref> \
 *       --captured-on=YYYY-MM-DD --out=/ruta/privada/hoja.json
 *
 * Without --out the worksheet JSON is printed to stdout and the summary
 * goes to stderr, so redirection yields parseable JSON.
 */
final class Stage3EvidenceWorksheet
{
    private const PAGE = 500;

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
        $rawLayer = self::flag($assocArgs, 'layer');
        if ($rawLayer !== null) {
            if (preg_match('/\A[1-9][0-9]*\z/D', $rawLayer) !== 1) {
                \WP_CLI::error('--layer must be a positive integer.');
            }
            $layer = (int) $rawLayer;
        }
        $today = gmdate('Y-m-d');
        $capturedOn = self::flag($assocArgs, 'captured-on') ?? $today;
        if (!self::isDate($capturedOn) || $capturedOn > $today) {
            \WP_CLI::error('--captured-on must be a valid date not after today (UTC).');
        }
        $operator = self::flag($assocArgs, 'operator');
        if ($operator === null) {
            $user = function_exists('wp_get_current_user') ? wp_get_current_user() : null;
            $operator = is_object($user) ? (string) ($user->user_login ?? '') : '';
        }
        if ($operator === '') {
            \WP_CLI::error('--operator is required when the current user has no login.');
        }
        $out = self::flag($assocArgs, 'out') ?? '';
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
            $worksheet = Stage3MarketEvidenceContract::worksheet($rows, $capturedOn, $operator, $layer);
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
            . $worksheet['priority']['remaining_candidate'] . ' remaining, '
            . $worksheet['unrankable_skipped'] . ' unrankable skipped)';
        if ($out === '') {
            fwrite(STDOUT, $json . "\n");
            fwrite(STDERR, 'Stage-3 worksheet prepared: ' . $summary . ".\n");
            return;
        }
        self::writePrivate($out, $json . "\n");
        fwrite(STDERR, 'Stage-3 worksheet written: ' . $summary . ' to ' . $out . ".\n");
    }

    /** WP-CLI turns a valueless or repeated flag into true/array: reject both. */
    private static function flag(array $assocArgs, string $key): ?string
    {
        if (!array_key_exists($key, $assocArgs)) {
            return null;
        }
        $value = $assocArgs[$key];
        if (!is_string($value) || $value === '') {
            \WP_CLI::error('--' . $key . ' requires exactly one string value.');
        }
        return $value;
    }

    private static function isDate(string $value): bool
    {
        if (preg_match('/\A(\d{4})-(\d{2})-(\d{2})\z/D', $value, $m) !== 1) {
            return false;
        }
        return checkdate((int) $m[2], (int) $m[3], (int) $m[1]);
    }

    /**
     * Writes through a 0600 temp file in the already-validated directory and
     * renames it into place: never follows a pre-existing link and never
     * leaves a truncated JSON file reported as success.
     */
    private static function writePrivate(string $out, string $contents): void
    {
        $dir = realpath(dirname($out));
        if ($dir === false || !is_dir($dir) || !is_writable($dir)) {
            \WP_CLI::error('Output directory must exist and be writable.');
        }
        if (defined('ABSPATH')) {
            $root = realpath(ABSPATH);
            if (is_string($root) && self::inside($dir, $root)) {
                \WP_CLI::error('Refusing to write evidence inside the web root; use a private directory.');
            }
        }
        if (is_link($out)) {
            \WP_CLI::error('Refusing to write through a symbolic link.');
        }
        if (file_exists($out) && (!is_file($out) || (function_exists('is_link') && is_link($out)))) {
            \WP_CLI::error('Refusing to overwrite a non-regular file.');
        }
        $target = rtrim($dir, '/\\') . DIRECTORY_SEPARATOR . basename($out);
        $temp = tempnam($dir, '.bakata-worksheet-');
        if ($temp === false) {
            \WP_CLI::error('Could not create a temporary worksheet file.');
        }
        try {
            $handle = fopen($temp, 'wb');
            if ($handle === false) {
                \WP_CLI::error('Could not open the temporary worksheet file.');
            }
            $written = fwrite($handle, $contents);
            fflush($handle);
            fclose($handle);
            if ($written !== strlen($contents)) {
                \WP_CLI::error('Worksheet write was incomplete.');
            }
            if (DIRECTORY_SEPARATOR !== '\\' && !chmod($temp, 0600)) {
                \WP_CLI::error('Could not restrict worksheet permissions.');
            }
            if (!rename($temp, $target)) {
                \WP_CLI::error('Could not move the worksheet into place.');
            }
        } finally {
            if (is_file($temp)) {
                @unlink($temp);
            }
        }
    }

    private static function inside(string $path, string $root): bool
    {
        $path = rtrim(str_replace('\\', '/', $path), '/') . '/';
        $root = rtrim(str_replace('\\', '/', $root), '/') . '/';
        return str_starts_with($path, $root);
    }
}
