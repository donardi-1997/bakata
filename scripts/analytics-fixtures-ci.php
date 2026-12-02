<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)) {
    throw new RuntimeException('Refusing analytics fixtures outside disposable CI.');
}
update_option('bakata_analytics_settings', [
    'enabled' => true,
    'ga4_measurement_id' => 'G-BAKATA-CI',
    'gtm_container_id' => 'GTM-BAKATA-CI',
    'clarity_project_id' => 'clarity-bakata-ci',
    'meta_pixel_id' => '1234567890',
    'capi_enabled' => false,
    'sync_enabled' => false,
]);
echo "Analytics CI fixture configured\n";
