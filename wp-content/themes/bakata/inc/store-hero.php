<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

/** Product permalink by slug, or the fallback URL while the product is missing, unpublished, hidden or protected. */
function bakata_hero_product_url(string $slug, string $fallback): string {
    $post = post_type_exists('product') ? get_page_by_path($slug, OBJECT, 'product') : null;
    if ($post instanceof WP_Post && $post->post_type === 'product'
        && function_exists('wc_get_product') && bakata_is_home_product(wc_get_product($post->ID))) {
        $url = get_permalink($post);
        if (is_string($url) && $url !== '') {
            return $url;
        }
    }
    return $fallback;
}

/**
 * Scene files on disk for a slide, as variant => [url, width, height]. Dropping a new file in is enough.
 * "full" fills the frame at every size; "right" puts the portrait beside the copy on wide screens.
 * Files are hero-{name}-{variant}.webp, made by scripts/prepare-home-hero-image.py.
 */
function bakata_hero_scene(string $image, string $layout): array {
    $sizes = ['desktop' => [1600, 901], 'laptop' => [1290, 879], 'tablet' => [968, 1136], 'mobile' => [652, 1804], 'portrait' => [900, 1125]];
    $scene = [];
    foreach ($layout === 'right' ? ['portrait', 'tablet', 'mobile'] : ['desktop', 'laptop', 'tablet', 'mobile'] as $variant) {
        $file = 'assets/images/home/' . basename($image, '.svg') . '-' . $variant . '.webp';
        if (is_file(get_theme_file_path($file))) {
            $scene[$variant] = [get_theme_file_uri($file), $sizes[$variant][0], $sizes[$variant][1]];
        }
    }
    return $scene;
}

/**
 * Homepage hero: a three-slide curated carousel. Without JavaScript the track is a native
 * scroll-snap container; assets/js/home-hero.js only adds controls and autoplay.
 */
