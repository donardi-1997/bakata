<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

function bakata_catalog_shop_url(): string {
    if (!function_exists('wc_get_page_permalink') || !function_exists('wc_get_page_id')) {
        return '';
    }
    return wc_get_page_id('shop') > 0
        ? wc_get_page_permalink('shop')
        : (get_post_type_archive_link('product') ?: '');
}

/** Only configured top-level product categories with products, using Woo term counts. */
function bakata_render_categories(): string {
    if (!taxonomy_exists('product_cat')) {
        return '';
    }
    $terms = get_terms([
        'taxonomy' => 'product_cat',
        'parent' => 0,
        'hide_empty' => true,
        'hierarchical' => true,
        'pad_counts' => true,
        'exclude' => [(int) get_option('default_product_cat')],
        'orderby' => 'name',
        'order' => 'ASC',
        'number' => 0,
    ]);
    if (is_wp_error($terms)) {
        $terms = [];
    }
    $priority = array_flip(['hogar-y-decoracion', 'tecnologia', 'cocina', 'belleza-y-cuidado-personal', 'mascotas', 'moda-y-accesorios', 'deportes-y-bienestar', 'automotriz', 'herramientas']);
    usort($terms, static fn ($a, $b): int => (($priority[$a->slug] ?? PHP_INT_MAX) <=> ($priority[$b->slug] ?? PHP_INT_MAX)) ?: strcasecmp($a->name, $b->name));
    $items = [];
    foreach ($terms as $term) {
        $url = get_term_link($term);
        if (!is_wp_error($url)) {
            $items[] = [$term, $url];
            if (count($items) >= 9) { break; }
        }
    }
    $title = wp_unique_id('bk-categories-title-');
    $shop = bakata_catalog_shop_url();
    ob_start();
    ?>
    <section class="bk-catalog-section bk-categories" aria-labelledby="<?php echo esc_attr($title); ?>">
      <div class="bk-section-heading">
        <h2 class="bk-heading bk-h2" id="<?php echo esc_attr($title); ?>"><?php esc_html_e('Explora por categorías', 'bakata'); ?></h2>
        <?php if ($shop && $items) : ?><a class="bk-link" href="<?php echo esc_url($shop); ?>"><?php esc_html_e('Ver tienda', 'bakata'); ?></a><?php endif; ?>
      </div>
      <?php if (!$items) : ?>
        <p class="bk-catalog-empty"><?php esc_html_e('Todavía no hay categorías disponibles.', 'bakata'); ?></p>
      <?php else : ?>
        <div class="bk-carousel" data-bk-carousel>
        <ul class="bk-category-grid bk-carousel__track" tabindex="0" aria-label="<?php esc_attr_e('Categorías, desplazable', 'bakata'); ?>">
          <?php foreach ($items as [$term, $url]) :
              $image_id = (int) get_term_meta($term->term_id, 'thumbnail_id', true);
              $image = $image_id ? wp_get_attachment_image($image_id, 'woocommerce_thumbnail', false, ['alt' => '', 'loading' => 'lazy', 'decoding' => 'async']) : '';
          ?>
            <li><a class="bk-category bk-catalog-category" href="<?php echo esc_url($url); ?>">
              <span class="bk-category-media" aria-hidden="true">
                <?php if ($image) : echo wp_kses_post($image); else : ?>
                  <svg class="bk-icon" aria-hidden="true" focusable="false"><use href="<?php echo esc_url(get_theme_file_uri('assets/icons/sprite.svg') . '#box'); ?>"></use></svg>
                <?php endif; ?>
              </span>
              <span class="bk-category-name"><?php echo esc_html($term->name); ?></span>
              <?php $description = trim(wp_strip_all_tags((string) $term->description)); ?>
              <?php if ($description !== '') : ?><span class="bk-category-desc"><?php echo esc_html(wp_html_excerpt($description, 60, '…')); ?></span><?php endif; ?>
            </a></li>
          <?php endforeach; ?>
        </ul>
        </div>
      <?php endif; ?>
    </section>
    <?php
    return (string) ob_get_clean();
}
add_shortcode('bakata_categories', 'bakata_render_categories');

