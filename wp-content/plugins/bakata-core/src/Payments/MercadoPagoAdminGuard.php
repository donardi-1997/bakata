<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

/**
 * Defensive guard for Mercado Pago admin screens.
 *
 * The upstream admin script dereferences #mp-pagination, #selectAllCheckbox and
 * #downloadSelected unconditionally, but its support modal omits them when the
 * log list is empty or unreadable. This prints a tiny same-page shim before
 * DOMContentLoaded so the screen stays usable. It reads no credentials, makes
 * no network requests and changes no Mercado Pago data.
 */
final class MercadoPagoAdminGuard
{
    public static function register(): void
    {
        add_action('admin_print_footer_scripts', [self::class, 'render'], 5);
    }

    public static function isMercadoPagoScreen(string $page, string $section): bool
    {
        return $page === 'mercadopago-settings'
            || ($page === 'wc-settings' && in_array($section, [
                'woo-mercado-pago-basic', 'woo-mercado-pago-custom',
                'woo-mercado-pago-ticket', 'woo-mercado-pago-pse',
                'woo-mercado-pago-pix', 'woo-mercado-pago-credits',
                'woo-mercado-pago-yape',
            ], true));
    }

    public static function script(): string
    {
        return <<<'JS'
(function () {
  var ensure = function (tag, id, className, parent) {
    if (document.getElementById(id)) return;
    var node = document.createElement(tag);
    node.id = id;
    node.hidden = true;
    if (tag === 'button') node.type = 'button';
    if (tag === 'input') node.type = 'checkbox';
    if (className) node.className = className;
    parent.appendChild(node);
  };
  var modal = document.getElementById('supportModal');
  if (!modal) return;
  ensure('div', 'mp-pagination', 'mp-settings-pagination', modal);
  ensure('input', 'selectAllCheckbox', '', modal);
  ensure('button', 'downloadSelected', 'mp-button mp-button-small', modal);
}());
JS;
    }

    public static function render(): void
    {
        if (!current_user_can('manage_options')) {
            return;
        }
        $page = isset($_GET['page']) && is_string($_GET['page']) ? sanitize_key(wp_unslash($_GET['page'])) : '';
        $section = isset($_GET['section']) && is_string($_GET['section'])
            ? sanitize_key(wp_unslash($_GET['section'])) : '';
        if (!self::isMercadoPagoScreen($page, $section)) {
            return;
        }
        wp_print_inline_script_tag(self::script());
    }
}