function bakata_render_store_hero(): string {
    $shop_url = '';
    if (function_exists('wc_get_page_id') && function_exists('wc_get_page_permalink') && wc_get_page_id('shop') > 0) {
        $shop_url = wc_get_page_permalink('shop');
    } elseif (post_type_exists('product')) {
        $shop_url = get_post_type_archive_link('product') ?: '';
    }

    // Curated slides. Copy only states what the supplier data sheet says; nothing unmeasured
    // (battery life, heated water, noise level, health benefits). Slugs are the published
    // product slugs; a slide falls back to the shop until its product is published.
    $slides = apply_filters('bakata_home_hero_slides', [
        [
            'eyebrow' => __('Hidratación · Mascotas', 'bakata'),
            'title' => __('El agua de tu gato, siempre fresca.', 'bakata'),
            'lead' => __('Fuente automática transparente, de diseño redondo y con el nivel del agua a la vista. Funciona con un adaptador de 5 V o un power bank.', 'bakata'),
            'cta' => __('Ver la fuente', 'bakata'),
            'more' => __('Más para mascotas', 'bakata'),
            'slug' => 'fuente-de-agua-para-mascotas',
            'image' => 'hero-fuente.svg',
            'alt' => __('Fuente de agua transparente sobre una mesa de madera junto a una ventana', 'bakata'),
            'layout' => 'full',
        ],
        [
            'eyebrow' => __('Exteriores · Camping', 'bakata'),
            'title' => __('Tu ducha, donde quieras.', 'bakata'),
            'lead' => __('Regadera portátil recargable con bomba, manguera y accesorios. Para camping, viajes, la finca, o para lavar la bici, el carro o la mascota después del paseo.', 'bakata'),
            'cta' => __('Ver la regadera', 'bakata'),
            'more' => __('Más para exteriores', 'bakata'),
            'slug' => 'regadera-portatil-recargable',
            'image' => 'hero-regadera.svg',
            'alt' => __('Regadera portátil con bomba y manguera sobre una mesa, junto a un carro en una finca', 'bakata'),
            'layout' => 'full',
        ],
        [
            'eyebrow' => __('Hogar · Carro', 'bakata'),
            'title' => __('Mañanas frías, asiento tibio.', 'bakata'),
            'lead' => __('Cojín térmico USB solo para el asiento (no incluye espaldar), con 5 niveles de calor. Mide 44 × 38,5 cm y tiene base antideslizante.', 'bakata'),
            'cta' => __('Ver el cojín', 'bakata'),
            'more' => __('Más para el hogar', 'bakata'),
            'slug' => 'cojin-para-asiento-con-calefaccion',
            'image' => 'hero-cojin.svg',
            'alt' => __('Cojín térmico USB para el asiento de un carro, con su cable (sin espaldar)', 'bakata'),
            'layout' => 'right',
        ],
    ]);
    $total = count($slides);
    $title_id = wp_unique_id('bk-hero-title-');
    ob_start();
    ?>
    <section class="bk-hero" aria-labelledby="<?php echo esc_attr($title_id); ?>">
      <h1 id="<?php echo esc_attr($title_id); ?>" class="bk-heading bk-h1 bk-hero__title"><?php esc_html_e('Pequeños cambios. Grandes días.', 'bakata'); ?></h1>
      <div class="bk-hero__frame" role="region" aria-roledescription="<?php esc_attr_e('carrusel', 'bakata'); ?>" aria-label="<?php esc_attr_e('Productos destacados', 'bakata'); ?>" data-bk-hero>
        <div class="bk-hero__track" tabindex="0" aria-label="<?php esc_attr_e('Diapositivas, desplazable', 'bakata'); ?>">
          <?php foreach ($slides as $index => $slide) :
              $first = $index === 0;
              $scene = bakata_hero_scene($slide['image'], $slide['layout'] ?? 'full');
              $base = $scene ? reset($scene) : null;
              $classes = 'bk-hero__slide';
              if ($base) {
                  $classes .= ' bk-hero__slide--scene';
                  $classes .= ($slide['layout'] ?? '') === 'right' ? ' bk-hero__slide--right' : '';
                  $classes .= isset($scene['mobile']) ? '' : ' bk-hero__slide--stacked';
              }
              $product_url = bakata_hero_product_url($slide['slug'], $shop_url);
              ?>
            <article class="<?php echo esc_attr($classes); ?>" role="group" aria-roledescription="<?php esc_attr_e('diapositiva', 'bakata'); ?>" aria-label="<?php echo esc_attr(sprintf(__('%1$d de %2$d', 'bakata'), $index + 1, $total)); ?>">
              <div class="bk-hero__content">
                <p class="bk-hero__eyebrow"><?php echo esc_html($slide['eyebrow']); ?></p>
                <h2 class="bk-heading bk-hero__slide-title"><?php echo esc_html($slide['title']); ?></h2>
                <p class="bk-hero__lead"><?php echo esc_html($slide['lead']); ?></p>
                <?php if ($product_url !== '') : ?>
                  <div class="bk-hero__actions">
                    <a class="<?php echo $first ? 'bk-button bk-hero__cta' : 'bk-button bk-hero__action'; ?>" href="<?php echo esc_url($product_url); ?>"><?php echo esc_html($slide['cta']); ?>
                      <svg class="bk-icon" aria-hidden="true" focusable="false"><use href="<?php echo esc_url(get_theme_file_uri('assets/icons/sprite.svg') . '#arrow'); ?>"></use></svg>
                    </a>
                    <?php if ($shop_url !== '') : ?><a class="bk-button bk-hero__more" href="<?php echo esc_url($shop_url); ?>"><?php echo esc_html($slide['more']); ?></a><?php endif; ?>
                  </div>
                <?php endif; ?>
              </div>
              <div class="bk-hero__media">
                <?php if ($base) : ?>
                  <picture>
                    <?php foreach (['mobile' => '(max-width: 37.5em)', 'tablet' => '(min-width: 37.51em) and (max-width: 56.25em)', 'laptop' => '(min-width: 56.26em) and (max-width: 74.99em)'] as $variant => $media) :
                        if (!isset($scene[$variant])) { continue; } ?>
                      <source media="<?php echo esc_attr($media); ?>" srcset="<?php echo esc_url($scene[$variant][0]); ?>" width="<?php echo (int) $scene[$variant][1]; ?>" height="<?php echo (int) $scene[$variant][2]; ?>">
                    <?php endforeach; ?>
                    <img src="<?php echo esc_url($base[0]); ?>" width="<?php echo (int) $base[1]; ?>" height="<?php echo (int) $base[2]; ?>" alt="<?php echo esc_attr($slide['alt']); ?>"<?php echo $first ? ' loading="eager" fetchpriority="high"' : ' loading="lazy"'; ?> decoding="async">
                  </picture>
                <?php else : ?>
                  <img src="<?php echo esc_url(get_theme_file_uri('assets/images/home/' . $slide['image'])); ?>" width="380" height="380" alt="<?php echo esc_attr($slide['alt']); ?>"<?php echo $first ? ' loading="eager" fetchpriority="high"' : ' loading="lazy"'; ?> decoding="async">
                <?php endif; ?>
              </div>
            </article>
          <?php endforeach; ?>
        </div>
      </div>
    </section>
    <?php
    return (string) ob_get_clean();
}

add_shortcode('bakata_hero', 'bakata_render_store_hero');

/** Closing landing CTA uses the same configured catalog destination. */
add_shortcode('bakata_landing_cta', static function (): string {
    $url = function_exists('bakata_catalog_shop_url') ? bakata_catalog_shop_url() : '';
    if (!$url) {
        return '';
    }
    return sprintf('<a class="bk-button" href="%s">%s</a>', esc_url($url), esc_html__('Explorar la colección', 'bakata'));
});
