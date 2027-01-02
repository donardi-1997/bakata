<?php
declare(strict_types=1);

defined('ABSPATH') || exit;

/**
 * Optional product story, keyed by product slug.
 *
 * A story replaces the native description tabs with ordered blocks: picture rows,
 * a facts table, questions and a closing block. Products without a story keep the
 * native tabs.
 *
 * Text values are a plain string or a list of segments. A segment is a string or
 * ['t' => text, 'pending' => true, 'else' => text]. A pending segment is never
 * printed; its optional 'else' is printed instead. Rows and blocks accept
 * 'pending' => true too. Drop the flag, one at a time, once the fact is confirmed.
 *
 * Pictures are named by file stem and looked up among the product's own
 * attachments (featured, gallery, and children). Missing picture: text stays.
 *
 * @return array<string, array<string, mixed>>
 */
function bakata_product_stories(): array
{
    return [
        'fuente-de-agua-para-mascotas' => [
            'blocks' => [
                [
                    'type' => 'row',
                    'image' => ['file' => 'Fuente-de-Agua-Transparente-en-Primer-Plano', 'alt' => 'Detalle del chorro cayendo sobre la bandeja transparente'],
                    'kicker' => 'En movimiento',
                    'title' => [['t' => 'Chorro suave o manantial', 'pending' => true, 'else' => 'Un chorro suave']],
                    'text' => [[
                        't' => 'Con el grifo, el agua cae en un chorro suave. Sin él, brota desde la bandeja. Prueba cuál prefiere tu mascota.',
                        'pending' => true,
                        'else' => 'El agua sale por el grifo, a un lado de la bandeja, en un chorro suave.',
                    ]],
                ],
                [
                    'type' => 'row',
                    'image' => ['file' => 'Perro-bebiendo-de-fuente-transparente', 'alt' => 'Perro bebiendo de la fuente en el piso de una sala'],
                    'kicker' => 'A la vista',
                    'title' => 'Sabes cuándo llenarla sin destaparla',
                    'text' => 'El tanque es transparente y tiene marcas de mínimo y máximo.',
                ],
                [
                    'type' => 'row',
                    'image' => ['file' => 'Fuente-de-agua-para-mascotas-desmontada-2', 'alt' => 'Despiece de la fuente: grifo, bandeja, soporte, filtro, canasta, bomba y tanque', 'fit' => 'contain'],
                    'kicker' => 'Por dentro',
                    'title' => 'Fácil de abrir, fácil de lavar',
                    'parts' => [
                        ['name' => 'Grifo transparente', 'text' => ['El agua cae en un chorro suave.', ['t' => 'Se quita para usarla como manantial.', 'pending' => true]]],
                        ['name' => 'Bandeja para beber', 'text' => 'Redonda y baja: se acercan desde cualquier lado.'],
                        ['name' => 'Filtro de tres capas', 'text' => 'Esponja, resina y carbón activado. Retiene pelo y restos de comida.'],
                        ['name' => 'Bomba USB de 5 V', 'text' => 'Funciona con un cargador de celular o un power bank. No trae el cargador.'],
                        ['name' => 'Tanque transparente', 'text' => 'Marcas de mínimo y máximo: ves cuándo llenar sin destaparla.'],
                    ],
                ],
                [
                    'type' => 'split',
                    'blocks' => [
                        [
                            'type' => 'facts',
                            'title' => 'Datos del producto',
                            'rows' => [
                                ['label' => 'Capacidad', 'value' => '1,5 litros', 'pending' => true],
                                ['label' => 'Medidas', 'value' => '17 × 17 × 16,5 cm', 'pending' => true],
                                ['label' => 'Material', 'value' => 'Plástico PC y PP', 'pending' => true],
                                ['label' => 'Energía', 'value' => 'USB, 5 V. Cargador no incluido'],
                                [
                                    'label' => [['t' => 'Marca y modelo', 'pending' => true, 'else' => 'Marca impresa']],
                                    'value' => ['NPET', ['t' => 'WF050', 'pending' => true]],
                                ],
                                ['label' => 'En la caja', 'value' => 'Fuente, grifo, bomba con cable USB y 1 filtro', 'pending' => true],
                            ],
                        ],
                        [
                            'type' => 'questions',
                            'title' => 'Antes de comprar',
                            'items' => [
                                ['q' => '¿Hace ruido?', 'a' => 'Tiene una bomba pequeña y se oye el agua al caer. Suena más cuando el nivel baja, así que conviene mantenerla por encima del mínimo.', 'open' => true],
                                ['q' => '¿Cómo se limpia?', 'a' => 'Lava el tanque y enjuaga el filtro cada semana. Limpia la bomba cada dos semanas: ahí se junta el pelo.'],
                                ['q' => '¿Cada cuánto cambio el filtro?', 'a' => [['t' => 'Entre 2 y 8 semanas, según cuántas mascotas la usen y qué tan sucio lo veas.', 'pending' => true, 'else' => 'Depende de cuántas mascotas la usen y de qué tan sucio lo veas.']]],
                                ['q' => '¿Mi mascota la va a usar?', 'a' => 'A muchos gatos les atrae el agua en movimiento, pero cada uno tiene su gusto. Deja su plato de siempre al lado los primeros días mientras se acostumbra.'],
                                ['q' => '¿Sirve para perros?', 'a' => 'Sí, para perros pequeños. Para uno mediano o grande el tanque queda chico.'],
                                ['q' => '¿Y si no me gusta?', 'a' => 'Tienes 5 días hábiles desde que la recibes para devolverla sin uso. El envío de vuelta va por tu cuenta y te regresamos el dinero.'],
                            ],
                        ],
                    ],
                ],
                [
                    'type' => 'closing',
                    'image' => ['file' => 'Fuente-de-Agua-Transparente-para-Gatos', 'alt' => 'Gato gris bebiendo del chorro de la fuente'],
                    'kicker' => 'Fuente de agua NPET',
                    'title' => 'Agua en movimiento, siempre a la vista.',
                    'text' => 'Un chorro suave en un tanque transparente. Se conecta por USB y se desarma para lavarla.',
                ],
            ],
        ],
    ];
}

