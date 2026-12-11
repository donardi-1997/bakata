<?php
declare(strict_types=1);

$GLOBALS['bakata_hooks'] = [];
$GLOBALS['bakata_commerce_events'] = [];
function add_action(string $hook, callable $callback, int $priority = 10, int $args = 1): void { $GLOBALS['bakata_hooks'][$hook][] = [$callback, $args]; }
function do_action(string $hook, mixed ...$args): void { if ($hook === 'bakata_analytics_commerce_event') { $GLOBALS['bakata_commerce_events'][] = $args[0]; } }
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
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Event.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/WooTracker.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Runtime.php';
function cp(bool $ok, string $label): void { if (!$ok) throw new RuntimeException($label); }

\Bakata\Core\Analytics\WooTracker::register();
cp(isset($GLOBALS['bakata_hooks']['woocommerce_store_api_checkout_order_processed']), 'block checkout hook registered');
$trackedOrder = new class { public function get_id(): int { return 77; } public function get_total(): string { return '57900'; } };
\Bakata\Core\Analytics\WooTracker::placedFromStoreApi($trackedOrder);
cp(count($GLOBALS['bakata_commerce_events']) === 1, 'block checkout emits one placed event');
cp($GLOBALS['bakata_commerce_events'][0]->name === \Bakata\Core\Analytics\EventName::OrderPlaced, 'placed event name');
cp($GLOBALS['bakata_commerce_events'][0]->attributes['value_minor'] === 5790000, 'placed event total in minor units');
\Bakata\Core\Analytics\WooTracker::placed(77, null, $trackedOrder);
cp(count($GLOBALS['bakata_commerce_events']) === 1, 'both checkout hooks cannot double count');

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
