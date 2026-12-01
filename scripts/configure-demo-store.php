<?php
/**
 * Configure safe local-only WooCommerce defaults.
 * Run with: wp eval-file /opt/bakata/scripts/configure-demo-store.php
 */

if (! defined('WP_CLI') || ! WP_CLI) {
    exit("This script must run through WP-CLI.\n");
}

if (! class_exists('WooCommerce')) {
    WP_CLI::error('WooCommerce must be active before configuring the demo store.');
}

update_option('timezone_string', 'America/Bogota');
update_option('woocommerce_currency', 'COP');
update_option('woocommerce_default_country', 'CO');
update_option('woocommerce_price_num_decimals', '0');
update_option('woocommerce_enable_guest_checkout', 'yes');
update_option('woocommerce_allow_tracking', 'no');
update_option('woocommerce_coming_soon', 'no');
// Use the theme's branded SVG instead of WooCommerce's gray media placeholder.
update_option('woocommerce_placeholder_image', 0);

if (function_exists('wp_version_check')) {
    WP_CLI::runcommand('language core install es_ES --activate --url=' . escapeshellarg(home_url()), ['return' => 'all']);

    $plugin_languages = json_decode(
        WP_CLI::runcommand('language plugin list woocommerce --format=json --url=' . escapeshellarg(home_url()), ['return' => 'stdout']),
        true
    );
    $woocommerce_spanish_installed = false;

    foreach ((array) $plugin_languages as $plugin_language) {
        if ('es_ES' === ($plugin_language['language'] ?? '') && in_array($plugin_language['status'] ?? '', ['active', 'installed'], true)) {
            $woocommerce_spanish_installed = true;
            break;
        }
    }

    if (! $woocommerce_spanish_installed) {
        WP_CLI::runcommand('language plugin install woocommerce es_ES --url=' . escapeshellarg(home_url()), ['return' => 'all']);
    }

    update_option('WPLANG', 'es_ES');
}

$page_titles = [
    'woocommerce_shop_page_id'     => 'Tienda',
    'woocommerce_cart_page_id'     => 'Carrito',
    'woocommerce_checkout_page_id' => 'Finalizar compra',
    'woocommerce_myaccount_page_id'=> 'Mi cuenta',
];

foreach ($page_titles as $option => $title) {
    $page_id = absint(get_option($option));
    if ($page_id > 0) {
        wp_update_post([
            'ID'         => $page_id,
            'post_title' => $title,
        ]);
    }
}

$sample_page = get_page_by_path('sample-page');
if ($sample_page instanceof WP_Post && 'publish' === $sample_page->post_status) {
    wp_update_post([
        'ID'          => $sample_page->ID,
        'post_status' => 'draft',
    ]);
}

// BACS is deliberately a manual, non-live payment method for local checkout tests.
update_option('woocommerce_bacs_settings', [
    'enabled' => 'yes',
    'title' => 'Transferencia de prueba',
    'description' => 'Método ficticio para validar pedidos en el entorno local.',
    'instructions' => 'No realizar pagos. Este pedido pertenece únicamente al entorno de prueba.',
    'account_details' => [],
]);

WP_CLI::success('Local WooCommerce defaults configured: COP, Colombia, guest checkout and test transfer.');
