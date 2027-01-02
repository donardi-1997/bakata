<?php
/** Pet landings for the heated seat pad and the electric heating blanket, both for supervised use. */

defined('ABSPATH') || exit;

add_action('wp', static function (): void {
    if (!function_exists('is_product') || !is_product()) {
        return;
    }
    $post = get_queried_object();
    if (!$post instanceof WP_Post || $post->post_password !== '' || $post->post_status !== 'publish') {
        return;
    }
    // Function prefix of each landing's intro, gallery, facts and details.
    $landing = [
        'cojin-para-asiento-con-calefaccion' => 'bakata_pet_pad',
        'manta-termica-electrica-para-mascotas' => 'bakata_pet_blanket',
    ][$post->post_name] ?? null;
    if ($landing === null) {
        return;
    }

    remove_action('woocommerce_before_single_product_summary', 'woocommerce_show_product_images', 20);
    remove_action('woocommerce_single_product_summary', 'woocommerce_template_single_title', 5);
    remove_action('woocommerce_single_product_summary', 'woocommerce_template_single_excerpt', 20);
    remove_action('woocommerce_single_product_summary', 'woocommerce_template_single_meta', 40);
    remove_action('woocommerce_after_single_product_summary', 'woocommerce_output_product_data_tabs', 10);
    add_action('woocommerce_before_single_product_summary', $landing . '_intro', 15);
    add_action('woocommerce_before_single_product_summary', $landing . '_gallery', 20);
    add_action('woocommerce_single_product_summary', $landing . '_facts', 7);
    add_action('woocommerce_after_single_product_summary', $landing . '_details', 10);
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
    bakata_pet_gallery($views, 'Fotos del cojín', 'Fotos del cojín no disponibles.');
}

/**
 * Photo picker that works without JavaScript. Missing pictures are left out.
 *
 * @param array<string, array{int, string, string, string}> $views key => [attachment ID, label, alt, caption]
 */
function bakata_pet_gallery(array $views, string $name, string $missing): void
{
    $images = [];
    foreach ($views as $key => [$id, $label, $alt, $caption]) {
        $photo = $id ? wp_get_attachment_image($id, 'woocommerce_single', false, ['alt' => $alt]) : '';
        if ($photo !== '') {
            $images[$key] = [$id, $label, $caption, $photo];
        }
    }
    if ($images === []) {
        echo '<p class="bk-pet-gallery">' . esc_html($missing) . '</p>';
        return;
    }
    $first = array_key_first($images);
    ?>
    <fieldset class="bk-pet-gallery" aria-label="<?php echo esc_attr($name); ?>">
        <?php foreach ($images as $key => [$id, $label, $caption, $photo]) : ?>
            <input type="radio" class="bk-pet-choice bk-pet-choice--<?php echo esc_attr($key); ?>"
                id="bk-pet-<?php echo esc_attr($key); ?>" name="bk-pet-photo" aria-label="<?php echo esc_attr($label); ?>" <?php checked($key, $first); ?>>
        <?php endforeach; ?>
        <?php foreach ($images as $key => [$id, $label, $caption, $photo]) : ?>
            <figure class="bk-pet-photo bk-pet-photo--<?php echo esc_attr($key); ?>">
                <div class="bk-pet-crop"><?php echo $photo; // Escaped markup from WordPress. ?></div>
                <?php if ($caption !== '') : ?><figcaption><?php echo esc_html($caption); ?></figcaption><?php endif; ?>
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

function bakata_pet_blanket_intro(): void
{
    ?>
    <div class="bk-pet-intro">
        <p class="bk-story__kicker">Manta térmica eléctrica para mascotas</p>
        <h1 class="product_title entry-title">Un rincón calientico para tu gato o tu perro</h1>
        <p class="bk-story__lead">Manta acolchada y flexible, con control externo y pantalla digital. La extiendes, la conectas y la ajustas desde el mando.</p>
    </div>
    <?php
}

function bakata_pet_blanket_gallery(): void
{
    global $product;
    if (!$product instanceof WC_Product) {
        return;
    }
    // Approved shots in display order. Exact names: a "-1" sibling is a different picture.
    $shots = [
        'm1' => ['10_43_05-1', 'La manta', 'Manta térmica gris con su control y cable', ''],
        'm2' => ['10_43_06-2', 'Con un gato', 'Gato sobre la manta térmica gris en una sala', 'Imagen de presentación'],
        'm3' => ['10_43_07-4', 'El control', 'Control con pantalla y botones junto a la manta', ''],
        'm4' => ['10_43_06-3', 'Con un perro', 'Perro sobre la manta térmica gris', 'Imagen de presentación'],
        'm5' => ['10_48_57', 'Extendida', 'Gato sobre la manta térmica extendida', 'Imagen de presentación'],
        'm6' => ['10_43_08-5', 'Enrollada', 'Manta térmica enrollada junto a su control en un estante', ''],
    ];
    $views = [];
    foreach ($shots as $key => [$shot, $label, $alt, $caption]) {
        $views[$key] = [bakata_story_find_image($product, 'Imagen-de-ChatGPT-2-ene-2027-' . $shot, true), $label, $alt, $caption];
    }
    bakata_pet_gallery($views, 'Fotos de la manta', 'Fotos de la manta no disponibles.');
}

function bakata_pet_blanket_facts(): void
{
    ?>
    <div class="bk-pet-facts">
        <dl>
            <div><dt>Color</dt><dd>Gris</dd></div>
            <div><dt>Alimentación</dt><dd>Conexión eléctrica con cable</dd></div>
            <div><dt>Control</dt><dd>Con pantalla y botones</dd></div>
            <div><dt>Formato</dt><dd>Enrollable</dd></div>
        </dl>
        <p class="bk-pet-care">Úsala solo mientras estés presente y sigue las instrucciones del fabricante.</p>
    </div>
    <?php
}

function bakata_pet_blanket_details(): void
{
    ?>
    <div class="bk-story bk-pet-details">
        <section class="bk-pet-band" aria-labelledby="bk-pet-use">
            <h2 id="bk-pet-use">Cómo usarla</h2>
            <ol class="bk-pet-steps">
                <li>Extiéndela sobre una superficie plana y seca.</li>
                <li>Conecta el control a la manta y después a la corriente.</li>
                <li>Enciéndela en el nivel más bajo y comprueba el calor con tu mano.</li>
                <li>Deja que tu mascota se acerque y se baje cuando quiera.</li>
                <li>Apágala y desconéctala antes de enrollarla.</li>
            </ol>
        </section>
        <section class="bk-pet-band" id="cuidado" aria-labelledby="bk-pet-safety">
            <h2 id="bk-pet-safety">Cuida a tu mascota</h2>
            <ul>
                <li>Deja el cable y el control fuera de su alcance.</li>
                <li>No la uses si muerde cables, con cachorros muy pequeños ni con mascotas que no puedan moverse.</li>
                <li>Desconéctala si se moja, si el cable está dañado o si calienta demasiado.</li>
            </ul>
        </section>
        <section class="bk-story__split bk-pet-band" aria-labelledby="bk-pet-box">
            <div class="bk-story__text">
                <h2 id="bk-pet-box">Qué viene en la caja</h2>
                <ul class="bk-pet-box"><li>Manta térmica y control con cable</li></ul>
                <h2>Envío</h2>
                <p class="bk-pet-shipping">Incluido, de 3 a 5 días hábiles.</p>
            </div>
            <div class="bk-pet-faq">
                <h2>Preguntas frecuentes</h2>
                <details><summary>¿Se enchufa?</summary><p>Sí, a una conexión eléctrica compatible.</p></details>
                <details><summary>¿Puedo dejarla encendida sin mirar?</summary><p>No. Úsala solo mientras estés presente.</p></details>
                <details><summary>¿Tiene garantía?</summary><p>Sí, 30 días.</p></details>
            </div>
        </section>
    </div>
    <?php
}
