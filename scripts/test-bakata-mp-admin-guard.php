<?php
declare(strict_types=1);

function add_action(string $hook, callable $callback, int $priority = 10, int $args = 1): void
{
    $GLOBALS['guard_hooks'][$hook][] = [$callback, $priority];
}
function current_user_can(string $capability): bool { return $GLOBALS['guard_can'] ?? true; }
function sanitize_key(string $key): string { return preg_replace('/[^a-z0-9_\-]/', '', strtolower($key)); }
function wp_unslash(mixed $value): mixed { return $value; }
function wp_print_inline_script_tag(string $script): void { echo "<script>\n" . $script . "\n</script>\n"; }

require __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/MercadoPagoAdminGuard.php';

use Bakata\Core\Payments\MercadoPagoAdminGuard;

function mg(bool $ok, string $label): void
{
    if (!$ok) { throw new RuntimeException('MP admin guard: ' . $label); }
    echo "ok: $label\n";
}

\Bakata\Core\Payments\MercadoPagoAdminGuard::register();
mg(isset($GLOBALS['guard_hooks']['admin_print_footer_scripts']), 'footer hook registered');
mg(MercadoPagoAdminGuard::isMercadoPagoScreen('mercadopago-settings', ''), 'main MP page');
mg(MercadoPagoAdminGuard::isMercadoPagoScreen('wc-settings', 'woo-mercado-pago-basic'), 'gateway section');
mg(!MercadoPagoAdminGuard::isMercadoPagoScreen('edit', ''), 'unrelated page ignored');
mg(!MercadoPagoAdminGuard::isMercadoPagoScreen('other-mercado-page', ''), 'substring page rejected');
mg(!MercadoPagoAdminGuard::isMercadoPagoScreen('edit', 'woo-mercado-pago-basic'), 'gateway requires WC page');
mg(!MercadoPagoAdminGuard::isMercadoPagoScreen('wc-settings', 'woo-mercado-pago-unknown'), 'unknown gateway rejected');

$_GET = ['page' => 'mercadopago-settings'];
ob_start();
MercadoPagoAdminGuard::render();
$main = (string) ob_get_clean();
mg(str_contains($main, "id = 'mp-pagination'") || str_contains($main, "'mp-pagination'"), 'pagination guarded');
mg(str_contains($main, "'selectAllCheckbox'") && str_contains($main, "'downloadSelected'"), 'all dereferenced ids guarded');
mg(str_contains($main, 'getElementById(id)'), 'guard never duplicates existing nodes');
mg(!str_contains($main, 'http') && !str_contains($main, 'src='), 'no network or external asset');

$_GET = ['page' => 'edit'];
ob_start();
MercadoPagoAdminGuard::render();
mg(ob_get_clean() === '', 'no output outside MP screens');

$_GET = ['page' => 'mercadopago-settings'];
$GLOBALS['guard_can'] = false;
ob_start();
MercadoPagoAdminGuard::render();
mg(ob_get_clean() === '', 'capability required');
echo "MP admin guard contracts passed.\n";
