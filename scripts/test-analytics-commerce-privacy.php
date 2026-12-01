<?php
declare(strict_types=1);

function add_action(string $hook, callable $callback, int $priority = 10, int $args = 1): void {}
function current_user_can(string $capability): bool { return false; }
function wp_unslash(mixed $value): mixed { return $value; }
function wp_json_encode(mixed $value, int $flags = 0): string|false { return json_encode($value, $flags); }
function esc_attr(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_html(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_js(string $value): string { return addslashes($value); }
function get_option(string $key, mixed $default = false): mixed { return ['bakata_analytics_settings'=>['enabled'=>true,'ga4_measurement_id'=>'','gtm_container_id'=>'','clarity_project_id'=>'','meta_pixel_id'=>'','capi_enabled'=>false,'sync_enabled'=>false]][$key] ?? $default; }
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Consent.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Providers.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Store.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/WooTracker.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Runtime.php';
function cp(bool $ok, string $label): void { if (!$ok) throw new RuntimeException($label); }

$_COOKIE = [];
ob_start(); \Bakata\Core\Analytics\Runtime::render(); $denied = (string)ob_get_clean();
cp(!str_contains($denied, 'data-bakata-provider'), 'providers disabled without consent');
cp(!str_contains($denied, 'event_source'), 'events disabled without consent');
$_COOKIE['bakata_consent'] = json_encode(['analytics'=>true,'advertising'=>false,'clarity'=>false]);
$_SERVER['REQUEST_URI'] = '/product/demo/';
ob_start(); \Bakata\Core\Analytics\Runtime::render(); $granted = (string)ob_get_clean();
cp(str_contains($granted, 'event_source'), 'capture only after consent');
cp(!str_contains($granted, 'https://connect.facebook.net'), 'advertising provider denied independently');
echo "Analytics commerce privacy: OK\n";
