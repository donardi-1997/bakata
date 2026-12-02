<?php
// Executed only by the isolated BTH runner, never loaded by the store.
if (getenv('BTH_FIXTURE') !== '1' || !defined('WP_CLI') || !WP_CLI) {
    throw new RuntimeException('BTH fixture only');
}
$expected = getenv('BTH_EXPECTED_MARKER');
if (!is_string($expected) || !preg_match('/^bth-[0-9]+-[0-9]+-(base|a|b)$/D', $expected)) {
    throw new RuntimeException('Invalid synthetic marker');
}
if (get_option('bth_fixture_marker') !== $expected
    || get_option('woocommerce_currency') !== 'COP'
    || wc_get_orders(['limit' => 1, 'return' => 'ids'])
    || !is_wp_error(wp_remote_get('https://bth.invalid/'))
    || wp_remote_get('https://bth.invalid/')->get_error_code() !== 'bth_offline'
    || wp_mail('bth@example.test', 'synthetic', 'synthetic') !== false
    || in_array('wc-dropi-integration/wc-dropi-integration.php', (array) get_option('active_plugins'), true)) {
    throw new RuntimeException('BTH clone isolation assertion failed');
}
echo "BTH synthetic clone verified\n";
