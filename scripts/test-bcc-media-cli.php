<?php
declare(strict_types=1);
// Standalone CLI regression: fake wp-load files, no WordPress, database or network.
// Covers the WP-Cron guards and exit codes of bin/bcc-media.php.

function media_cli_ok(bool $condition, string $label): void
{
    if (!$condition) {
        fwrite(STDERR, "BCC media CLI: $label\n");
        exit(1);
    }
}

/** @return array{int,string,string} */
function media_cli_run(string $entry, array $extra = [], array $args = []): array
{
    $command = [PHP_BINARY, '-d', 'display_errors=0', ...$extra, $entry, ...$args];
    $process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
    if (!is_resource($process)) {
        throw new RuntimeException('Could not start the CLI.');
    }
    fclose($pipes[0]);
    $stdout = (string) stream_get_contents($pipes[1]);
    $stderr = (string) stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    return [proc_close($process), $stdout, $stderr];
}

function media_cli_write(string $path, string $contents): void
{
    $directory = dirname($path);
    if (!is_dir($directory) && !mkdir($directory, 0700, true) && !is_dir($directory)) {
        throw new RuntimeException('Could not create the fake WordPress tree.');
    }
    if (file_put_contents($path, $contents) === false) {
        throw new RuntimeException('Could not write the fake WordPress file.');
    }
}

/**
 * Copy the real CLI into a fake WordPress layout. For the post-load case only, the pre-load DISABLE_WP_CRON
 * definition is removed: PHP user constants are immutable, so a fake wp-config cannot otherwise simulate a value
 * that changed between wp-load's two sides. Every other case runs the exact file.
 */
function media_cli_install(string $source, string $entry, bool $postLoad = false): void
{
    $contents = (string) file_get_contents($source);
    if ($postLoad) {
        $needle = "if (!defined('DISABLE_WP_CRON')) {\n    define('DISABLE_WP_CRON', true);\n}";
        $replacement = '// Post-load regression: the fake wp-config sets DISABLE_WP_CRON in this copy.';
        $count = 0;
        $contents = str_replace($needle, $replacement, $contents, $count);
        if ($count !== 1) {
            throw new RuntimeException('The post-load regression could not prepare its copy.');
        }
    }
    media_cli_write($entry, $contents);
}

$source = __DIR__ . '/../wp-content/plugins/bakata-core/bin/bcc-media.php';
media_cli_ok(is_file($source), 'the CLI source exists');
$root = sys_get_temp_dir() . DIRECTORY_SEPARATOR . 'bcc-media-cli-' . bin2hex(random_bytes(6));
$wipe = static function (string $path) use (&$wipe): void {
    if (is_link($path) || is_file($path)) {
        @unlink($path);
        return;
    }
    if (!is_dir($path)) {
        return;
    }
    foreach (scandir($path) ?: [] as $name) {
        if ($name !== '.' && $name !== '..') {
            $wipe($path . DIRECTORY_SEPARATOR . $name);
        }
    }
    @rmdir($path);
};
register_shutdown_function(static function () use ($root, $wipe): void { $wipe($root); });

$newCase = static function (string $name, bool $postLoad = false) use ($root, $source): array {
    $base = $root . DIRECTORY_SEPARATOR . $name;
    $entry = $base . '/wp-content/plugins/bakata-core/bin/bcc-media.php';
    media_cli_install($source, $entry, $postLoad);
    return [$base, $entry];
};
$loaded = static fn(string $base): string => $base . '/loaded.marker';
$runtime = static fn(string $base): string => $base . '/runtime.marker';
$shutdown = static fn(string $base): string => $base . '/shutdown.marker';