/** Editorial collections are explicit WooCommerce product tags, never invented offers. */
function bakata_render_home_collections(): string {
    if (!taxonomy_exists('product_tag')) {
        return '';
    }
    $themes = [
        'hogar-en-armonia' => [__('Hogar en armonía', 'bakata'), __('Ideas para disfrutar y organizar tu espacio.', 'bakata')],
        'rutina-inteligente' => [__('Rutina inteligente', 'bakata'), __('Soluciones prácticas para cada día.', 'bakata')],
        'tiempo-para-ti' => [__('Tiempo para ti', 'bakata'), __('Encuentra pequeños momentos de bienestar.', 'bakata')],
    ];
    $terms = get_terms(['taxonomy' => 'product_tag', 'slug' => array_keys($themes), 'hide_empty' => true]);
    if (is_wp_error($terms) || !$terms) {
        return '';
    }
    $items = [];
    foreach ($terms as $term) {
        $url = get_term_link($term);
        if (!is_wp_error($url) && isset($themes[$term->slug])) {
            $items[$term->slug] = $url;
        }
    }
    if (!$items) {
        return '';
    }
    $id = wp_unique_id('bk-collections-');
    ob_start();
    ?>
    <section class="bk-catalog-section bk-collections" aria-labelledby="<?php echo esc_attr($id); ?>">
      <div class="bk-section-heading">
        <h2 class="bk-heading bk-h2" id="<?php echo esc_attr($id); ?>"><?php esc_html_e('Ideas para vivir mejor', 'bakata'); ?></h2>
      </div>
      <ul class="bk-collection-grid">
        <?php foreach ($themes as $slug => [$title, $description]) :
            if (!isset($items[$slug])) { continue; }
        ?>
          <li><a class="bk-collection-card" href="<?php echo esc_url($items[$slug]); ?>"><span class="bk-heading bk-collection-title"><?php echo esc_html($title); ?></span><span class="bk-collection-description"><?php echo esc_html($description); ?></span><span class="bk-collection-action" aria-hidden="true"><?php esc_html_e('Descubrir colección', 'bakata'); ?> &#8594;</span></a></li>
        <?php endforeach; ?>
      </ul>
    </section>
    <?php
    return (string) ob_get_clean();
}
add_shortcode('bakata_home_collections', 'bakata_render_home_collections');


/** The home links only to products a visitor can find in the catalog and open without a password. */
function bakata_is_home_product($product): bool {
    return $product instanceof WC_Product
        && 'publish' === $product->get_status()
        && in_array($product->get_catalog_visibility(), ['visible', 'catalog'], true)
        && !post_password_required($product->get_id())
        && $product->is_visible();
}

/** Bounded queries through WooCommerce, respecting publication and catalog visibility. */
function bakata_home_products(bool $featured = true, array $exclude = []): array {
    if (!function_exists('wc_get_products')) {
        return [];
    }
    $args = [
        'status' => 'publish',
        'visibility' => 'catalog',
        'limit' => 12,
        'orderby' => 'date',
        'order' => 'DESC',
        'return' => 'objects',
        'type' => ['simple', 'variable', 'grouped', 'external'],
    ];
    if ($featured) {
        $args['featured'] = true;
    }
    if ($exclude) {
        $args['exclude'] = array_map('absint', $exclude);
    }
    if ('yes' === get_option('woocommerce_hide_out_of_stock_items')) {
        $args['stock_status'] = ['instock', 'onbackorder'];
    }
    $products = array_filter(wc_get_products($args), 'bakata_is_home_product');
    return array_slice(array_values($products), 0, 8);
}

