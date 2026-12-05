<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

/** Use the configured checkout page, retaining its saved block content. */
add_filter('page_template_hierarchy', static function (array $templates): array {
    if (function_exists('wc_get_page_id') && function_exists('is_checkout')
        && is_checkout() && is_page() && get_queried_object_id() === (int) wc_get_page_id('checkout')
        && !is_wc_endpoint_url()) {
        array_unshift($templates, 'page-bakata-checkout.php');
    }
    return $templates;
});

/** Navigation only; no checkout submission, data collection or payment logic. */
function bakata_checkout_navigation(): string {
    if (!function_exists('is_checkout') || !is_checkout() || is_wc_endpoint_url() || post_password_required()) {
        return '';
    }
    $links = bakata_footer_links();
    if (empty($links['cart'])) {
        return '';
    }
    $html = bakata_purchase_steps('checkout') . '<nav class="bk-checkout-navigation" aria-label="' . esc_attr__('Navegación de compra', 'bakata') .
        '"><a class="bk-link" href="' . esc_url($links['cart']) . '">' .
        esc_html__('Volver al carrito', 'bakata') . '</a>';
    $legalLinks = array_filter([
        'privacy' => $links['privacy'] ?? '',
        'terms' => $links['terms'] ?? '',
    ]);
    foreach ($legalLinks as $key => $url) {
        $label = 'privacy' === $key ? __('Política de privacidad', 'bakata') : __('Términos y condiciones', 'bakata');
        $html .= ' <a class="bk-link bk-checkout-legal-link" href="' . esc_url($url) . '">' . esc_html($label) . '</a>';
    }
    return $html . '</nav>';
}
add_shortcode('bakata_checkout_navigation', 'bakata_checkout_navigation');

/** Keep dynamically rendered checkout errors in the field's accessible description. */
add_action('wp_enqueue_scripts', static function (): void {
    if (!function_exists('is_checkout') || !is_checkout() || is_wc_endpoint_url()) {
        return;
    }
    $relative = 'assets/js/checkout-accessibility.js';
    $path = get_theme_file_path($relative);
    if (!is_file($path)) {
        return;
    }
    wp_enqueue_script(
        'bakata-checkout-accessibility',
        get_theme_file_uri($relative),
        [],
        (string) filemtime($path),
        true
    );
}, 30);