/** Story for a product slug, or null when the product keeps the native tabs. */
function bakata_product_story(string $slug): ?array
{
    $stories = bakata_product_stories();
    return isset($stories[$slug]) && is_array($stories[$slug]) ? $stories[$slug] : null;
}

/** Visible text of a value: pending segments are dropped or replaced by their 'else'. */
function bakata_story_text(mixed $value): string
{
    if (is_string($value)) {
        return trim($value);
    }
    if (!is_array($value)) {
        return '';
    }
    if (isset($value['t']) || isset($value['pending'])) {
        $value = [$value];
    }
    $parts = [];
    foreach ($value as $segment) {
        if (is_string($segment)) {
            $parts[] = trim($segment);
        } elseif (is_array($segment)) {
            $text = !empty($segment['pending']) ? ($segment['else'] ?? '') : ($segment['t'] ?? '');
            $parts[] = trim((string) $text);
        }
    }
    return trim(implode(' ', array_filter($parts, static fn(string $part): bool => $part !== '')));
}

/**
 * Attachment ID of the product's own picture whose file stem is $stem, or 0.
 * WordPress "-N" duplicate suffixes match unless $exact.
 */
function bakata_story_find_image(WC_Product $product, string $stem, bool $exact = false): int
{
    $ids = array_merge(
        [(int) $product->get_image_id()],
        array_map('intval', $product->get_gallery_image_ids()),
        array_map('intval', get_posts([
            'post_type' => 'attachment',
            'post_parent' => $product->get_id(),
            'post_status' => 'inherit',
            'post_mime_type' => 'image',
            'numberposts' => 50,
            'fields' => 'ids',
        ]))
    );
    $pattern = '/^' . preg_quote($stem, '/') . '(-scaled)?' . ($exact ? '' : '(-\d+)?') . '$/i';
    foreach (array_unique(array_filter($ids)) as $id) {
        $file = get_attached_file($id);
        if ($file && wp_attachment_is_image($id) && preg_match($pattern, pathinfo($file, PATHINFO_FILENAME))) {
            return $id;
        }
    }
    return 0;
}

/** Picture markup, or '' when the file is missing so the block keeps its text. */
function bakata_story_picture(WC_Product $product, mixed $image, string $class): string
{
    if (!is_array($image) || empty($image['file'])) {
        return '';
    }
    $id = bakata_story_find_image($product, (string) $image['file']);
    if (!$id) {
        return '';
    }
    $html = wp_get_attachment_image($id, 'large', false, [
        'alt' => (string) ($image['alt'] ?? ''),
        'loading' => 'lazy',
        'decoding' => 'async',
        'sizes' => '(min-width: 1264px) 580px, (min-width: 768px) calc(50vw - 3rem), 100vw',
    ]);
    if ($html === '') {
        return '';
    }
    $fit = ($image['fit'] ?? '') === 'contain' ? ' bk-story__media--contain' : '';
    return '<div class="' . esc_attr($class . $fit) . '">' . $html . '</div>';
}

