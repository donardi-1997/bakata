<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

add_action('wp_enqueue_scripts', static function (): void {
    wp_enqueue_style(
        'bakata-theme-style',
        get_stylesheet_uri(),
        [],
        '0.1.2'
    );

    wp_enqueue_style(
        'bakata-brand-tokens',
        get_theme_file_uri('/assets/brand/tokens.css'),
        ['bakata-theme-style'],
        '0.1.2'
    );
});

add_action('after_setup_theme', static function (): void {
    add_theme_support('woocommerce');
    add_theme_support('wp-block-styles');
});

add_filter('render_block_core/site-title', static function (string $block_content): string {
    $logo = get_theme_file_uri('/assets/brand/logo-horizontal.svg');

    return sprintf(
        '<div class="wp-block-site-title bakata-site-logo"><a href="%1$s" rel="home"><img src="%2$s" alt="Bakatá" /></a></div>',
        esc_url(home_url('/')),
        esc_url($logo)
    );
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
