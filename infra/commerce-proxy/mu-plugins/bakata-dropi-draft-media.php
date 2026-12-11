<?php
/** Plugin Name: Bakatá Dropi media on existing draft save */
if (!defined('ABSPATH')) { exit; }
// No separate button or GET mutation. Recover only earlier imported, image-free drafts.
add_action('woocommerce_process_product_meta',static function($id) {
    $id=(int)$id;
    if (($_SERVER['REQUEST_METHOD']??'')!=='POST' || (int)($_POST['post_ID']??0)!==$id
        || !is_string($_POST['woocommerce_meta_nonce']??null)
        || !wp_verify_nonce(wp_unslash($_POST['woocommerce_meta_nonce']),'woocommerce_save_data')
        || !current_user_can('manage_woocommerce') || !current_user_can('edit_post',$id)
        || !current_user_can('upload_files')) { return; }
    $p=wc_get_product($id);
    if (!$p || $p->get_status()!=='draft' || $p->get_catalog_visibility()!=='hidden'
        || $p->is_purchasable() || $p->get_image_id() || $p->get_gallery_image_ids()) { return; }
    $source=(string)$p->get_meta('_bakata_dropi_source_id');
    $store=(string)$p->get_meta('_bakata_dropi_store_id');
    if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$source) || !preg_match('/\A[1-9][0-9]{0,11}\z/D',$store)) { return; }
    $receipt=get_option('bk_dropify_draft_'.$store.'_'.$source,null);
    if (!is_array($receipt) || ($receipt['state']??'')!=='succeeded' || (int)($receipt['product_id']??0)!==$id) { return; }
    global $wpdb;
    $lock='bk_draft_'.substr(hash('sha256',DB_NAME.':'.$wpdb->prefix.':'.$store.':'.$source),0,48);
    if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,0)',$lock))!=='1') { return; }
    try {
        require_once WPMU_PLUGIN_DIR.'/bakata-c1-catalog/DropifyDraftImport.php';
        require_once WPMU_PLUGIN_DIR.'/bakata-c1-catalog/DropifyDraftMedia.php';
        $model=JPIODFW_ProductsModel::GetInstance();
        $rows=$model->TokenModel->getTokenById((int)$store);
        if (!is_array($rows)||count($rows)!==1||(int)($rows[0]->id??0)!==(int)$store) { return; }
        $item=$model->getProduct((int)$source,$rows[0]->token);
        if (!is_object($item)||(int)($item->id??0)!==(int)$source) { return; }
        $refs=\Bakata\Core\Commerce\DropifyDraftImport::imageReferences($item);
        if (!$refs) { return; }
        update_post_meta($id,'_bakata_dropi_photo_urls',wp_json_encode($refs));
        $result=\Bakata\Core\Commerce\DropifyDraftMedia::load($id,$refs);
        error_log('BAKATA_DROPI_MEDIA '.wp_json_encode(['product'=>$id]+$result));
    } catch (\Throwable $e) {
        error_log('BAKATA_DROPI_MEDIA_FAILED product='.$id);
    } finally { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
},100);
