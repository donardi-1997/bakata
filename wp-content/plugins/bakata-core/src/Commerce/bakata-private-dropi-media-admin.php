<?php
/**
 * Prelaunch private Dropi media, admin side: loads the script that shows imported images.
 *
 * Nginx keeps /wp-content/uploads/ closed during prelaunch, so those images answer 503. The
 * script points the displayed <img> at the authenticated handler. The server never emits the
 * private address, so it cannot reach saved content, emails, REST or feeds.
 */
defined('ABSPATH') || exit;

add_action('admin_enqueue_scripts', static function (): void {
    if (!current_user_can('manage_options') || !current_user_can('manage_woocommerce')) { return; }
    $upload = wp_get_upload_dir();
    $core = dirname(__DIR__, 2);
    $script = $core . '/assets/js/private-dropi-media.js';
    if (!empty($upload['error']) || !is_string($upload['baseurl'] ?? null) || !is_file($script)) { return; }
    wp_enqueue_script('bakata-private-dropi-media', plugins_url('assets/js/private-dropi-media.js', $core . '/bakata-core.php'), [], (string) filemtime($script), true);
    wp_add_inline_script('bakata-private-dropi-media', 'window.bakataPrivateDropiMedia=' . wp_json_encode([
        'uploads' => trailingslashit($upload['baseurl']) . 'bakata-dropi/',
        'handler' => admin_url('index.php'),
    ]) . ';', 'before');
});
