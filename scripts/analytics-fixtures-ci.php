<?php
if (getenv('BAKATA_CI_FIXTURES') !== '1') {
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
