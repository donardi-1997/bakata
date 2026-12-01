<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

add_action('after_setup_theme', static function (): void {
    add_theme_support('woocommerce');
    add_theme_support('wp-block-styles');
});

add_action('wp_head', static function (): void {
    if (is_front_page()) {
        echo '<meta name="description" content="Soluciones prácticas y productos útiles para tu día a día en Bakatá.">';
    }
});

add_filter('woocommerce_placeholder_img_src', static function (): string {
    return get_theme_file_uri('/assets/brand/demo-product-placeholder.svg');
});

add_filter('woocommerce_currency_symbol', static function (string $symbol, string $currency): string {
    return 'COP' === $currency ? 'COP' : $symbol;
}, 10, 2);
