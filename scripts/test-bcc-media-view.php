<?php
// The operator sees, plays or downloads what a customer sent, only from the panel and only from the local copy.
declare(strict_types=1);
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
define('WP_CONTENT_DIR',sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-view-'.bin2hex(random_bytes(6)));
mkdir(WP_CONTENT_DIR);
register_shutdown_function(static function():void{$root=WP_CONTENT_DIR.'/bakata-private-media';foreach(glob($root.'/{,.}[!.]*',GLOB_BRACE)?:[] as $f)@unlink($f);@rmdir($root);@rmdir(WP_CONTENT_DIR);});
final class Died extends RuntimeException {}
foreach(['esc_html','esc_attr','esc_textarea'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return str_replace('&','&#038;',(string)$s);} function admin_url($p=''){return '/wp-admin/'.$p;}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '';} function wp_create_nonce($a){return 'NONCE-'.$a;}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));}
function sanitize_text_field($s){return trim(strip_tags((string)$s));}
function wp_unslash($v){return $v;} function absint($v){return abs((int)$v);} function selected($a,$b,$e=true){return $a==$b?' selected':'';}
function get_users($a=[]){return [];} function get_current_user_id(){return 7;} function get_option($k,$v=false){return $v;}
$GLOBALS['can']=true;$GLOBALS['nonce']=true;
function current_user_can($c){return $GLOBALS['can']&&$c==='manage_woocommerce';}
function check_admin_referer($a){if(!$GLOBALS['nonce']||$a!=='bcc_media')throw new Died('nonce',403);return 1;}
function wp_die($m='',$t='',$a=[]){throw new Died((string)$m,(int)($a['response']??500));}
$GLOBALS['hooks']=[];function add_action($h,$c,$p=10,$n=1){$GLOBALS['hooks'][$h]=$c;} function add_filter(...$a){}
final class Wpdb{public string $prefix='wp_';}
foreach(glob($d.'src/Intelligence/Admin*.php') as $x)require_once $x;
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Admin,AdminViews,Config,FixedClock,MediaLibrary,MediaSource,Migrator,PdoDb,Store,TransportException};
function ok(bool $c,string $l){if(!$c){fwrite(STDERR,"BCC media view: $l\n");exit(1);}}
$log=(string)tempnam(sys_get_temp_dir(),'bcc-log');ini_set('error_log',$log);register_shutdown_function(static fn()=>@unlink($log));

final class Source implements MediaSource
{
    public function __construct(public string $bytes='',public string $mime='',public ?int $declared=null,public bool $down=false){}
    public function media(string $mediaId): array{if($this->down)throw new TransportException('down');return ['url'=>'https://lookaside.fbsbx.com/x?secret=META-URL','mime_type'=>$this->mime,'sha256'=>hash('sha256',$this->bytes),'file_size'=>$this->declared??strlen($this->bytes)];}
    public function download(array $media): string{return $this->bytes;}
}

