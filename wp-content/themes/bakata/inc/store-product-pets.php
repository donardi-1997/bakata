<?php
/** Landing for the existing heated seat pad, presented for supervised pet use. */

defined('ABSPATH') || exit;

add_action('wp', static function (): void {
    if (!function_exists('is_product') || !is_product()) {
        return;
    }
    $post = get_queried_object();
    if (!$post instanceof WP_Post || $post->post_name !== 'cojin-para-asiento-con-calefaccion'
        || $post->post_password !== '' || $post->post_status !== 'publish') {
        return;
    }

    remove_action('woocommerce_before_single_product_summary', 'woocommerce_show_product_images', 20);
    remove_action('woocommerce_single_product_summary', 'woocommerce_template_single_title', 5);
    remove_action('woocommerce_single_product_summary', 'woocommerce_template_single_excerpt', 20);
    remove_action('woocommerce_single_product_summary', 'woocommerce_template_single_meta', 40);
    remove_action('woocommerce_after_single_product_summary', 'woocommerce_output_product_data_tabs', 10);
    add_action('woocommerce_before_single_product_summary', 'bakata_pet_pad_intro', 15);
    add_action('woocommerce_before_single_product_summary', 'bakata_pet_pad_gallery', 20);
    add_action('woocommerce_single_product_summary', 'bakata_pet_pad_facts', 7);
    add_action('woocommerce_after_single_product_summary', 'bakata_pet_pad_details', 10);
    add_action('wp_enqueue_scripts', static function (): void {
        $file = 'assets/css/product-pets.css';
        wp_enqueue_style('bakata-product-pets', get_theme_file_uri($file), ['bakata-product'], (string) filemtime(get_theme_file_path($file)));
    });
});

function bakata_pet_pad_intro(): void
{
    ?>
    <div class="bk-pet-intro">
        <p class="bk-story__kicker">Cojín térmico USB para mascotas</p>
        <h1 class="product_title entry-title">Un rincón calientico para tu gato o tu perro</h1>
        <p class="bk-story__lead">Pon el cojín donde le gusta acompañarte. Elige entre cinco niveles de calor y quédate cerca mientras lo usa.</p>
    </div>
    <?php
}

function bakata_pet_pad_gallery(): void
{
    global $product;
    if (!$product instanceof WC_Product) {
        return;
    }
    // Allow only the approved shots from this product's WordPress media. Do not fall back to its featured image.
    $cat = bakata_story_find_image($product, 'Gato-atigrado-en-manta-termica-уют-3');
    $dog = bakata_story_find_image($product, 'Refugio-acogedor-para-perro-en-la-nieve-2');
    $views = [
        'cat' => [$cat, 'El gato', 'Gato despierto sobre el cojín negro', 'Así se ve el cojín con un gato.'],
        'dog' => [$dog, 'El perro', 'Perro despierto sobre el cojín negro', 'Imagen de presentación con un perro.'],
        'control' => [$cat, 'El control', 'Detalle del acolchado y el botón de encendido', 'Acercamiento al botón de encendido del cojín.'],
    ];
    $images = [];
    foreach ($views as $key => [$id, $label, $alt, $caption]) {
        $photo = $id ? wp_get_attachment_image($id, 'woocommerce_single', false, ['alt' => $alt]) : '';
        if ($photo !== '') {
            $images[$key] = [$id, $label, $caption, $photo];
        }
    }
    if ($images === []) {
        echo '<p class="bk-pet-gallery">Fotos del cojín no disponibles.</p>';
        return;
    }
    $first = array_key_first($images);
    ?>
    <fieldset class="bk-pet-gallery" aria-label="Fotos del cojín">
        <?php foreach ($images as $key => [$id, $label, $caption, $photo]) : ?>
            <input type="radio" class="bk-pet-choice bk-pet-choice--<?php echo esc_attr($key); ?>"
                id="bk-pet-<?php echo esc_attr($key); ?>" name="bk-pet-photo" aria-label="<?php echo esc_attr($label); ?>" <?php checked($key, $first); ?>>
        <?php endforeach; ?>
        <?php foreach ($images as $key => [$id, $label, $caption, $photo]) : ?>
            <figure class="bk-pet-photo bk-pet-photo--<?php echo esc_attr($key); ?>">
                <div class="bk-pet-crop"><?php echo $photo; // Escaped markup from WordPress. ?></div>
                <figcaption><?php echo esc_html($caption); ?></figcaption>
            </figure>
        <?php endforeach; ?>
        <?php foreach ($images as $key => [$id, $label]) : ?>
            <label class="bk-pet-thumb bk-pet-thumb--<?php echo esc_attr($key); ?>" for="bk-pet-<?php echo esc_attr($key); ?>">
                <span class="bk-pet-crop" aria-hidden="true"><?php echo wp_get_attachment_image($id, 'thumbnail', false, ['alt' => '']); ?></span>
                <?php echo esc_html($label); ?>
            </label>
        <?php endforeach; ?>
    </fieldset>
    <?php
}

