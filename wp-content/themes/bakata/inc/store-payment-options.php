<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

/**
 * Product page: the two payment options and their prices. The rule lives in Bakatá Core
 * (Payments\PrepaidPrice); this file only shows it. Prices printed here are information:
 * the amount charged is always decided by the server from the payment method really used.
 */

/** @return array{offer: array, options: list<string>}|null Offer plus the kinds the store really has enabled. */
function bakata_payment_options(\WC_Product $product): ?array
{
    if (!class_exists('\\Bakata\\Core\\Payments\\PrepaidPrice') || !$product->is_type('simple') || !function_exists('WC') || !WC()->payment_gateways()) {
        return null;
    }
    $offer = \Bakata\Core\Payments\PrepaidPrice::offer(
        \Bakata\Core\Payments\PrepaidPrice::pesos($product->get_price()),
        \Bakata\Core\Payments\PrepaidPrice::stored($product->get_meta(\Bakata\Core\Payments\PrepaidPrice::META, true))
    );
    if (!$offer) {
        return null;
    }
    // An option without an enabled gateway is removed, not hidden.
    $options = [];
    foreach (['prepaid', 'cod'] as $kind) {
        if (\Bakata\Core\Payments\PrepaidPriceCart::gatewayForKind($kind) !== null) {
            $options[] = $kind;
        }
    }
    return $options ? ['offer' => $offer, 'options' => $options] : null;
}

add_action('woocommerce_before_add_to_cart_button', static function (): void {
    global $product;
    if (!function_exists('is_product') || !is_product() || !$product instanceof \WC_Product) {
        return;
    }
    $data = bakata_payment_options($product);
    if (!$data) {
        return;
    }
    $offer = $data['offer'];
    $format = static fn(int $amount): string => \Bakata\Core\Payments\PrepaidPrice::formatCop($amount);
    $rows = [
        'prepaid' => [
            'name' => __('Pago anticipado', 'bakata'),
            'price' => $offer['prepaid'],
            'note' => __('Tarjeta, PSE o saldo en Mercado Pago', 'bakata'),
        ],
        'cod' => [
            'name' => __('Pago contra entrega', 'bakata'),
            'price' => $offer['cod'],
            'note' => __('Pagas al recibir', 'bakata'),
        ],
    ];
    $single = count($data['options']) === 1;
    ?>
    <fieldset class="bk-pay" data-bk-pay>
      <legend><?php esc_html_e('Elige cómo pagar', 'bakata'); ?></legend>
      <?php foreach ($data['options'] as $index => $kind) : $row = $rows[$kind]; ?>
        <label class="bk-pay__option">
          <?php if ($single) : ?>
            <input type="hidden" name="bakata_pay_pref" value="<?php echo esc_attr($kind); ?>" data-bk-label="<?php echo esc_attr($format($row['price'])); ?>">
          <?php else : ?>
            <input type="radio" name="bakata_pay_pref" value="<?php echo esc_attr($kind); ?>" data-bk-label="<?php echo esc_attr($format($row['price'])); ?>"<?php checked($index, 0); ?>>
          <?php endif; ?>
          <span class="bk-pay__name">
            <?php echo esc_html($row['name']); ?>
            <?php if ($kind === 'prepaid') : ?>
              <span class="bk-pay__tag"><?php echo esc_html(sprintf(__('Ahorras %s', 'bakata'), $format($offer['saving']))); ?></span>
            <?php endif; ?>
          </span>
          <span class="bk-pay__price"><?php echo esc_html($format($row['price'])); ?></span>
          <span class="bk-pay__note"><?php echo esc_html($row['note']); ?></span>
        </label>
      <?php endforeach; ?>
      <p class="bk-pay__included"><?php esc_html_e('Envío incluido.', 'bakata'); ?></p>
    </fieldset>
    <?php
}, 5);

/**
 * The choice travels with the add-to-cart POST as a preference only. It preselects the
 * payment method at checkout; the price still comes from the method really used.
 */
add_action('woocommerce_add_to_cart', static function (): void {
    if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' || !isset($_POST['bakata_pay_pref']) || !is_string($_POST['bakata_pay_pref'])
        || !class_exists('\\Bakata\\Core\\Payments\\PrepaidPriceCart') || !function_exists('WC') || !WC()->session) {
        return;
    }
    // phpcs:ignore WordPress.Security.NonceVerification.Missing -- a preselection, never a price.
    $kind = sanitize_key(wp_unslash($_POST['bakata_pay_pref']));
    if (!in_array($kind, ['prepaid', 'cod'], true)) {
        return;
    }
    // Only a method checkout really offers is preselected; otherwise checkout keeps its own default.
    $gateway = \Bakata\Core\Payments\PrepaidPriceCart::availableGatewayForKind($kind);
    if ($gateway !== null) {
        WC()->session->set('chosen_payment_method', $gateway);
    }
});

add_action('wp_enqueue_scripts', static function (): void {
    if (!function_exists('is_product') || !is_product()) {
        return;
    }
    $relative = 'assets/js/payment-options.js';
    $path = get_theme_file_path($relative);
    if (is_file($path)) {
        wp_enqueue_script('bakata-payment-options', get_theme_file_uri($relative), [], (string) filemtime($path), ['in_footer' => true, 'strategy' => 'defer']);
    }
});
