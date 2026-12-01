<?php
/**
 * Runtime smoke tests for Bakatá Core.
 * Run with: wp eval-file /opt/bakata/tests/test-bakata-core.php
 */

if (! defined('WP_CLI') || ! WP_CLI) {
    exit("This test must run through WP-CLI.\n");
}

$assert = static function (bool $condition, string $message): void {
    if (! $condition) {
        WP_CLI::error($message);
    }
};

$plugin_file = WP_PLUGIN_DIR . '/bakata-core/bakata-core.php';
$metadata = get_plugin_data($plugin_file, false, false);

$assert(is_plugin_active('bakata-core/bakata-core.php'), 'Bakatá Core is not active.');
$assert(is_readable($plugin_file), 'Bakatá Core file is not readable.');
$assert(($metadata['TextDomain'] ?? '') === 'bakata-core', 'Unexpected plugin text domain.');
$assert(($metadata['Version'] ?? '') === '0.1.0', 'Unexpected Bakatá Core version.');
$assert(class_exists('WooCommerce'), 'WooCommerce is not loaded.');

$hook_has_closure_from_file = static function (string $hook, string $file): bool {
    global $wp_filter;

    if (empty($wp_filter[$hook]->callbacks)) {
        return false;
    }

    foreach ($wp_filter[$hook]->callbacks as $callbacks) {
        foreach ($callbacks as $callback) {
            if (! ($callback['function'] ?? null) instanceof Closure) {
                continue;
            }

            $reflection = new ReflectionFunction($callback['function']);
            if ($reflection->getFileName() === $file) {
                return true;
            }
        }
    }

    return false;
};

$assert(
    $hook_has_closure_from_file('before_woocommerce_init', $plugin_file),
    'Bakatá Core did not register its WooCommerce compatibility hook.'
);
$assert(
    $hook_has_closure_from_file('plugins_loaded', $plugin_file),
    'Bakatá Core did not register its initialization hook.'
);

$ready_fired = false;
add_action('bakata_core_ready', static function () use (&$ready_fired): void {
    $ready_fired = true;
});
do_action('bakata_core_ready');
$assert($ready_fired, 'Bakatá Core ready action could not be dispatched.');

WP_CLI::success('Bakatá Core runtime tests passed.');