function bakata_pet_pad_facts(): void
{
    global $product;
    ?>
    <div class="bk-pet-facts">
        <dl>
            <div><dt>Calor</dt><dd>5 niveles</dd></div>
            <div><dt>Tamaño</dt><dd>44 × 38,5 cm</dd></div>
            <div><dt>Alimentación</dt><dd>USB, cable de aprox. 150 cm</dd></div>
            <div><dt>Color</dt><dd>Negro</dd></div>
        </dl>
        <?php if ($product instanceof WC_Product && $product->get_price() === '') : ?>
            <p class="bk-pet-status"><strong>Precio y disponibilidad por confirmar</strong></p>
        <?php endif; ?>
        <div class="bk-pet-actions">
            <a class="bk-pet-button" href="#medidas">Revisar si le queda</a>
            <a class="bk-pet-button bk-pet-button--secondary" href="#uso">Cómo usarlo</a>
        </div>
        <p class="bk-pet-care">Con la calefacción encendida, supervisa siempre a tu mascota y sigue las instrucciones del fabricante.</p>
    </div>
    <?php
}

function bakata_pet_pad_details(): void
{
    ?>
    <div class="bk-story bk-pet-details">
        <section class="bk-story__split bk-pet-band" id="medidas" aria-labelledby="bk-pet-size">
            <div class="bk-story__text">
                <h2 id="bk-pet-size">Mide a tu mascota antes de elegir</h2>
                <p>El cojín mide <strong>44 × 38,5 cm</strong>. Mide el espacio que ocupa tu mascota cuando se echa y compáralo con estas medidas.</p>
            </div>
            <svg class="bk-pet-size" viewBox="0 0 480 440" role="img" aria-label="Cojín de 44 centímetros por 38,5 centímetros">
                <rect x="32" y="18" width="352" height="308" rx="16" class="bk-pet-size__pad" />
                <path d="M32 353h352M32 346v14m352-14v14M407 18v308m-7-308h14m-14 308h14" fill="none" stroke="currentColor" />
                <text x="208" y="388" text-anchor="middle">44 cm</text>
                <text x="436" y="172" text-anchor="middle" transform="rotate(90 436 172)">38,5 cm</text>
            </svg>
        </section>
        <section class="bk-pet-band" id="uso" aria-labelledby="bk-pet-use">
            <h2 id="bk-pet-use">Cómo usarlo con tu mascota</h2>
            <ol class="bk-pet-steps">
                <li><strong>Elige un lugar plano</strong> Coloca el cojín donde puedas estar pendiente y tu mascota pueda bajarse sola.</li>
                <li><strong>Conéctalo por USB</strong> Sigue las instrucciones del fabricante al elegir el nivel de calor. Mantén el cable fuera de su alcance.</li>
                <li><strong>Supervisa mientras esté encendido</strong> Apágalo y desconéctalo al terminar. No lo dejes encendido sin supervisión ni dentro de un guacal.</li>
            </ol>
        </section>
        <section class="bk-story__split bk-pet-band" aria-labelledby="bk-pet-box">
            <div class="bk-story__text">
                <h2 id="bk-pet-box">Qué viene en la caja</h2>
                <ul><li>1 cojín térmico negro</li><li>1 cable de alimentación USB de aprox. 150 cm</li></ul>
            </div>
            <div class="bk-pet-faq">
                <h2>Preguntas frecuentes</h2>
                <details><summary>¿Sirve para gatos y perros?</summary><p>Sí, con supervisión y siguiendo las instrucciones del fabricante. Compara las medidas con el espacio que ocupa tu mascota.</p></details>
                <details><summary>¿Puedo dejarlo encendido toda la noche?</summary><p>No lo dejes encendido sin supervisión. Apágalo y desconéctalo al terminar de usarlo.</p></details>
            </div>
        </section>
    </div>
    <?php
}
