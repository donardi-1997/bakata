<?php
/** Plugin Name: Bakatá Dropify draft image references */
if (!defined('ABSPATH')) { exit; }

function bakata_dropi_image_draft($id) {
    if (!current_user_can('manage_woocommerce') || !current_user_can('edit_post',$id)) { return false; }
    $p=wc_get_product($id);
    if (!$p || $p->get_status()!=='draft' || $p->get_catalog_visibility()!=='hidden' || $p->is_purchasable()) { return false; }
    $source=(string)$p->get_meta('_bakata_dropi_source_id');
    $store=(string)$p->get_meta('_bakata_dropi_store_id');
    if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$source) || !preg_match('/\A[1-9][0-9]{0,11}\z/D',$store)) { return false; }
    $receipt=get_option('bk_dropify_draft_'.$store.'_'.$source,null);
    if (!is_array($receipt) || ($receipt['state']??'')!=='succeeded' || (int)($receipt['product_id']??0)!==$id) { return false; }
    return [$p,(int)$source,(int)$store];
}
add_action('add_meta_boxes_product',static function($post) {
    if (!bakata_dropi_image_draft((int)$post->ID)) { return; }
    add_meta_box('bakata_dropi_images','Bakatá — imágenes de Dropi',static function($post) {
        $id=(int)$post->ID;
        $p=wc_get_product($id);
        $refs=json_decode((string)$p->get_meta('_bakata_dropi_photo_urls'),true);
        echo '<p>Referencias del proveedor: '.count(is_array($refs)?$refs:[]).'</p>';
        $url=wp_nonce_url(admin_url('admin-post.php?action=bakata_dropi_refresh_images&product_id='.$id),'bakata_dropi_refresh_images_'.$id);
        echo '<p><a class="button" href="'.esc_url($url).'">Recuperar referencias de imágenes</a></p>';
        echo '<p>Solo recupera el detalle de Dropi. No publica, no descarga todavía ni notifica importaciones.</p>';
    },'product','side','high');
});
add_action('admin_post_bakata_dropi_refresh_images',static function() {
    $id=absint($_GET['product_id']??0);
    check_admin_referer('bakata_dropi_refresh_images_'.$id);
    $draft=bakata_dropi_image_draft($id);
    if (!$draft) { wp_die('Borrador no autorizado.','',['response'=>403]); }
    [$p,$source,$store]=$draft;
    require_once WPMU_PLUGIN_DIR.'/bakata-c1-catalog/DropifyDraftImport.php';
    $model=JPIODFW_ProductsModel::GetInstance();
    $rows=$model->TokenModel->getTokenById($store);
    if (!is_array($rows)||count($rows)!==1||(int)($rows[0]->id??0)!==$store) { wp_die('Tienda no disponible.'); }
    $item=$model->getProduct($source,$rows[0]->token);
    if (!is_object($item)||(int)($item->id??0)!==$source) { wp_die('Detalle no disponible.'); }
    $refs=\Bakata\Core\Commerce\DropifyDraftImport::imageReferences($item);
    if (!$refs) { wp_die('El detalle no devolvió referencias válidas de imágenes.'); }
    if (!bakata_dropi_image_draft($id)) { wp_die('El estado del borrador cambió.'); }
    update_post_meta($id,'_bakata_dropi_photo_urls',wp_json_encode($refs));
    if (get_post_meta($id,'_bakata_dropi_photo_urls',true)!==wp_json_encode($refs)) { wp_die('No se guardaron las referencias.'); }
    wp_safe_redirect(admin_url('post.php?post='.$id.'&action=edit'));
    exit;
});
