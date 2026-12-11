<?php
/**
 * Plugin Name: Bakatá prelaunch private Dropi media
 * Description: Authenticated product-editor access to imported JPEGs only.
 */
defined('ABSPATH') || exit;

function bakata_private_media_product(string $name): int {
    if (!preg_match('/\Adropi-([1-9][0-9]{0,11})-[a-f0-9]{24}(?:-[1-9][0-9]{0,3}x[1-9][0-9]{0,3})?\.jpg\z/D',$name,$m)) {
        return 0;
    }
    return (int)$m[1];
}

function bakata_private_media_file(int $productId,string $name): ?string {
    if (bakata_private_media_product($name)!==$productId || $productId<1) { return null; }
    $post=get_post($productId);
    if (!$post || $post->post_type!=='product' || $post->post_status==='trash') { return null; }
    $dir=WP_CONTENT_DIR.'/uploads/bakata-dropi';
    if (is_link($dir) || realpath($dir)!==$dir) { return null; }
    $ids=get_posts([
        'post_type'=>'attachment','post_status'=>'inherit','post_parent'=>$productId,
        'fields'=>'ids','posts_per_page'=>40,'meta_key'=>'_bakata_dropi_photo_key',
    ]);
    foreach ($ids as $id) {
        $key=get_post_meta($id,'_bakata_dropi_photo_key',true);
        if (!is_string($key) || !preg_match('/\A[a-f0-9]{64}\z/D',$key)) { continue; }
        $original='dropi-'.$productId.'-'.substr($key,0,24).'.jpg';
        if (get_post_mime_type($id)!=='image/jpeg'
            || get_post_meta($id,'_wp_attached_file',true)!=='bakata-dropi/'.$original) { continue; }
        $allowed=[$original];
        $meta=wp_get_attachment_metadata($id);
        if (is_array($meta) && ($meta['file']??'')==='bakata-dropi/'.$original) {
            foreach (($meta['sizes']??[]) as $size) {
                if (is_array($size) && ($size['mime-type']??'')==='image/jpeg' && is_string($size['file']??null)
                    && preg_match('/\A'.preg_quote(substr($original,0,-4),'/').'-[1-9][0-9]{0,3}x[1-9][0-9]{0,3}\.jpg\z/D',$size['file'])) {
                    $allowed[]=$size['file'];
                }
            }
        }
        if (!in_array($name,$allowed,true)) { continue; }
        $file=$dir.'/'.$name;
        if (!is_file($file) || is_link($file) || realpath($file)!==$file || !is_readable($file)) { return null; }
        $bytes=filesize($file);
        $info=@getimagesize($file);
        return $bytes>0 && $bytes<=4194304 && $info && $info[2]===IMAGETYPE_JPEG ? $file : null;
    }
    return null;
}

add_action('init',static function() {
    if (!array_key_exists('bakata_private_media',$_GET)) { return; }
    $method=$_SERVER['REQUEST_METHOD']??'';
    $name=$_GET['bakata_private_media'];
    if (!in_array($method,['GET','HEAD'],true) || !is_user_logged_in()
        || !current_user_can('manage_options') || !current_user_can('manage_woocommerce')) {
        status_header(403);nocache_headers();exit;
    }
    $id=is_string($name)?bakata_private_media_product($name):0;
    if (!$id || !current_user_can('edit_post',$id)) { status_header(404);nocache_headers();exit; }
    $file=bakata_private_media_file($id,$name);
    if (!$file) { status_header(404);nocache_headers();exit; }
    status_header(200);nocache_headers();
    header('Content-Type: image/jpeg');
    header('X-Content-Type-Options: nosniff');
    header('Content-Length: '.filesize($file));
    if ($method==='GET') { readfile($file); }
    exit;
},-900);
