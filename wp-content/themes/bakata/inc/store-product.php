<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

/**
 * "Comprar" shares WooCommerce's form, validation and stock rules with "Agregar al carrito";
 * only the destination after a successful add differs.
 */
add_action('woocommerce_after_add_to_cart_quantity', static function (): void {
    global $product;
    if (!function_exists('is_product') || !is_product() || !$product instanceof WC_Product
        || !in_array($product->get_type(), ['simple', 'variable'], true)
        // Grouped rows fire this hook once per child product.
        || $product->get_id() !== get_queried_object_id()) {
        return;
    }
    // A variable form already names its product; a simple one only does so in the add button.
    if ($product->is_type('simple')) {
        printf('<input type="hidden" name="add-to-cart" value="%d">', $product->get_id());
    }
    // Enter uses the first submitter, without Buy intent. On variations Woo's
    // own click guard watches this class, independently of the theme scripts.
    echo $product->is_type('variable')
        ? '<button type="submit" class="single_add_to_cart_button" hidden></button>'
        : '<button type="submit" hidden></button>';
    $theme_class = function_exists('wc_wp_theme_get_element_class_name') ? (string) wc_wp_theme_get_element_class_name('button') : '';
    printf('<button type="submit" name="bakata_buy_now" value="1" class="%s">%s</button>', esc_attr(trim('single_add_to_cart_button bk-buy-now button alt ' . $theme_class)), esc_html__('Comprar', 'bakata'));
});

/** Mark native single-product forms for a safe redirect after successful POST. */
add_action('woocommerce_before_add_to_cart_button', static function (): void {
    if (function_exists('is_product') && is_product()) {
        echo '<input type="hidden" name="bakata_product_redirect" value="1">';
    }
});

