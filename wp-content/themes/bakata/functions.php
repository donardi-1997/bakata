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
