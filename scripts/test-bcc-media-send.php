<?php
// The team attaches a photo or a video in Chats: composer, admin action, thread and unconfirmed list.
declare(strict_types=1);
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
define('WP_CONTENT_DIR',sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-send-'.bin2hex(random_bytes(6)));
mkdir(WP_CONTENT_DIR);
$tmp=WP_CONTENT_DIR.'/upload';
register_shutdown_function(static function()use($tmp):void{$root=WP_CONTENT_DIR.'/bakata-private-media';foreach(glob($root.'/{,.}[!.]*',GLOB_BRACE)?:[] as $f)@unlink($f);@rmdir($root);@unlink($root);@unlink($tmp);@rmdir(WP_CONTENT_DIR);});
final class Died extends RuntimeException {}
final class Redirected extends RuntimeException {}
foreach(['esc_html','esc_attr','esc_textarea'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return str_replace('&','&#038;',(string)$s);} function admin_url($p=''){return '/wp-admin/'.$p;}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '<input type="hidden" name="'.$n.'" value="NONCE-'.$a.'"/>';} function wp_create_nonce($a){return 'NONCE-'.$a;}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));}
function sanitize_text_field($s){return trim(strip_tags((string)$s));}
function wp_unslash($v){return $v;} function absint($v){return abs((int)$v);} function selected($a,$b,$e=true){return $a==$b?' selected':'';}
function get_users($a=[]){return [];} function get_current_user_id(){return 7;} function get_option($k,$v=false){return $v;}
$GLOBALS['can']=true;$GLOBALS['nonce']=true;$GLOBALS['limit']=64*1048576;
function wp_max_upload_size(){return $GLOBALS['limit'];}
function current_user_can($c){return $GLOBALS['can']&&$c==='manage_woocommerce';}
function check_admin_referer($a){if(!$GLOBALS['nonce']||$a!=='bcc_reply')throw new Died('nonce',403);return 1;}
function wp_die($m='',$t='',$a=[]){throw new Died((string)$m,(int)($a['response']??500));}
function wp_safe_redirect($u){throw new Redirected($u);}
// The only upload the handler may read is one PHP itself received.
$GLOBALS['uploaded']=[];
eval('namespace Bakata\Core\WhatsApp; function is_uploaded_file(string $p): bool { return in_array($p,$GLOBALS["uploaded"],true); }');
foreach(glob($d.'src/Intelligence/Admin*.php') as $x)require_once $x;
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Admin,AdminViews,Config,Migrator,PdoDb,Store,SystemClock};
function ok(bool $c,string $l){if(!$c){fwrite(STDERR,"BCC media send: $l\n");exit(1);}}
$log=(string)tempnam(sys_get_temp_dir(),'bcc-log');ini_set('error_log',$log);register_shutdown_function(static fn()=>@unlink($log));