function bakata_render_featured_products(bool $recent = false): string {
    if (!function_exists('wc_get_products')) {
        return '';
    }
    $featured = bakata_home_products();
    $products = $recent ? bakata_home_products(false, array_map(static fn ($product): int => $product->get_id(), $featured)) : $featured;
    if ($recent && !$products) {
        return '';
    }
    $title = wp_unique_id('bk-featured-title-');
    $shop = bakata_catalog_shop_url();
    ob_start();
    ?>
    <section class="bk-catalog-section <?php echo $recent ? 'bk-recent' : 'bk-featured'; ?>" aria-labelledby="<?php echo esc_attr($title); ?>">
      <div class="bk-section-heading">
        <h2 class="bk-heading bk-h2" id="<?php echo esc_attr($title); ?>"><?php echo $recent ? esc_html__('Recién llegados', 'bakata') : esc_html__('Productos destacados', 'bakata'); ?></h2>
        <?php if ($shop) : ?><a class="bk-link" href="<?php echo esc_url($shop); ?>"><?php esc_html_e('Ver todos los productos', 'bakata'); ?></a><?php endif; ?>
      </div>
      <?php if (!$products) : ?>
        <p class="bk-catalog-empty"><?php esc_html_e('Estamos preparando nuestra selección destacada.', 'bakata'); ?></p>
      <?php else : ?>
        <div class="bk-carousel" data-bk-carousel>
        <ul class="bk-grid bk-product-grid bk-carousel__track" tabindex="0" aria-label="<?php esc_attr_e('Productos, desplazable', 'bakata'); ?>">
          <?php foreach ($products as $product) :
              $url = $product->get_permalink();
              $price = $product->get_price_html();
              $count = (int) $product->get_rating_count();
              $rating = (float) $product->get_average_rating();
              $can_add = $product->is_type('simple') && $product->is_purchasable() && $product->is_in_stock()
                  && function_exists('wc_get_page_id') && wc_get_page_id('cart') > 0;
          ?>
            <li class="bk-card bk-product-card" data-product-id="<?php echo esc_attr((string) $product->get_id()); ?>">
              <a class="bk-product-media-link" href="<?php echo esc_url($url); ?>" aria-label="<?php echo esc_attr(sprintf(__('Ver %s', 'bakata'), $product->get_name())); ?>">
                <?php echo wp_kses_post($product->get_image('woocommerce_thumbnail', ['class' => 'bk-card__media', 'alt' => '', 'loading' => 'lazy', 'decoding' => 'async'])); ?>
              </a>
              <div class="bk-card__body">
                <?php if ($product->is_on_sale()) : ?><span class="bk-product-offer"><?php esc_html_e('Oferta', 'bakata'); ?></span><?php endif; ?>
                <h3 class="bk-heading bk-product-title"><a href="<?php echo esc_url($url); ?>"><?php echo esc_html($product->get_name()); ?></a></h3>
                <?php if (wc_review_ratings_enabled() && $count > 0 && $rating > 0) : ?>
                  <p class="bk-product-rating"><?php echo esc_html(sprintf(_n('%1$s/5 · %2$s valoración', '%1$s/5 · %2$s valoraciones', $count, 'bakata'), number_format_i18n($rating, 1), number_format_i18n($count))); ?></p>
                <?php endif; ?>
                <?php if ($price !== '') : ?><div class="bk-price"><?php echo wp_kses_post($price); ?></div><?php endif; ?>
                <?php if (!$product->is_in_stock()) : ?><p class="bk-product-stock"><?php esc_html_e('Agotado', 'bakata'); ?></p><?php elseif ($product->is_on_backorder(1)) : ?><p class="bk-product-stock"><?php esc_html_e('Disponible bajo pedido', 'bakata'); ?></p><?php endif; ?>
                <?php if ($can_add) : ?>
                  <form method="post" action="<?php echo esc_url(wc_get_cart_url()); ?>" class="bk-product-action">
                    <input type="hidden" name="bakata_cart_redirect" value="1">
                    <input type="hidden" name="add-to-cart" value="<?php echo esc_attr((string) $product->get_id()); ?>">
                    <button type="submit" class="bk-button" aria-label="<?php echo esc_attr(sprintf(__('Añadir al carrito: %s', 'bakata'), $product->get_name())); ?>"><?php esc_html_e('Añadir al carrito', 'bakata'); ?></button>
                  </form>
                <?php else : ?>
                  <a class="bk-button bk-button--secondary" href="<?php echo esc_url($url); ?>" aria-label="<?php echo esc_attr(sprintf(__('Ver detalles de %s', 'bakata'), $product->get_name())); ?>"><?php esc_html_e('Ver detalles', 'bakata'); ?></a>
                <?php endif; ?>
              </div>
            </li>
          <?php endforeach; ?>
        </ul>
        </div>
      <?php endif; ?>
    </section>
    <?php
    return (string) ob_get_clean();
}
add_shortcode('bakata_featured_products', static fn (): string => bakata_render_featured_products());
add_shortcode('bakata_recent_products', static fn (): string => bakata_render_featured_products(true));

/**
 * Post/Redirect/Get for the homepage's native add-to-cart form.
 * WooCommerce invokes this filter only after successful addition.
 * The marker selects presentation behavior, not authorization; the destination
 * is always the configured local cart, never a user-supplied URL.
 */
add_filter('woocommerce_add_to_cart_redirect', static function ($url, $product) {
    if (($_SERVER['REQUEST_METHOD'] ?? '') === 'POST'
        && ($_POST['bakata_cart_redirect'] ?? null) === '1'
        && function_exists('wc_get_cart_url')) {
        return wc_get_cart_url();
    }
    return $url;
}, 10, 2);
