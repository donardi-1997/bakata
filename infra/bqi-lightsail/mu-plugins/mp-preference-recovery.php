<?php
/**
 * Plugin Name: Bakatá QA Mercado Pago preference recovery adapter
 */
defined('ABSPATH') || exit;

add_action('plugins_loaded', static function (): void {
    if (
        wp_get_environment_type() !== 'staging'
        || get_option('siteurl') !== 'https://qa.bakata.store'
    ) {
        return;
    }

    $recovery = WP_PLUGIN_DIR . '/bakata-core/src/Payments/PreferenceRecovery.php';
    if (!is_readable($recovery)) {
        return;
    }

    require_once $recovery;
    if (class_exists(\Bakata\Core\Payments\PreferenceRecovery::class)) {
        \Bakata\Core\Payments\PreferenceRecovery::register();
    }
}, 99);
