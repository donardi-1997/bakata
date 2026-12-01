<?php
/**
 * Create a small, fictional catalog for local development only.
 * Run with: wp eval-file /opt/bakata/scripts/seed-demo-catalog.php
 */

if (! defined('WP_CLI') || ! WP_CLI) {
    exit("This script must run through WP-CLI.\n");
}

if (! class_exists('WooCommerce')) {
    WP_CLI::error('WooCommerce must be active before seeding the demo catalog.');
}

$categories = [
    'Hogar práctico' => 'Soluciones sencillas para el día a día.',
    'Bienestar' => 'Accesorios para rutinas cómodas y conscientes.',
    'Organización' => 'Pequeñas ayudas para mantener cada cosa en su lugar.',
];

$category_ids = [];

foreach ($categories as $name => $description) {
    $term = term_exists($name, 'product_cat');

    if (! $term) {
        $term = wp_insert_term($name, 'product_cat', ['description' => $description]);
    }

    if (is_wp_error($term)) {
        WP_CLI::error($term->get_error_message());
    }

    $category_ids[$name] = (int) (is_array($term) ? $term['term_id'] : $term);
}

$products = [
    [
        'name' => 'Organizador plegable de escritorio',
        'sku' => 'BAK-DEMO-001',
        'price' => '34900',
        'stock' => 25,
        'category' => 'Organización',
        'description' => 'Producto ficticio para validar el catálogo local de Bakatá.',
    ],
    [
        'name' => 'Botella térmica compacta',
        'sku' => 'BAK-DEMO-002',
        'price' => '59900',
        'stock' => 18,
        'category' => 'Bienestar',
        'description' => 'Producto ficticio para pruebas de precio, inventario y checkout.',
    ],
    [
        'name' => 'Lámpara LED de lectura',
        'sku' => 'BAK-DEMO-003',
        'price' => '74900',
        'stock' => 12,
        'category' => 'Hogar práctico',
        'description' => 'Producto ficticio para comprobar fichas de producto.',
    ],
    [
        'name' => 'Set de bolsas reutilizables',
        'sku' => 'BAK-DEMO-004',
        'price' => '42900',
        'stock' => 30,
        'category' => 'Hogar práctico',
        'description' => 'Producto ficticio para probar categorías y navegación.',
    ],
    [
        'name' => 'Soporte ajustable para teléfono',
        'sku' => 'BAK-DEMO-005',
        'price' => '28900',
        'stock' => 20,
        'category' => 'Organización',
        'description' => 'Producto ficticio para validar el flujo de compra local.',
    ],
];

foreach ($products as $data) {
    $product_id = wc_get_product_id_by_sku($data['sku']);
    $product = $product_id ? wc_get_product($product_id) : new WC_Product_Simple();

    if (! $product) {
        WP_CLI::error("Unable to load product {$data['sku']}.");
    }

    $product->set_name($data['name']);
    $product->set_sku($data['sku']);
    $product->set_regular_price($data['price']);
    $product->set_description($data['description']);
    $product->set_short_description($data['description']);
    $product->set_status('publish');
    $product->set_catalog_visibility('visible');
    $product->set_manage_stock(true);
    $product->set_stock_quantity($data['stock']);
    $product->set_stock_status('instock');
    $product->set_category_ids([$category_ids[$data['category']]]);
    $saved_id = $product->save();

    WP_CLI::log(sprintf('Ready: %s (%d)', $data['sku'], $saved_id));
}

WP_CLI::success(sprintf('%d fictional products are ready for local testing.', count($products)));
