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

// BACS is deliberately a manual, non-live payment method for local checkout tests.
update_option('woocommerce_bacs_settings', [
    'enabled' => 'yes',
    'title' => 'Transferencia de prueba',
    'description' => 'Método ficticio para validar pedidos en el entorno local.',
    'instructions' => 'No realizar pagos. Este pedido pertenece únicamente al entorno de prueba.',
    'account_details' => [],
]);

WP_CLI::success('Local WooCommerce defaults configured: COP, Colombia, guest checkout and test transfer.');
