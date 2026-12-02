<?php
/**
 * Plugin Name: BTH offline fixture guard
 * Description: Installed only inside ephemeral BTH synthetic volumes.
 */
add_filter('pre_http_request', static function () {
    return new WP_Error('bth_offline', 'Synthetic BTH network disabled');
}, PHP_INT_MAX);
add_filter('pre_wp_mail', static function () {
    return false;
}, PHP_INT_MAX);
