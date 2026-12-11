<?php
/** Plugin Name: Bakatá Dropi observations and media on existing draft save */
if (!defined('ABSPATH')) { exit; }
// Ordinary authenticated Save Draft: refresh observations, and recover missing media.
add_action('woocommerce_process_product_meta',static function($id) {
    $id=(int)$id;
    if (($_SERVER['REQUEST_METHOD']??'')!=='POST' || (int)($_POST['post_ID']??0)!==$id
        || !is_string($_POST['woocommerce_meta_nonce']??null)
        || !wp_verify_nonce(wp_unslash($_POST['woocommerce_meta_nonce']),'woocommerce_save_data')
        || !current_user_can('manage_woocommerce') || !current_user_can('edit_post',$id)
        || !current_user_can('upload_files')) { return; }
    $p=wc_get_product($id);
    if (!$p || $p->get_status()!=='draft' || $p->get_catalog_visibility()!=='hidden'
        || $p->is_purchasable() || $p->get_price()!=='' || (int)$p->get_stock_quantity()!==0) { return; }
    $source=(string)$p->get_meta('_bakata_dropi_source_id');
    $store=(string)$p->get_meta('_bakata_dropi_store_id');
    if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$source) || !preg_match('/\A[1-9][0-9]{0,11}\z/D',$store)) { return; }
    $receipt=get_option('bk_dropify_draft_'.$store.'_'.$source,null);
    if (!is_array($receipt) || ($receipt['state']??'')!=='succeeded' || (int)($receipt['product_id']??0)!==$id
        || (string)($receipt['source_id']??'')!==$source || (string)($receipt['store_id']??'')!==$store) { return; }
    global $wpdb;
    $lock='bk_draft_'.substr(hash('sha256',DB_NAME.':'.$wpdb->prefix.':'.$store.':'.$source),0,48);
    if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,0)',$lock))!=='1') { return; }
    try {
        $active=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {$wpdb->prefix}wc_webhooks WHERE status=%s",'active'));
        if ($wpdb->last_error || $active===null || (int)$active!==0
            || !defined('DISABLE_WP_CRON') || !DISABLE_WP_CRON
            || apply_filters('action_scheduler_allow_async_request_runner',true)) { return; }
        $p=wc_get_product($id);
        if (!$p || $p->get_status()!=='draft' || $p->get_catalog_visibility()!=='hidden'
            || $p->is_purchasable() || $p->get_price()!=='' || (int)$p->get_stock_quantity()!==0
            || (string)$p->get_meta('_bakata_dropi_source_id')!==$source || (string)$p->get_meta('_bakata_dropi_store_id')!==$store
            || get_option('bk_dropify_draft_'.$store.'_'.$source,null)!==$receipt) { return; }
        $children=[];
        if ($p->is_type('variable')) {
            $childIds=$p->get_children();
            if (count($childIds)>100) { return; }
            foreach ($childIds as $childId) {
                if (!current_user_can('edit_post',(int)$childId)) { return; }
                $children[]=wc_get_product($childId);
            }
        }
        require_once WPMU_PLUGIN_DIR.'/bakata-c1-catalog/DropifyDraftImport.php';
        require_once WPMU_PLUGIN_DIR.'/bakata-c1-catalog/DropifyDraftMedia.php';
        $model=JPIODFW_ProductsModel::GetInstance();
        $rows=$model->TokenModel->getTokenById((int)$store);
        if (!is_array($rows)||count($rows)!==1||(int)($rows[0]->id??0)!==(int)$store) { return; }
        $item=$model->getProduct((int)$source,$rows[0]->token);
        if (!is_object($item)||(int)($item->id??0)!==(int)$source) { return; }
        $snapshot=\Bakata\Core\Commerce\DropifyDraftImport::observationSnapshot($item,$p,$children,gmdate(DATE_ATOM));
        // Write only one private snapshot, not active prices, stock, product fields or orders.
        // Deny further WordPress HTTP I/O following the existing provider detail read.
        add_filter('pre_http_request',static fn()=>new \WP_Error('bakata_draft_local_only','Draft observations are local only.'),PHP_INT_MAX,3);
        update_post_meta($id,'_bakata_dropi_observation_snapshot',wp_slash($snapshot));
        if (get_post_meta($id,'_bakata_dropi_observation_snapshot',true)!==$snapshot) {
            throw new \RuntimeException('Observation snapshot not saved');
        }
        error_log('BAKATA_DROPI_OBSERVATIONS '.wp_json_encode(['product'=>$id,'rows'=>count($snapshot['rows'])]));
        if ($p->get_image_id() || $p->get_gallery_image_ids()) { return; }
        $refs=\Bakata\Core\Commerce\DropifyDraftImport::imageReferences($item);
        if (!$refs) { return; }
        update_post_meta($id,'_bakata_dropi_photo_urls',wp_json_encode($refs));
        $result=\Bakata\Core\Commerce\DropifyDraftMedia::load($id,$refs);
        error_log('BAKATA_DROPI_MEDIA '.wp_json_encode(['product'=>$id]+$result));
    } catch (\Throwable $e) {
        error_log('BAKATA_DROPI_DRAFT_REFRESH_FAILED product='.$id);
    } finally { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
},100);
