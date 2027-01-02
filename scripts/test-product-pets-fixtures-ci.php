<?php
/**
 * Disposable fixtures for qa/product-pets.mjs. Local sandbox only.
 * Run with `wp eval-file`, or with plain `php` inside the sandbox WordPress container.
 * Pictures are copied from /tmp/bk-pet-images when present there; otherwise flat placeholders are drawn.
 */
if (getenv('BAKATA_CI_FIXTURES') !== '1' || PHP_SAPI !== 'cli') {
    throw new RuntimeException('Disposable CI fixtures only.');
}
if (!defined('ABSPATH')) {
    $_SERVER['HTTP_HOST'] = 'localhost';
    require '/var/www/html/wp-load.php';
}
require_once ABSPATH . 'wp-admin/includes/image.php';

$picture = static function (string $stem, int $parent): int {
    $dir = wp_upload_dir('2027/01');
    $path = $dir['path'] . '/' . $stem . '.png';
    $source = '/tmp/bk-pet-images/' . $stem . '.png';
    if (is_file($source)) {
        copy($source, $path);
    } else {
        $image = imagecreatetruecolor(800, 800);
        imagefill($image, 0, 0, imagecolorallocate($image, 190, 190, 190));
        imagestring($image, 5, 20, 20, $stem, imagecolorallocate($image, 0, 0, 0));
        imagepng($image, $path);
        imagedestroy($image);
    }
    $id = wp_insert_attachment(['post_mime_type' => 'image/png', 'post_title' => $stem, 'post_status' => 'inherit'], $path, $parent);
    wp_update_attachment_metadata($id, wp_generate_attachment_metadata($id, $path));
    return $id;
};
$product = static function (string $slug, string $name, string $sku, string $price): WC_Product_Simple {
    if (get_page_by_path($slug, OBJECT, 'product')) {
        throw new RuntimeException("Fixture already exists: $slug");
    }
    $item = new WC_Product_Simple();
    $item->set_name($name);
    $item->set_slug($slug);
    $item->set_sku($sku);
    $item->set_status('publish');
    $item->set_regular_price($price);
    $item->set_stock_status('instock');
    $item->set_description('Texto anterior: asiento de su automóvil.');
    $item->set_short_description('Resumen anterior del proveedor.');
    $item->save();
    return $item;
};

$cushion = $product('cojin-para-asiento-con-calefaccion', 'Cojín con calefacción', 'ci-pet-cushion', '');
$cushion->set_image_id($picture('Gato-acogedor-en-su-transportin', $cushion->get_id()));
$cushion->set_gallery_image_ids([
    $picture('Gato-atigrado-en-manta-termica-уют-3', $cushion->get_id()),
    $picture('Refugio-acogedor-para-perro-en-la-nieve-2', $cushion->get_id()),
]);
$cushion->save();

$product('ci-control-pad', 'Control WooCommerce', 'ci-control-pad', '50000');

// Gallery is stored out of order, with a supplier picture as featured and a look-alike file name.
$blanket = $product('manta-termica-electrica-para-mascotas', 'Manta térmica eléctrica para mascotas', 'CE_RETNAM_MAS_VIV_TNS', '89900');
$blanket->set_image_id($picture('Foto-proveedor-manta', $blanket->get_id()));
$gallery = [];
foreach (['10_43_06-3', '10_48_57-1', '10_43_08-5', '10_48_57', '10_43_07-4', '10_43_06-2', '10_43_05-1'] as $shot) {
    $gallery[] = $picture('Imagen-de-ChatGPT-2-ene-2027-' . $shot, $blanket->get_id());
}
$blanket->set_gallery_image_ids($gallery);
$blanket->save();
echo "Pet landing fixtures created.\n";
