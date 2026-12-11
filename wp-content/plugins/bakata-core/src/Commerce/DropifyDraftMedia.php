<?php
declare(strict_types=1);
namespace Bakata\Core\Commerce;

final class DropifyDraftMedia
{
    public static function approved(string $url): bool
    {
        $p=parse_url($url);
        if (!is_array($p) || ($p['scheme']??'')!=='https'
            || ($p['host']??'')!=='d39ru7awumhhs2.cloudfront.net'
            || isset($p['port']) || isset($p['query']) || isset($p['fragment'])
            || isset($p['user']) || isset($p['pass']) || strlen($url)>1800) { return false; }
        $path=$p['path']??'';
        $decoded=rawurldecode($path);
        if (!str_starts_with($decoded,'/') || preg_match('/[\x00-\x1f\x7f\\\\?#:]/',$decoded)) { return false; }
        $segments=explode('/',substr($decoded,1));
        if (array_intersect($segments,['','.','..'])) { return false; }
        return $path==='/'.implode('/',array_map('rawurlencode',$segments));
    }

    private static function fetch(string $url): string
    {
        if (!self::approved($url)) { throw new \RuntimeException('Image host/path denied'); }
        $s=@stream_socket_client('unix://'.WP_CONTENT_DIR.'/uploads/.bk/s',$errno,$error,2);
        if (!$s) { throw new \RuntimeException('Media service unavailable'); }
        try {
            stream_set_timeout($s,12);
            $request=$url."\n";
            if (fwrite($s,$request)!==strlen($request)) { throw new \RuntimeException('Media request failed'); }
            $header=fgets($s,16);
            if (!is_string($header) || !preg_match('/\A[1-9][0-9]{0,6}\n\z/D',$header)
                || (int)$header>4194304) { throw new \RuntimeException('Media rejected'); }
            $remaining=(int)$header; $bytes='';
            while ($remaining>0) {
                $chunk=fread($s,min(65536,$remaining));
                if (!is_string($chunk)||$chunk==='') { throw new \RuntimeException('Media truncated'); }
                $bytes.=$chunk; $remaining-=strlen($chunk);
            }
            return $bytes;
        } finally { fclose($s); }
    }

    private static function attachment(int $productId,string $url): int
    {
        $key=hash('sha256',$url);
        $old=get_posts(['post_type'=>'attachment','post_status'=>'inherit','post_parent'=>$productId,
            'meta_key'=>'_bakata_dropi_photo_key','meta_value'=>$key,'fields'=>'ids','posts_per_page'=>2]);
        if (count($old)>1) { throw new \RuntimeException('Duplicate image receipt'); }
        if (count($old)===1) {
            if (!wp_attachment_is_image($old[0]) || !is_file(get_attached_file($old[0]))) { throw new \RuntimeException('Existing image missing'); }
            return (int)$old[0];
        }
        $bytes=self::fetch($url);
        $info=@getimagesizefromstring($bytes);
        if (!$info || !in_array($info[2],[IMAGETYPE_JPEG,IMAGETYPE_PNG,IMAGETYPE_WEBP],true)
            || $info[0]<1 || $info[1]<1 || $info[0]>4096 || $info[1]>4096 || $info[0]*$info[1]>8000000) {
            throw new \RuntimeException('Unsupported image dimensions');
        }
        $image=@imagecreatefromstring($bytes); unset($bytes);
        if (!$image) { throw new \RuntimeException('Image decode failed'); }
        $uploads=wp_upload_dir(null,false);
        $dir=$uploads['basedir'].'/bakata-dropi';
        if ($uploads['basedir']!==WP_CONTENT_DIR.'/uploads' || !is_dir($dir) || is_link($dir)
            || !is_writable($dir) || realpath($dir)!==$dir) { throw new \RuntimeException('Media directory unavailable'); }
        $filename='dropi-'.$productId.'-'.substr($key,0,24).'.jpg';
        $file=$dir.'/'.$filename;
        $f=@fopen($file,'xb');
        if (!$f) { throw new \RuntimeException('Media file already exists'); }
        $ok=false;
        try {
            // Reencode raster only, stripping provider metadata and active content.
            $ok=imagejpeg($image,$f,88);
        } finally { fclose($f); imagedestroy($image); }
        if (!$ok || !filesize($file) || filesize($file)>4194304) { @unlink($file); throw new \RuntimeException('Image encode failed'); }
        @chmod($file,0644);
        $id=wp_insert_attachment(['post_mime_type'=>'image/jpeg','post_title'=>'Dropi '.$productId.' '.substr($key,0,12),
            'post_status'=>'inherit','post_parent'=>$productId,'meta_input'=>['_bakata_dropi_photo_key'=>$key]],$file,$productId,true);
        if (is_wp_error($id) || !$id) { @unlink($file); throw new \RuntimeException('Attachment failed'); }
        require_once ABSPATH.'wp-admin/includes/image.php';
        $meta=wp_generate_attachment_metadata($id,$file);
        if (is_array($meta)) { wp_update_attachment_metadata($id,$meta); }
        if (!wp_attachment_is_image($id) || !is_file(get_attached_file($id))) { throw new \RuntimeException('Attachment review required'); }
        return (int)$id;
    }

    private static function matchesSavedMedia($product,array $ids): bool
    {
        // WooCommerce may hydrate attachment IDs as numeric strings.
        return $product->get_status()==='draft'
            && $product->get_catalog_visibility()==='hidden'
            && !$product->is_purchasable()
            && (int)$product->get_image_id()===$ids[0]
            && array_map('intval',$product->get_gallery_image_ids())===array_slice($ids,1);
    }

    public static function load(int $id,array $refs): array
    {
        $p=wc_get_product($id);
        if (!$p || $p->get_status()!=='draft' || $p->get_catalog_visibility()!=='hidden' || $p->is_purchasable()
            || !current_user_can('manage_woocommerce') || !current_user_can('edit_post',$id) || !current_user_can('upload_files')) {
            throw new \RuntimeException('Draft media denied');
        }
        if ($p->get_image_id() || $p->get_gallery_image_ids()) { throw new \RuntimeException('Existing media not overwritten'); }
        $ids=[]; $start=microtime(true);
        $refs=array_values(array_unique(array_filter($refs,'is_string')));
        foreach (array_slice($refs,0,8) as $url) {
            if (microtime(true)-$start>22) { break; }
            try { $ids[]=self::attachment($id,$url); } catch (\Throwable $e) { continue; }
        }
        $p=wc_get_product($id);
        if (!$p || $p->get_status()!=='draft' || $p->get_catalog_visibility()!=='hidden'
            || $p->get_image_id() || $p->get_gallery_image_ids()) { throw new \RuntimeException('Draft changed during media'); }
        if ($ids) {
            $p->set_image_id($ids[0]); $p->set_gallery_image_ids(array_slice($ids,1)); $p->save();
            $check=wc_get_product($id);
            if (!$check || !self::matchesSavedMedia($check,$ids)) { throw new \RuntimeException('Media verification failed'); }
        }
        return ['loaded'=>count($ids),'total'=>count($refs)];
    }
}
