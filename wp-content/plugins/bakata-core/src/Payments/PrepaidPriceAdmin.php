<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

/** Optional prepaid price next to the regular price in the simple-product editor. */
final class PrepaidPriceAdmin
{
    private const NONCE_FIELD = 'bakata_prepaid_price_nonce';
    private const NONCE_ACTION = 'bakata_prepaid_price_save';

    public static function register(): void
    {
        add_action('woocommerce_product_options_pricing', [self::class, 'renderField']);
        add_action('woocommerce_admin_process_product_object', [self::class, 'save']);
        add_action('admin_enqueue_scripts', [self::class, 'enqueue']);
    }

    public static function renderField(): void
    {
        global $post;
        if (!\function_exists('woocommerce_wp_text_input')) {
            return;
        }
        $product = $post ? wc_get_product($post->ID) : null;
        $stored = $product instanceof \WC_Product ? PrepaidPrice::stored($product->get_meta(PrepaidPrice::META, true)) : null;
        echo '<div class="options_group show_if_simple">';
        wp_nonce_field(self::NONCE_ACTION, self::NONCE_FIELD);
        woocommerce_wp_text_input([
            'id' => PrepaidPrice::META,
            'label' => esc_html__('Precio de pago anticipado (COP)', 'bakata-core'),
            'description' => esc_html__('Opcional. Pesos enteros, menor que el precio actual. El precio normal de WooCommerce es el de pago contra entrega.', 'bakata-core'),
            'desc_tip' => false,
            'value' => $stored === null ? '' : (string) $stored,
            'type' => 'text',
            'custom_attributes' => ['inputmode' => 'numeric', 'autocomplete' => 'off'],
        ]);
        echo '</div>';
    }

    /** Runs before WooCommerce saves the product; a refused value keeps the former one. */
    public static function save(\WC_Product $product): void
    {
        if (!isset($_POST[self::NONCE_FIELD]) || !\is_string($_POST[self::NONCE_FIELD])
            || !wp_verify_nonce(sanitize_text_field(wp_unslash($_POST[self::NONCE_FIELD])), self::NONCE_ACTION)) {
            return;
        }
        if (!$product->is_type('simple') || !current_user_can('edit_product', $product->get_id())
            || !isset($_POST[PrepaidPrice::META]) || !\is_string($_POST[PrepaidPrice::META])) {
            return;
        }
        $raw = sanitize_text_field(wp_unslash($_POST[PrepaidPrice::META]));
        $active = PrepaidPrice::pesos($product->is_on_sale('edit') ? $product->get_sale_price('edit') : $product->get_regular_price('edit'));
        $result = PrepaidPrice::validate($raw, $active);
        if ($result['status'] === 'error') {
            \WC_Admin_Meta_Boxes::add_error($result['message']);
            return;
        }
        if ($result['status'] === 'clear') {
            $product->delete_meta_data(PrepaidPrice::META);
            return;
        }
        $product->update_meta_data(PrepaidPrice::META, (string) $result['price']);
    }

    public static function enqueue(string $hook): void
    {
        if (!\in_array($hook, ['post.php', 'post-new.php'], true)) {
            return;
        }
        $screen = \function_exists('get_current_screen') ? get_current_screen() : null;
        if (!$screen || $screen->post_type !== 'product') {
            return;
        }
        $path = \dirname(__DIR__, 2) . '/assets/js/prepaid-price.js';
        wp_enqueue_script('bakata-prepaid-price', plugins_url('assets/js/prepaid-price.js', \dirname(__DIR__, 2) . '/bakata-core.php'), [], (string) (filemtime($path) ?: '1'), true);
    }
}