// The handler builds its own store from WordPress: $wpdb over the same SQLite database the test reads.
if(!defined('ARRAY_A'))define('ARRAY_A','ARRAY_A');
final class Wpdb
{
    public string $prefix='wp_';public int $insert_id=0;public string $last_error='';
    public function __construct(private PDO $pdo){}
    public function prepare(string $sql,string $value):string{return $this->pdo->quote($value);}
    private static function sqlite(string $sql):string{return str_replace([' FOR UPDATE','INSERT IGNORE','START TRANSACTION'],['','INSERT OR IGNORE','BEGIN'],$sql);}
    public function query(string $sql):int
    {
        if(str_starts_with($sql,'CREATE TABLE'))return 0; // the schema is already there
        $n=(int)$this->pdo->exec(self::sqlite($sql));if(str_starts_with($sql,'INSERT'))$this->insert_id=(int)$this->pdo->lastInsertId();return $n;
    }
    public function get_results(string $sql,string $mode):array
    {
        if(str_contains($sql,'GET_LOCK')||str_contains($sql,'RELEASE_LOCK'))return [['l'=>1]];
        return $this->pdo->query(self::sqlite($sql))->fetchAll(PDO::FETCH_ASSOC);
    }
}
$pdo=new PDO('sqlite::memory:');$db=new PdoDb($pdo);$clock=new SystemClock();$cfg=new Config([],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$store=new Store($db,$clock,$cfg);
$GLOBALS['wpdb']=new Wpdb($pdo);

$contact=$store->contact('CO.send','573001234567','Ana');$conversation=$store->conversation((int)$contact['id']);$chat=(int)$conversation['id'];
$fresh=static function()use($db,$contact):void{$db->update('contacts',['last_inbound_at'=>time()-60],['id'=>(int)$contact['id']]);};$fresh();
$store->setMode($chat,'human',7,'t');$root=WP_CONTENT_DIR.'/bakata-private-media';
$state=static function()use($db,$root):array{$n=[];foreach(['outbox','messages','media_files'] as $t)$n[$t]=(int)$db->one('SELECT COUNT(*) n FROM '.$db->table($t))['n'];$n['files']=count(array_filter(glob($root.'/*')?:[],static fn(string $f):bool=>preg_match('/\/[a-f0-9]{32}\z/',$f)===1));return $n;};
$none=Admin::filters([]);

// ---------------------------------------------------------------- composer (S1, S5)
$form=AdminViews::replyForm(['mode'=>'human'],$chat);
ok(str_contains($form,'enctype="multipart/form-data"'),'the composer sends files');
ok(str_contains($form,'action="/wp-admin/admin-post.php?action=bakata_bcc_reply&#038;conversation_id='.$chat.'&#038;_wpnonce=NONCE-bcc_reply"'),'action, chat and nonce survive a body PHP throws away');
ok(str_contains($form,'name="action" value="bakata_bcc_reply"')&&str_contains($form,'<input type="hidden" name="_wpnonce" value="NONCE-bcc_reply"/>'),'and are still in the body');
ok(preg_match('/<label for="wa-file">Foto o video \(opcional\)<\/label>/',$form)===1&&preg_match('/<input id="wa-file" type="file" name="attachment" accept="image\/jpeg,image\/png,video\/mp4"[^>]*aria-describedby="wa-file-help"/',$form)===1,'a labelled file field');
ok(str_contains($form,'JPG o PNG hasta 5 MB, o video MP4 hasta 16 MB')&&str_contains($form,'MOV')&&str_contains($form,'HEIC')&&str_contains($form,'1.024'),'it says what is accepted');
ok(preg_match('/<textarea id="wa-body" name="body"[^>]*maxlength="4096"/',$form)===1&&preg_match('/<textarea[^>]*\srequired/',$form)===0,'without JavaScript a file can go without caption');
ok(!str_contains($form,'El servidor hoy'),'no server warning when it takes the biggest file');
// The file field lives in a native disclosure behind a round button, so it opens without JavaScript; the chosen file can be removed.
ok(preg_match('/<details class="bk-wa-plus"[^>]*><summary aria-label="Adjuntar foto o video"[^>]*>.*?<input id="wa-file" type="file".*?id="wa-file-help".*?<\/details>/s',$form)===1,'the attach button holds the file field and its limits');
ok(preg_match('/<div class="bk-wa-preview" data-wa-preview hidden><img data-wa-thumb alt="" hidden[^>]*\/?>.*?role="status" data-wa-picked.*?<button type="button"[^>]*data-wa-drop/s',$form)===1,'a removable preview of the chosen file');
ok(preg_match('/<button type="submit" class="[^"]*bk-wa-send[^"]*" title="Enviar">.*?<span>Enviar<\/span><\/button>/s',$form)===1,'the round send button keeps its name');
$GLOBALS['limit']=2*1048576;ok(str_contains(AdminViews::replyForm(['mode'=>'human'],$chat),'El servidor hoy solo acepta archivos de hasta 2 MB.'),'a lower server limit is shown');$GLOBALS['limit']=64*1048576;
ok(str_contains(AdminViews::chat($store,$cfg,$chat,$none),'type="file"'),'offered while a text reply is');
$db->update('contacts',['last_inbound_at'=>time()-90000],['id'=>(int)$contact['id']]);ok(!str_contains(AdminViews::chat($store,$cfg,$chat,$none),'type="file"'),'not outside the 24 h window');$fresh();
$store->setMode($chat,'ai',null,'t');ok(!str_contains(AdminViews::chat($store,$cfg,$chat,$none),'type="file"'),'not while the AI attends');$store->setMode($chat,'human',7,'t');

// ---------------------------------------------------------------- the admin action
$token=0;
$file=static function(string $bytes,int $error=UPLOAD_ERR_OK,bool $received=true)use($tmp):array{file_put_contents($tmp,$bytes);$GLOBALS['uploaded']=$received?[$tmp]:[];
    return ['attachment'=>['name'=>'cualquiera.mov','type'=>'text/plain','tmp_name'=>$error===UPLOAD_ERR_OK?$tmp:'','error'=>$error,'size'=>$error===UPLOAD_ERR_OK?strlen($bytes):0]];};
/** Posts the composer and returns [notice code, chat]. */
$post=static function(string $body,array $files=[],?array $fields=null)use($chat,&$token):array{
    $_SERVER['REQUEST_METHOD']='POST';$_GET=['action'=>'bakata_bcc_reply','conversation_id'=>(string)$chat];$_FILES=$files;
    $_POST=$fields??['action'=>'bakata_bcc_reply','conversation_id'=>(string)$chat,'body'=>$body,'submission_id'=>sprintf('%032x',++$token)];
    try{Admin::reply();}catch(Redirected $r){parse_str((string)parse_url($r->getMessage(),PHP_URL_QUERY),$q);return [(string)($q['bcc_notice']??''),(int)($q['conversation_id']??0)];}
    finally{$_POST=$_FILES=$_GET=[];}
    return ['no redirect',0];
};
$notice=static function(string $code)use($store,$cfg,$chat,$none):string{$_GET['bcc_notice']=$code;$html=AdminViews::chat($store,$cfg,$chat,$none);unset($_GET['bcc_notice']);
    return preg_match('/data-wa-notice="'.preg_quote($code,'/').'"><p>(.*?)<\/p>/s',$html,$m)===1?html_entity_decode($m[1]):'';};
$last=static fn():array=>$db->one('SELECT * FROM '.$db->table('outbox').' ORDER BY id DESC LIMIT 1');

// Text without a file behaves as before, with an empty file field or none at all.
foreach([[],$file('',UPLOAD_ERR_NO_FILE)] as $files){
    $before=$state();ok($post('Hola',$files)===['reply_sent',$chat],'text is queued');
    ok($state()===['outbox'=>$before['outbox']+1,'messages'=>$before['messages']+1]+$before&&$last()['kind']==='text','one text, no file');
}
$before=$state();ok($post('  ')===['reply_invalid',$chat]&&$state()===$before,'an empty text is still refused');

$jpeg="\xFF\xD8\xFF\xC0\x00\x0B\x08\x00\x01\x00\x01\x01\x01\x11\x00\xFF\xDA\x00\x08\x01\x01\x00\x00\x3F\x00synthetic\xFF\xD9";$mp4="\0\0\0\x10ftypisom\0\0\0\0\0\0\0\x2cmoov\0\0\0\x24trak\0\0\0\x1cmdia\0\0\0\x14hdlr\0\0\0\0\0\0\0\0vide\0\0\0\0mdatframes";
$before=$state();ok($post(' Mira <b>esto</b> ',$file($jpeg))===['reply_sent',$chat],'a photo is queued');
ok($state()===['outbox'=>$before['outbox']+1,'messages'=>$before['messages']+1,'media_files'=>$before['media_files']+1,'files'=>$before['files']+1]&&$last()['kind']==='image','one photo stored and queued');
$photo=(int)$db->one('SELECT MAX(message_id) n FROM '.$db->table('media_files'))['n'];
$before=$state();ok($post('',$file($mp4))===['reply_sent',$chat]&&$last()['kind']==='video'&&$state()['messages']===$before['messages']+1,'a video goes without caption');
$video=(int)$db->one('SELECT MAX(message_id) n FROM '.$db->table('media_files'))['n'];

// Rejected uploads: a clear message, and nothing stored, queued or sent (the caption does not go out alone).
$big=str_pad($jpeg,5*1048576+1,'x');
$cases=[
    'reply_file_too_big'=>[[$file('',UPLOAD_ERR_INI_SIZE),$file('',UPLOAD_ERR_FORM_SIZE),$file(str_pad($mp4,16*1048576+1,'x'))],'Fotos hasta 5 MB y videos hasta 16 MB'],
    'reply_upload_partial'=>[[$file('',UPLOAD_ERR_PARTIAL)],'incompleto'],
    'reply_upload_failed'=>[[$file('',UPLOAD_ERR_NO_TMP_DIR),$file('',UPLOAD_ERR_CANT_WRITE),$file('',UPLOAD_ERR_EXTENSION),$file($jpeg,UPLOAD_ERR_OK,false),
        ['attachment'=>['name'=>['a'],'tmp_name'=>['b'],'error'=>[0],'size'=>[1]]]],'no pudo recibir'],
    'reply_empty_file'=>[[$file('')],'vacío'],
    'reply_unsupported_type'=>[[$file("\0\0\0\x14ftypqt  moov"),$file("\0\0\0\x18ftypheic....")],'fotos JPG o PNG y videos MP4'],
    'reply_image_too_large'=>[[$file($big)],'más de 5 MB'],
    'reply_damaged_file'=>[[$file(substr($jpeg,0,-2))],'incompleto o dañado'],
];
foreach($cases as $code=>[$uploads,$say]){
    foreach($uploads as $i=>$upload){
        if($upload['attachment']['tmp_name']===$tmp){$bytes=match($code){'reply_file_too_big'=>str_pad($mp4,16*1048576+1,'x'),'reply_image_too_large'=>$big,'reply_empty_file'=>'','reply_damaged_file'=>substr($jpeg,0,-2),
            'reply_unsupported_type'=>$i===0?"\0\0\0\x14ftypqt  moov":"\0\0\0\x18ftypheic....",default=>$jpeg};file_put_contents($tmp,$bytes);$GLOBALS['uploaded']=$code==='reply_upload_failed'?[]:[$tmp];}
        $before=$state();ok($post('pie',$upload)===[$code,$chat]&&$state()===$before,"$code #$i queues nothing");
    }
    ok(str_contains($notice($code),$say)&&str_starts_with($notice($code),'No se envió'),"$code says why: ".$notice($code));
}
$before=$state();ok($post('',$file(str_pad($mp4,16*1048576,'x')))[0]==='reply_sent'&&$state()['files']===$before['files']+1,'exactly 16 MB of video is taken');
$before=$state();ok($post(str_repeat('a',1025),$file($jpeg))===['reply_caption_too_long',$chat]&&$state()===$before&&str_contains($notice('reply_caption_too_long'),'1.024'),'a long caption');
$before=$state();ok($post(str_repeat('🐶',1025),$file($jpeg))===['reply_caption_too_long',$chat]&&$state()===$before,'a long supplementary-plane caption');
$before=$state();ok($post(str_repeat('🐶',1024),$file($jpeg))===['reply_sent',$chat]&&$state()['files']===$before['files']+1,'1024 supplementary-plane characters are taken');
$before=$state();ok($post("\xC3\x28",$file($jpeg))===['reply_caption_invalid',$chat]&&$state()===$before&&$notice('reply_caption_invalid')!=='','an unreadable caption');
$GLOBALS['limit']=2*1048576;
ok(str_contains($notice('reply_file_too_big'),'lo que el servidor acepta hoy (2 MB)'),'the error names the lower server limit');

// post_max_size: PHP hands over nothing. Same guards, a clear message, nothing done.
$_SERVER['CONTENT_LENGTH']='20000000';
$before=$state();ok($post('',[],[])===['reply_file_too_big',$chat]&&$state()===$before,'an overflowing body is explained in its chat');
$refused=static function()use($post):int{try{$post('',[],[]);}catch(Died $e){$_POST=$_FILES=$_GET=[];return $e->getCode();}return 0;};
$GLOBALS['can']=false;ok($refused()===403,'capability still required');$GLOBALS['can']=true;
$GLOBALS['nonce']=false;ok($refused()===403,'nonce still required');$GLOBALS['nonce']=true;
unset($_SERVER['CONTENT_LENGTH']);$GLOBALS['limit']=64*1048576;

// The chat stopped allowing replies, or cannot keep the file.
$refusal=static function(string $code,string $say)use($post,$file,$jpeg,$state,$notice,$chat):void{$before=$state();ok($post('',$file($jpeg))===[$code,$chat]&&$state()===$before,"$code queues nothing");ok(str_contains($notice($code),$say),"$code message");};
$db->update('contacts',['last_inbound_at'=>time()-90000],['id'=>(int)$contact['id']]);$refusal('reply_outside_service_window','24 h');$fresh();
$store->setMode($chat,'ai',null,'t');$refusal('reply_not_in_human_mode','toma el chat');$store->setMode($chat,'human',7,'t');
$db->update('conversations',['status'=>'closed'],['id'=>$chat]);$refusal('reply_closed','cerrado');$db->update('conversations',['status'=>'open'],['id'=>$chat]);
$before=$state();$r=$post('',$file($jpeg),['conversation_id'=>'999999','body'=>'','submission_id'=>str_repeat('e',32)]);ok($r[0]==='reply_gone'&&$state()===$before&&str_contains($notice('reply_gone'),'ya no existe'),'a chat that is gone');
foreach(['reply_no_space'=>'no hay espacio','reply_storage_failed'=>'no pudo guardar'] as $code=>$say)ok(str_contains($notice($code),$say),"$code message");
rename($root,$root.'-off');file_put_contents($root,'');
$before=$state();ok($post('',$file($jpeg))===['reply_storage_failed',$chat]&&$state()===$before,'a folder that cannot be written');
unlink($root);rename($root.'-off',$root);

// ---------------------------------------------------------------- thread and unconfirmed list (S1, S2)
$page=AdminViews::chat($store,$cfg,$chat,$none);
$of=static function(int $id)use(&$page):string{ok(preg_match('#<article [^>]*data-id="'.$id.'">(.*?)</article>#s',$page,$m)===1,"message $id is on screen");return $m[1];};
$url=static fn(int $id):string=>'/wp-admin/admin-post.php?action=bakata_bcc_media&#038;id='.$id.'&#038;_wpnonce=NONCE-bcc_media';
ok(str_contains($of($photo),'<img src="'.$url($photo).'" alt="Imagen enviada por el equipo"')&&str_contains($of($photo),'Mira &lt;b&gt;esto&lt;/b&gt;')&&!str_contains($of($photo),'todavía no muestra'),'a sent photo is shown');
ok(str_contains($of($video),'<video controls playsinline preload="metadata" src="'.$url($video).'"')&&!str_contains($of($video),'todavía no muestra'),'a sent video plays');
$sent=$db->one('SELECT file FROM '.$db->table('media_files').' WHERE message_id=?',[$photo])['file'];unlink($root.'/'.$sent);
$page=AdminViews::chat($store,$cfg,$chat,$none);ok(str_contains($of($photo),'El archivo no está disponible.')&&!str_contains($of($photo),'<img'),'a lost sent photo says so');
$db->exec('UPDATE '.$db->table('outbox')." SET status='ambiguous' WHERE kind IN ('image','video','text')");
$list=AdminViews::ambiguous($store,$cfg);ok(str_contains($list,'<strong>Foto #')&&str_contains($list,'<strong>Video #')&&str_contains($list,'<strong>Mensaje de texto #'),'unconfirmed sends are named by what they are');
echo "BCC media send: OK\n";