// 1. wp-config tries to enable WP-Cron. DOING_CRON was defined before wp-load, so no shutdown hook is registered,
//    and the post-load DISABLE_WP_CRON check exits 78 before Runtime::runMedia.
[$base, $entry] = $newCase('post-load', true);
media_cli_write($base . '/wp-load.php', "<?php
namespace {
    file_put_contents(" . var_export($loaded($base), true) . ", 'loaded');
    require __DIR__ . '/wp-config.php';
}
namespace Bakata\\Core\\WhatsApp {
    final class Runtime {
        public static function runMedia(): array {
            file_put_contents(" . var_export($runtime($base), true) . ", 'runtime');
            return ['errors' => []];
        }
    }
}
");
media_cli_write($base . '/wp-config.php', "<?php
define('DISABLE_WP_CRON', false);
if (!defined('DOING_CRON')) {
    register_shutdown_function(static function (): void { file_put_contents(" . var_export($shutdown($base), true) . ", 'cron'); });
}
define('DOING_CRON', false);
");
[$rc, $out, $err] = media_cli_run($entry);
media_cli_ok($rc === 78 && $out === '' && $err === "wp-cron-enabled\n", "post-load cron config exits 78 (rc=$rc out=$out err=$err)");
media_cli_ok(is_file($loaded($base)), 'the fake wp-load ran before the post-load check');
media_cli_ok(!file_exists($runtime($base)), 'the post-load refusal does no media work');
media_cli_ok(!file_exists($shutdown($base)), 'DOING_CRON prevents the shutdown marker');

// 2. Normal wp-load: DISABLE_WP_CRON is left as the CLI set it, and Runtime returns a benign result.
[$base, $entry] = $newCase('normal');
media_cli_write($base . '/wp-load.php', "<?php
namespace {
    file_put_contents(" . var_export($loaded($base), true) . ", 'loaded');
}
namespace Bakata\\Core\\WhatsApp {
    final class Runtime {
        public static function runMedia(): array {
            file_put_contents(" . var_export($runtime($base), true) . ", 'runtime');
            return ['media' => ['stored' => 1], 'errors' => []];
        }
    }
}
");
[$rc, $out, $err] = media_cli_run($entry);
media_cli_ok($rc === 0 && $err === '', "normal CLI exits 0 without warnings (rc=$rc err=$err)");
media_cli_ok(trim($out) === '{"media":{"stored":1},"errors":[]}', 'normal CLI prints the JSON result');
media_cli_ok(is_file($loaded($base)) && is_file($runtime($base)), 'normal wp-load and Runtime both ran');

// 3. A caller that already enabled WP-Cron is refused before wp-load; the marker proves it.
[$base, $entry] = $newCase('caller-disabled-false');
media_cli_write($base . '/wp-load.php', "<?php
file_put_contents(" . var_export($loaded($base), true) . ", 'loaded');
");
$prepend = $base . '/prepend.php';
media_cli_write($prepend, "<?php
define('DISABLE_WP_CRON', false);
");
[$rc, $out, $err] = media_cli_run($entry, ['-d', 'auto_prepend_file=' . $prepend]);
media_cli_ok($rc === 78 && $out === '' && $err === "wp-cron-enabled\n", "caller DISABLE_WP_CRON=false exits 78 (rc=$rc out=$out err=$err)");
media_cli_ok(!file_exists($loaded($base)) && !file_exists($runtime($base)), 'the caller refusal happens before wp-load and media work');

// 4. The same early refusal for a caller that already enabled DOING_CRON.
[$base, $entry] = $newCase('caller-doing-false');
media_cli_write($base . '/wp-load.php', "<?php
file_put_contents(" . var_export($loaded($base), true) . ", 'loaded');
");
$prepend = $base . '/prepend.php';
media_cli_write($prepend, "<?php
define('DOING_CRON', false);
");
[$rc, $out, $err] = media_cli_run($entry, ['-d', 'auto_prepend_file=' . $prepend]);
media_cli_ok($rc === 78 && $out === '' && $err === "wp-cron-enabled\n", "caller DOING_CRON=false exits 78 (rc=$rc out=$out err=$err)");
media_cli_ok(!file_exists($loaded($base)), 'the DOING_CRON caller refusal also happens before wp-load');

// 5. wp-config may declare the expected value again; the warning is suppressed and the lease exit is preserved.
[$base, $entry] = $newCase('lease');
media_cli_write($base . '/wp-load.php', "<?php
namespace {
    define('DISABLE_WP_CRON', true);
}
namespace Bakata\\Core\\WhatsApp {
    final class Runtime {
        public static function runMedia(): array {
            file_put_contents(" . var_export($runtime($base), true) . ", 'runtime');
            return ['skipped' => 'lease'];
        }
    }
}
");
[$rc, $out, $err] = media_cli_run($entry);
media_cli_ok($rc === 75 && trim($out) === '{"skipped":"lease"}' && $err === '', "the lease result exits 75 with JSON (rc=$rc out=$out err=$err)");
media_cli_ok(is_file($runtime($base)), 'the lease result came from Runtime::runMedia');

// 6. Any argument is a usage error, refused before wp-load: asking for help must never run a real pass.
[$base, $entry] = $newCase('arguments');
media_cli_write($base . '/wp-load.php', "<?php
file_put_contents(" . var_export($loaded($base), true) . ", 'loaded');
");
foreach ([[[], '--help'], [[], 'extra'], [['-d', 'variables_order=EGPC'], '--help'], [['-d', 'register_argc_argv=0'], '--help']] as [$settings, $arg]) {
    [$rc, $out, $err] = media_cli_run($entry, $settings, [$arg]);
    $label = implode(' ', [...$settings, $arg]);
    media_cli_ok($rc === 64 && $out === '' && $err === "usage: php bcc-media.php (no arguments)\n"
        && !file_exists($loaded($base)), "$label is refused before wp-load (rc=$rc out=$out err=$err)");
}

$wipe($root);
echo "BCC media CLI: OK\n";