/** Render one block. Output is escaped here; data holds plain text only. */
function bakata_story_block(WC_Product $product, array $block): string
{
    if (!empty($block['pending'])) {
        return '';
    }
    $title = bakata_story_text($block['title'] ?? '');
    $kicker = bakata_story_text($block['kicker'] ?? '');
    $text = bakata_story_text($block['text'] ?? '');
    $head = ($kicker !== '' ? '<p class="bk-story__kicker">' . esc_html($kicker) . '</p>' : '')
        . ($title !== '' ? '<h2>' . esc_html($title) . '</h2>' : '');

    switch ($block['type'] ?? '') {
        case 'row':
            $parts = '';
            foreach ((array) ($block['parts'] ?? []) as $part) {
                $name = bakata_story_text($part['name'] ?? '');
                $body = bakata_story_text($part['text'] ?? '');
                if ($name !== '') {
                    $parts .= '<li><strong>' . esc_html($name) . '</strong>' . ($body !== '' ? '<span>' . esc_html($body) . '</span>' : '') . '</li>';
                }
            }
            if ($title === '' && $text === '' && $parts === '') {
                return '';
            }
            $picture = bakata_story_picture($product, $block['image'] ?? null, 'bk-story__media');
            return '<div class="bk-story__row' . ($picture === '' ? ' bk-story__row--text' : '') . '">' . $picture
                . '<div class="bk-story__text">' . $head
                . ($text !== '' ? '<p class="bk-story__lead">' . esc_html($text) . '</p>' : '')
                . ($parts !== '' ? '<ol class="bk-story__parts">' . $parts . '</ol>' : '')
                . '</div></div>';

        case 'facts':
            $rows = '';
            foreach ((array) ($block['rows'] ?? []) as $row) {
                if (!empty($row['pending'])) {
                    continue;
                }
                $label = bakata_story_text($row['label'] ?? '');
                $value = bakata_story_text($row['value'] ?? '');
                if ($label !== '' && $value !== '') {
                    $rows .= '<tr><th scope="row">' . esc_html($label) . '</th><td>' . esc_html($value) . '</td></tr>';
                }
            }
            return $rows === '' ? '' : '<div class="bk-story__facts"><table><caption class="bk-story__kicker">' . esc_html($title) . '</caption><tbody>' . $rows . '</tbody></table></div>';

        case 'questions':
            $items = '';
            foreach ((array) ($block['items'] ?? []) as $item) {
                if (!empty($item['pending'])) {
                    continue;
                }
                $question = bakata_story_text($item['q'] ?? '');
                $answer = bakata_story_text($item['a'] ?? '');
                if ($question !== '' && $answer !== '') {
                    $items .= '<details' . (!empty($item['open']) ? ' open' : '') . '><summary>' . esc_html($question) . '</summary><p>' . esc_html($answer) . '</p></details>';
                }
            }
            return $items === '' ? '' : '<div class="bk-story__questions">' . ($title !== '' ? '<h2>' . esc_html($title) . '</h2>' : '') . $items . '</div>';

        case 'split':
            $inner = '';
            foreach ((array) ($block['blocks'] ?? []) as $child) {
                $inner .= is_array($child) ? bakata_story_block($product, $child) : '';
            }
            return $inner === '' ? '' : '<div class="bk-story__split">' . $inner . '</div>';

        case 'closing':
            if ($title === '' && $text === '') {
                return '';
            }
            $picture = bakata_story_picture($product, $block['image'] ?? null, 'bk-story__media');
            return '<div class="bk-story__closing' . ($picture === '' ? ' bk-story__closing--text' : '') . '">' . $picture
                . '<div class="bk-story__text">' . $head
                . ($text !== '' ? '<p class="bk-story__lead">' . esc_html($text) . '</p>' : '')
                . '</div></div>';
    }
    return '';
}

/** The one renderer: every block of a story, in order. */
function bakata_render_product_story(WC_Product $product, array $story): void
{
    $html = '';
    foreach ((array) ($story['blocks'] ?? []) as $block) {
        $html .= is_array($block) ? bakata_story_block($product, $block) : '';
    }
    if ($html !== '') {
        // Every dynamic value was escaped in bakata_story_block().
        echo '<section class="bk-story" aria-label="' . esc_attr__('Conoce el producto', 'bakata') . '">' . $html . '</section>'; // phpcs:ignore WordPress.Security.EscapeOutput.OutputNotEscaped
    }
}

/** Replace the native tabs by the story, only on single products that have one. */
add_action('wp', static function (): void {
    if (!function_exists('is_product') || !is_product() || post_password_required()) {
        return;
    }
    $post = get_queried_object();
    if (!$post instanceof WP_Post || !bakata_product_story($post->post_name)) {
        return;
    }
    remove_action('woocommerce_after_single_product_summary', 'woocommerce_output_product_data_tabs', 10);
    add_action('woocommerce_after_single_product_summary', static function () use ($post): void {
        $product = wc_get_product($post->ID);
        $story = bakata_product_story($post->post_name);
        if ($product instanceof WC_Product && $story) {
            bakata_render_product_story($product, $story);
        }
    }, 10);
});