add_filter('woocommerce_add_to_cart_redirect', static function ($url, $product) {
    if ($url || ($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST'
        || ($_POST['bakata_product_redirect'] ?? null) !== '1'
        || !$product instanceof WC_Product
        || !in_array($product->get_type(), ['simple', 'variable'], true)) {
        return $url;
    }
    if (($_POST['bakata_buy_now'] ?? null) === '1') {
        return wc_get_checkout_url();
    }
    // Preserve WooCommerce's configured cart redirect; otherwise return to
    // the product, using only the server-resolved product ID as destination.
    if ('yes' === get_option('woocommerce_cart_redirect_after_add')) {
        return wc_get_cart_url();
    }
    return get_permalink($product->get_id()) ?: $url;
}, 10, 2);

/** Add only approved, published service information, between the buy panel and the details. */
add_action('woocommerce_after_single_product_summary', static function (): void {
    if (!function_exists('is_product') || !is_product() || post_password_required()) {
        return;
    }
    $urls = bakata_footer_links();
    $links = [
        'shipping' => __('Información de envíos', 'bakata'),
        'returns' => __('Cambios y devoluciones', 'bakata'),
        'contact' => __('Contacto', 'bakata'),
    ];
    $links = array_filter($links, static fn(string $key): bool => !empty($urls[$key]), ARRAY_FILTER_USE_KEY);
    if (!$links) {
        return;
    }
    ?>
    <nav class="bk-product-service" aria-label="<?php esc_attr_e('Información para tu compra', 'bakata'); ?>">
      <ul>
        <?php foreach ($links as $key => $label) : ?>
          <li><a class="bk-link" href="<?php echo esc_url($urls[$key]); ?>"><?php echo esc_html($label); ?></a></li>
        <?php endforeach; ?>
      </ul>
    </nav>
    <?php
}, 5);

/** Product context uses WooCommerce state; variable availability remains native. */
add_action('woocommerce_single_product_summary', static function (): void {
    global $product;
    if (!function_exists('is_product') || !is_product() || post_password_required()
        || !$product instanceof WC_Product || 'publish' !== $product->get_status()) {
        return;
    }
    if ($product->is_type('variable')) {
        $message = __('Selecciona una opción para consultar su precio y disponibilidad.', 'bakata');
    } elseif ($product->is_type('simple') && $product->is_in_stock() && $product->is_on_backorder(1)) {
        $message = __('Disponible bajo pedido. Consulta las condiciones de entrega.', 'bakata');
    } else {
        return;
    }
    printf('<p class="bk-product-purchase-guide">%s</p>', esc_html($message));
}, 29);

/** Add real category context above the product name, without additional H1. */
add_action('woocommerce_single_product_summary', static function (): void {
    global $product;
    if (!function_exists('is_product') || !is_product() || post_password_required()
        || !$product instanceof WC_Product || 'publish' !== $product->get_status()) {
        return;
    }
    $terms = get_the_terms($product->get_id(), 'product_cat');
    if (!$terms || is_wp_error($terms)) {
        return;
    }
    foreach ($terms as $term) {
        if ((int) $term->term_id === (int) get_option('default_product_cat')) {
            continue;
        }
        $url = get_term_link($term);
        if (!is_wp_error($url)) {
            printf('<p class="bk-product-category-context"><a href="%s">%s</a></p>', esc_url($url), esc_html($term->name));
            return;
        }
    }
}, 4);

/**
 * Image viewer markup hints. WooCommerce keeps rendering the gallery (so variation
 * swaps still work); the theme adds a class, responsive sources and loading hints,
 * and assets/js/product-gallery.js builds the controls.
 */
add_filter('woocommerce_single_product_image_gallery_classes', static function ($classes) {
    $classes = is_array($classes) ? $classes : [];
    $classes[] = 'bk-gallery';
    return $classes;
});

// Every picture uses the large product size; the thumbnail size is only for the strip.
add_filter('woocommerce_gallery_image_size', static fn() => 'woocommerce_single');

add_filter('woocommerce_gallery_image_html_attachment_image_params', static function ($params, $attachment_id = 0, $size = '', $main_image = false) {
    if (!is_array($params) || !function_exists('is_product') || !is_product()) {
        return $params;
    }
    $params['sizes'] = '(min-width: 1264px) 580px, (min-width: 768px) calc(50vw - 3rem), 100vw';
    $params['loading'] = $main_image ? 'eager' : 'lazy';
    if ($main_image) {
        $params['fetchpriority'] = 'high';
    }
    return $params;
}, 10, 4);

// WooCommerce re-enables its slider, zoom and lightbox for block themes that use the
// legacy template. Turn them off before its scripts read the support flags.
add_action('wp_enqueue_scripts', static function (): void {
    if (!function_exists('is_product') || !is_product()) {
        return;
    }
    foreach (['wc-product-gallery-zoom', 'wc-product-gallery-slider', 'wc-product-gallery-lightbox'] as $feature) {
        remove_theme_support($feature);
    }
}, 1);

add_action('wp_enqueue_scripts', static function (): void {
    if (!function_exists('is_product') || !is_product()) {
        return;
    }
    $relative = 'assets/js/product-gallery.js';
    $path = get_theme_file_path($relative);
    if (is_file($path)) {
        wp_enqueue_script('bakata-product-gallery', get_theme_file_uri($relative), [], (string) filemtime($path), ['in_footer' => true, 'strategy' => 'defer']);
    }
});

/**
 * Spanish labels for the native tabs, breadcrumb and category line of the product
 * page. Scoped to this theme and to single products; a real translation wins.
 */
function bakata_product_page_labels(): array
{
    return [
        'Description' => 'Descripción',
        'Additional information' => 'Información adicional',
        'Reviews' => 'Reseñas',
        'Reviews (%d)' => 'Reseñas (%d)',
        'Home' => 'Inicio',
        'Category:' => 'Categoría:',
        'Categories:' => 'Categorías:',
        'Tag:' => 'Etiqueta:',
        'Tags:' => 'Etiquetas:',
        'SKU:' => 'Código:',
        'Add to cart' => 'Agregar al carrito',
        'Select options' => 'Elegir opciones',
        'Read more' => 'Ver más',
        // Screen readers hear these; they must start with the text of the button.
        'Add to cart: &ldquo;%s&rdquo;' => 'Agregar al carrito: &ldquo;%s&rdquo;',
        'Select options for &ldquo;%s&rdquo;' => 'Elegir opciones para &ldquo;%s&rdquo;',
        'Read more about &ldquo;%s&rdquo;' => 'Ver más sobre &ldquo;%s&rdquo;',
        'In stock' => 'Disponible',
        '%s in stock' => '%s disponibles',
        'Out of stock' => 'Agotado',
        'Related products' => 'También te puede interesar',
    ];
}

add_filter('gettext', static function ($translated, $text, $domain) {
    if ('woocommerce' !== $domain || $translated !== $text || !function_exists('is_product') || !is_product()) {
        return $translated;
    }
    return bakata_product_page_labels()[$text] ?? $translated;
}, 10, 3);

add_filter('gettext_with_context', static function ($translated, $text, $context, $domain) {
    if ('woocommerce' !== $domain || 'breadcrumb' !== $context || $translated !== $text || !function_exists('is_product') || !is_product()) {
        return $translated;
    }
    return bakata_product_page_labels()[$text] ?? $translated;
}, 10, 4);

add_filter('ngettext', static function ($translated, $single, $plural, $number, $domain) {
    if ('woocommerce' !== $domain || !function_exists('is_product') || !is_product()) {
        return $translated;
    }
    $labels = bakata_product_page_labels();
    $original = 1 === (int) $number ? $single : $plural;
    return $translated === $original ? ($labels[$original] ?? $translated) : $translated;
}, 10, 5);