$db=PdoDb::memory();$clock=new FixedClock(1700000000);$cfg=new Config([],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$store=new Store($db,$clock,$cfg);
$library=MediaLibrary::fromWordPress($store);
$contact=$store->contact('CO.view',null,'Ana');$conversation=$store->conversation((int)$contact['id']);$chat=(int)$conversation['id'];
$n=0;
$add=static function(string $type,?Source $source,?string $body=null)use($store,$conversation,$contact,$library,&$n):int{
    $n++;$id=$store->addMessage($conversation,'in',$type,$body,'customer','w.'.$n,['id'=>'55500'.$n,'mime_type'=>'image/jpeg']);
    $store->queueMedia($id,(int)$contact['id'],$type,['id'=>'55500'.$n,'mime_type'=>'image/jpeg']);
    if($source!==null)$library->fetch($source);
    return $id;
};
$image=$add('image',new Source('0123456789','image/jpeg'),'mira <b>esto</b>');
$audio=$add('audio',new Source('audio','audio/ogg; codecs=opus'));
$video=$add('video',new Source('video','video/mp4'));
$document=$add('document',new Source('%PDF','application/pdf'));
$sticker=$add('sticker',new Source('webp','image/webp'));
$pictureFile=$add('document',new Source('png','image/png'));
$svg=$add('image',new Source('<svg/>','image/svg+xml'));
$html=$add('audio',new Source('<script>','text/html'));
$big=$add('video',new Source('x','video/mp4',16*1024*1024+1));
$failing=$add('image',new Source(down:true));
$lost=$add('image',new Source('lost','image/jpeg'));unlink(WP_CONTENT_DIR.'/bakata-private-media/'.$library->get($lost)['file']);
$full=$add('image',null);$db->update('media_files',['status'=>'no_space'],['message_id'=>$full]);
$gone=$add('image',null);$db->update('media_files',['status'=>'unavailable'],['message_id'=>$gone]);
$before=$store->addMessage($conversation,'in','image',null,'customer','w.before',['id'=>'999999']);
$waiting=$add('image',null);
$place=$store->addMessage($conversation,'in','location','Calle 1','customer','w.place');
$text=$store->addMessage($conversation,'in','text','hola','customer','w.text');

// ---------------------------------------------------------------- what the chat shows (S1, S5)

$page=AdminViews::chat($store,$cfg,$chat,Admin::filters([]));
$of=static function(int $id)use($page):string{ok(preg_match('#<article [^>]*data-id="'.$id.'">(.*?)</article>#s',$page,$m)===1,"message $id is on screen");return $m[1];};
$url=static fn(int $id):string=>'/wp-admin/admin-post.php?action=bakata_bcc_media&#038;id='.$id.'&#038;_wpnonce=NONCE-bcc_media';
ok(str_contains($of($image),'<img src="'.$url($image).'" alt="Imagen enviada por el cliente"')&&str_contains($of($image),'mira &lt;b&gt;esto&lt;/b&gt;'),'an image is shown, with its caption escaped');
ok(str_contains($of($audio),'<audio controls preload="none" src="'.$url($audio).'"')&&str_contains($of($audio),'Descargar audio'),'audio plays in the chat');
ok(str_contains($of($video),'<video controls playsinline preload="metadata" src="'.$url($video).'"')&&str_contains($of($video),'Descargar video'),'video plays in the chat');
ok(str_contains($of($document),'href="'.$url($document).'"')&&str_contains($of($document),'Descargar documento')&&!str_contains($of($document),'<img'),'a document is downloaded');
ok(str_contains($of($sticker),'href="'.$url($sticker).'"')&&str_contains($of($sticker),'Descargar sticker')&&!str_contains($of($sticker),'<img'),'a sticker is downloaded');
foreach([$svg,$html] as $id)ok(!str_contains($of($id),'<img')&&!str_contains($of($id),'<audio')&&str_contains($of($id),'Descargar'),'a type that cannot be shown safely is only downloaded');
foreach([[$big,'El archivo pesa más de 16 MB y no se guardó.'],[$failing,'Todavía no se ha podido descargar. Se vuelve a intentar solo.'],[$waiting,'Descargando el archivo. Aparecerá aquí en un momento.'],
    [$full,'No se ha podido guardar: no hay espacio para más archivos.'],[$gone,'El archivo no está disponible.'],[$lost,'El archivo no está disponible.'],[$before,'El archivo no está disponible.']] as [$id,$say])
    ok(str_contains($of($id),$say)&&!str_contains($of($id),'bakata_bcc_media')&&!str_contains($of($id),'todavía no muestra'),"state of message $id: $say");
ok(str_contains($of($place),'el panel todavía no muestra archivos')&&str_contains($of($place),'Calle 1'),'other message types read as before');
ok(str_contains($of($text),'<p class="bk-wa-message__body">hola</p>')&&!str_contains($of($text),'bk-wa-media')&&!str_contains($of($text),'bakata_bcc_media'),'text reads as before');
ok(!str_contains($page,'555001')&&!str_contains($page,'999999')&&!str_contains($page,'META-URL')&&!str_contains($page,'lookaside')&&!str_contains($page,'bakata-private-media')&&!str_contains($page,(string)$library->get($image)['file']),'no Meta id, Meta address, folder or file name reaches the browser');

// ---------------------------------------------------------------- the endpoint (S3)

$serve=static fn(int $id,string $range=''):?array=>$library->response($id,$range);
$r=$serve($image);
ok($r['status']===200&&$r['offset']===0&&$r['length']===10&&$r['headers']===['Content-Type'=>'image/jpeg','Content-Length'=>'10','Content-Disposition'=>'inline; filename="bakata-archivo-'.$image.'.jpg"',
    'X-Content-Type-Options'=>'nosniff','Cache-Control'=>'private, no-store','Content-Security-Policy'=>'sandbox','Accept-Ranges'=>'bytes'],'image headers');
$head=static fn(int $id):array=>[$serve($id)['headers']['Content-Type'],explode(';',$serve($id)['headers']['Content-Disposition'])[0]];
ok($head($audio)===['audio/ogg','inline']&&$head($video)===['video/mp4','inline'],'audio and video are inline');
ok($head($document)===['application/pdf','attachment']&&$head($sticker)===['image/webp','attachment']&&$head($pictureFile)===['image/png','attachment'],'documents and stickers are attachments');
ok($head($svg)===['application/octet-stream','attachment']&&$head($html)===['application/octet-stream','attachment'],'anything outside the list is an anonymous attachment');
foreach([$big,$failing,$waiting,$gone,$lost,$before,$text,987654] as $id)ok($serve($id)===null,"nothing to serve for $id");
foreach(['bytes=0-3'=>[0,4,'0-3'],'bytes=4-'=>[4,6,'4-9'],'bytes=-3'=>[7,3,'7-9'],'bytes=8-500'=>[8,2,'8-9'],'bytes=-50'=>[0,10,'0-9']] as $range=>[$offset,$length,$shown]){
    $r=$serve($image,$range);ok($r['status']===206&&$r['offset']===$offset&&$r['length']===$length&&$r['headers']['Content-Length']===(string)$length&&$r['headers']['Content-Range']==="bytes $shown/10","range $range");
}
foreach(['bytes=10-','bytes=-0'] as $range){$r=$serve($image,$range);ok($r['status']===416&&$r['length']===0&&$r['headers']['Content-Range']==='bytes */10',"unsatisfiable $range");}
foreach(['bytes=0-1,3-4','items=0-1','bytes=5-2','bytes=-','nonsense'] as $range)ok($serve($image,$range)['status']===200&&$serve($image,$range)['length']===10,"ignored range $range");
ob_start();Admin::stream($serve($image,'bytes=2-5'));ok(ob_get_clean()==='2345','only the asked bytes are sent');

Admin::register();
ok(isset($GLOBALS['hooks']['admin_post_bakata_bcc_media'])&&!isset($GLOBALS['hooks']['admin_post_nopriv_bakata_bcc_media']),'only signed-in users reach the endpoint');
$GLOBALS['wpdb']=new Wpdb();$_GET=['id'=>(string)$image];
$denied=static function():array{try{ob_start();Admin::media();}catch(Died $e){return [$e->getCode(),(string)ob_get_clean()];}return [0,(string)ob_get_clean()];};
$GLOBALS['can']=false;ok($denied()===[403,''],'without the panel capability nothing is sent');
$GLOBALS['can']=true;$GLOBALS['nonce']=false;ok($denied()===[403,''],'without the nonce nothing is sent');


// Only a canonical positive number names a message: nothing is cast into one.
$GLOBALS['nonce']=true;$finished=false;
register_shutdown_function(static function()use(&$finished):void{if(!$finished){fwrite(STDERR,"BCC media view: a non-canonical id reached a file\n");exit(1);}});
foreach([$image.'junk','-'.$image,'0','',' '.$image,$image.' ','0'.$image,'+'.$image,$image.'.0',$image."\n",str_repeat('9',30),[(string)$image]] as $bad){
    $_GET=['id'=>$bad];ok($denied()===[404,''],'404 for id '.var_export($bad,true));
}
// A canonical id goes on to the lookup (this stub has no database, so reaching it throws).
$_GET=['id'=>(string)$image];$looked=false;
ob_start();try{Admin::media();}catch(Died){}catch(Throwable){$looked=true;}ob_end_clean();
ok($looked,'a canonical id is looked up');
$finished=true;
echo "BCC media view: OK\n";
