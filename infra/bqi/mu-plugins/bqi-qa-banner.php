<?php
/**
 * Plugin Name: Bakatá QA safety banner
 * Description: Marks the isolated BQI storefront as staging and prevents indexing.
 */

if (!defined('ABSPATH')) {
    exit;
}

add_action('wp_body_open', static function (): void {
    echo '<div role="status" style="position:relative;z-index:99999;background:#7f1d1d;color:#fff;padding:.75rem;text-align:center;font-weight:700">'
        . esc_html__('QA ENVIRONMENT — synthetic data only — no real orders or payments', 'bakata')
        . '</div>';
}, 1);

add_action('send_headers', static function (): void {
    if (!headers_sent()) {
        header('X-Robots-Tag: noindex, nofollow, noarchive', true);
    }
}, 0);

add_filter('robots_txt', static function (): string {
    return "User-agent: *\nDisallow: /\n";
}, PHP_INT_MAX);
