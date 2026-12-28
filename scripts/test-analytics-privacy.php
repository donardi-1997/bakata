<?php
declare(strict_types=1);

function add_action(string $hook, callable $callback, int $priority = 10, int $args = 1): void {}
function current_user_can(string $capability): bool { return false; }
function wp_unslash(mixed $value): mixed { return $value; }
function wp_json_encode(mixed $value, int $flags = 0): string|false { return json_encode($value, $flags); }
function esc_attr(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_html(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_js(string $value): string { return addslashes($value); }
function get_option(string $key, mixed $default = false): mixed { global $test_analytics_options; return $test_analytics_options[$key] ?? ['bakata_analytics_settings'=>['enabled'=>true,'ga4_measurement_id'=>'G-TEST','gtm_container_id'=>'GTM-TEST','clarity_project_id'=>'clarity-test','meta_pixel_id'=>'meta-test','capi_enabled'=>false,'sync_enabled'=>false]][$key] ?? $default; }

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Consent.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Providers.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Store.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/WooTracker.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Runtime.php';
function privacy_check(bool $condition, string $label): void { if (!$condition) throw new RuntimeException('Analytics privacy: '.$label); }

$_COOKIE = [];
ob_start(); \Bakata\Core\Analytics\Runtime::render(); $denied = (string)ob_get_clean();
privacy_check(!str_contains($denied, 'https://'), 'no external requests before consent');
privacy_check(str_contains($denied, 'Rechazar'), 'denial control');

$_COOKIE['bakata_consent'] = json_encode(['analytics'=>true,'advertising'=>true,'clarity'=>true]);
$_SERVER['REQUEST_URI'] = '/checkout/order-received/123/';
ob_start(); \Bakata\Core\Analytics\Runtime::render(); $checkout = (string)ob_get_clean();
privacy_check(!str_contains($checkout, 'https://'), 'all external providers excluded from sensitive checkout URLs');

$_SERVER['REQUEST_URI'] = '/shop/';
ob_start(); \Bakata\Core\Analytics\Runtime::render(); $shop = (string)ob_get_clean();
privacy_check(str_contains($shop, 'googletagmanager.com/gtag/js'), 'GA4 loads after consent on nonsensitive page');
privacy_check(str_contains($shop, 'clarity.ms/tag/'), 'Clarity loads after consent on nonsensitive page');
privacy_check(str_contains($shop, 'bakata-meta-frame') && !str_contains($shop, 'connect.facebook.net'), 'Meta events go to the isolated frame after advertising consent on nonsensitive page, fbevents never in the storefront');

$test_analytics_options = ['bakata_analytics_settings'=>['enabled'=>false,'ga4_measurement_id'=>'G-TEST','gtm_container_id'=>'GTM-TEST','clarity_project_id'=>'clarity-test','meta_pixel_id'=>'meta-test','capi_enabled'=>false,'sync_enabled'=>false]];
ob_start(); \Bakata\Core\Analytics\Runtime::render(); $disabled = (string)ob_get_clean();
privacy_check(!str_contains($disabled, 'https://'), 'providers remain disabled when runtime is disabled');
echo "Analytics privacy gates: OK\n";
