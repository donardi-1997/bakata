<?php
declare(strict_types=1);
// Offline only: no WordPress bootstrap, provider, credentials or real media.
define('ABSPATH','/synthetic/');
function add_action($name,$callback,$priority=10){$GLOBALS['handler']=$callback;}
function is_user_logged_in(){return $GLOBALS['scenario']!=='anonymous';}
function current_user_can($cap,...$args){
    if ($cap==='manage_options') return $GLOBALS['scenario']!=='non_admin';
    if ($cap==='manage_woocommerce') return $GLOBALS['scenario']!=='non_merchant';
    if ($cap==='edit_post') return $GLOBALS['scenario']!=='cannot_edit' && $args===[21];
    return false;
}
function is_admin(){return $GLOBALS['scenario']!=='storefront';}
function status_header($status){$GLOBALS['status']=$status;}
function nocache_headers(){}
function get_post($id){
    if ($id!==21 || $GLOBALS['scenario']==='missing_product') return null;
    return (object)['post_type'=>'product','post_status'=>$GLOBALS['scenario']==='trashed'?'trash':'draft'];
}
function get_posts($args){
    if ($args['post_parent']!==21 || $args['post_type']!=='attachment' ||
        $args['meta_key']!=='_bakata_dropi_photo_key' || $args['post_status']!=='inherit') {
        throw new RuntimeException('Attachment query not scoped');
    }
    return $GLOBALS['scenario']==='no_attachment'?[]:[22];
}
function get_post_meta($id,$key,$single){
    if ($id!==22) throw new RuntimeException('Wrong attachment');
    if ($key==='_bakata_dropi_photo_key') return $GLOBALS['scenario']==='bad_hash'?'invalid':str_repeat('a',64);
    if ($key==='_wp_attached_file' && str_starts_with($GLOBALS['scenario'],'scaled')) return 'bakata-dropi/'.$GLOBALS['scaled'];
    if ($key==='_wp_attached_file') return $GLOBALS['scenario']==='wrong_file'?'other/file.jpg':'bakata-dropi/'.$GLOBALS['original'];
    return '';
}
function get_post_mime_type($id){return $GLOBALS['scenario']==='wrong_mime'?'text/html':'image/jpeg';}
function wp_get_attachment_metadata($id){
    return ['file'=>'bakata-dropi/'.(str_starts_with($GLOBALS['scenario'],'scaled')?$GLOBALS['scaled']:$GLOBALS['original']),'sizes'=>[
        'thumb'=>['file'=>$GLOBALS['thumbnail'],'mime-type'=>$GLOBALS['scenario']==='wrong_thumbnail_mime'?'image/png':'image/jpeg']
    ]];
}
$original='dropi-21-'.str_repeat('a',24).'.jpg';
$thumbnail=substr($original,0,-4).'-100x100.jpg';
$scaled=substr($original,0,-4).'-scaled.jpg';
$jpeg=base64_decode('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAACAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD1yiiigD//2Q==',true);
if (!$jpeg || getimagesizefromstring($jpeg)===false) throw new RuntimeException('Bad synthetic JPEG');
if (($argv[1]??'')==='child') {
    $scenario=$argv[2];
    define('WP_CONTENT_DIR',$argv[3]);
    $dir=WP_CONTENT_DIR.'/uploads/bakata-dropi';
    $status=0;
    register_shutdown_function(static function(){fwrite(STDERR,'STATUS='.$GLOBALS['status'].PHP_EOL);});
    $_SERVER['REQUEST_METHOD']=$scenario==='head'?'HEAD':($scenario==='post'?'POST':'GET');
    $_GET['bakata_private_media']=match($scenario){
        'thumbnail','wrong_thumbnail_mime','scaled_thumbnail'=>$thumbnail,
        'scaled','unregistered_scaled'=>$scaled,
        'traversal'=>'../'.$original,
        'other_product'=>str_replace('dropi-21-','dropi-99-',$original),
        'unregistered'=>substr($original,0,-4).'-300x300.jpg',
        'array_input'=>[$original],
        default=>$original,
    };
    require __DIR__.'/../wp-content/plugins/bakata-core/src/Commerce/bakata-private-dropi-media.php';
    $pagenow=$scenario==='other_admin_page'?'edit.php':'index.php';
    $handler();
    // Outside wp-admin/index.php the handler must step aside without output or status.
    if (in_array($scenario,['storefront','other_admin_page'],true)) { exit(0); }
    throw new RuntimeException('Handler unexpectedly returned');
}
$cases=[
 ['storefront',0,false],['other_admin_page',0,false],
 ['anonymous',403,false],['non_admin',403,false],['non_merchant',403,false],['post',403,false],
 ['cannot_edit',404,false],['traversal',404,false],['other_product',404,false],['array_input',404,false],
 ['missing_product',404,false],['trashed',404,false],['no_attachment',404,false],['bad_hash',404,false],
 ['wrong_file',404,false],['wrong_mime',404,false],['wrong_thumbnail_mime',404,false],
 ['unregistered',404,false],['missing_file',404,false],['non_image',404,false],['symlink',404,false],
 ['unregistered_scaled',404,false],['scaled',200,true],['scaled_thumbnail',200,true],['scaled_original',200,true],
 ['original',200,true],['thumbnail',200,true],['head',200,false],
];
foreach($cases as [$scenario,$expected,$body]){
    $root=sys_get_temp_dir().'/bk-media-fixture-'.bin2hex(random_bytes(8));
    $dir=$root.'/uploads/bakata-dropi';
    if (!mkdir($dir,0700,true)) throw new RuntimeException('Fixture mkdir');
    try{
        file_put_contents($dir.'/'.$thumbnail,$jpeg);
        if($scenario==='symlink'){
            file_put_contents($root.'/target.jpg',$jpeg);
            symlink($root.'/target.jpg',$dir.'/'.$original);
        }elseif($scenario!=='missing_file'){
            file_put_contents($dir.'/'.$original,$scenario==='non_image'?'not a JPEG':$jpeg);
        }
        if(str_contains($scenario,'scaled'))file_put_contents($dir.'/'.$scaled,$jpeg);
        if($scenario==='unregistered')file_put_contents($dir.'/'.substr($original,0,-4).'-300x300.jpg',$jpeg);
        $proc=proc_open([PHP_BINARY,__FILE__,'child',$scenario,$root],[1=>['pipe','w'],2=>['pipe','w']],$pipes);
        if(!is_resource($proc))throw new RuntimeException('Fixture subprocess');
        $out=stream_get_contents($pipes[1]);$err=stream_get_contents($pipes[2]);
        fclose($pipes[1]);fclose($pipes[2]);$code=proc_close($proc);
        if($code!==0 || trim($err)!=='STATUS='.$expected || $out!==($body?$jpeg:'')){
            throw new RuntimeException('Unexpected outcome for '.$scenario.' ('.$code.', '.trim($err).')');
        }
    }finally{
        foreach(glob($dir.'/*') as $f)unlink($f);
        if(is_file($root.'/target.jpg'))unlink($root.'/target.jpg');
        rmdir($dir);rmdir($root.'/uploads');rmdir($root);
    }
}
echo "PRIVATE_MEDIA_AUTHORIZATION_FIXTURES_PASS ".count($cases).PHP_EOL;
