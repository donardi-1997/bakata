<?php
// WA-14: what the team writes in the WhatsApp Business app shows in Chats. Signed webhook -> worker -> thread.
declare(strict_types=1);
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
define('WP_CONTENT_DIR',sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-echo-'.bin2hex(random_bytes(6)));
mkdir(WP_CONTENT_DIR);
register_shutdown_function(static function():void{$root=WP_CONTENT_DIR.'/bakata-private-media';foreach(glob($root.'/{,.}[!.]*',GLOB_BRACE)?:[] as $f)@unlink($f);@rmdir($root);@rmdir(WP_CONTENT_DIR);});
foreach(['esc_html','esc_attr','esc_textarea'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return str_replace('&','&#038;',(string)$s);} function admin_url($p=''){return '/wp-admin/'.$p;}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '';} function wp_create_nonce($a){return 'NONCE-'.$a;}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));}
function sanitize_text_field($s){return trim(strip_tags((string)$s));}
function wp_unslash($v){return $v;} function absint($v){return abs((int)$v);} function selected($a,$b,$e=true){return $a==$b?' selected':'';}
function get_users($a=[]){return [];} function get_current_user_id(){return 7;} function get_option($k,$v=false){return $v;}
final class WP_REST_Response{public function __construct(public mixed $data=null,public int $status=200){}}
final class WP_Error{public function __construct(public string $code='',public string $message='',public array $data=[]){}}
foreach(glob($d.'src/Intelligence/Admin*.php') as $x)require_once $x;
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Admin,AdminViews,Agent,AgentProvider,BudgetGuard,CircuitBreaker,Dispatcher,Sender,SendResult,Config,FixedClock,Inbox,InboundProcessor,Marketing,MediaLibrary,MediaSource,Migrator,PdoDb,Policy,Presenter,Privacy,Rest,Satisfaction,Store,Worker,WorkflowEngine,WorkflowNotifier,WorkflowStore};
function ok(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC echoes: $l\n");exit(1);}}

final class Notifier implements WorkflowNotifier{public function notify(int $userId,string $subject,string $body,int $conversationId=0): bool{return true;}}
final class Ai implements AgentProvider{public int $calls=0;public function answer(array $context,string $input,array $facts): array{$this->calls++;return ['text'=>'IA: '.$input];}}
final class Source implements MediaSource
{
    public int $asked=0;
    public function media(string $mediaId): array{$this->asked++;return ['url'=>'https://lookaside.fbsbx.com/x','mime_type'=>['7770002'=>'video/mp4','7770003'=>'application/pdf','7770004'=>'audio/ogg','7770005'=>'image/webp'][$mediaId]??'image/jpeg','sha256'=>hash('sha256','foto'),'file_size'=>4];}
    public function download(array $media): string{return 'foto';}
}

/** Breaks the commit that deletes a message: before it (a rollback) or right after it (the worker stops). */
final class Dies extends PDO
{
    public string $armed='';
    public function commit(): bool
    {
        if($this->armed===''||!$this->query("SELECT COUNT(*) FROM wp_bcc_messages WHERE type='revoked'")->fetchColumn())return parent::commit();
        $when=$this->armed;$this->armed='';
        if($when==='before')throw new RuntimeException('commit failed');
        parent::commit();throw new Error('worker stopped');
    }
}

const NOW=1700000000;
$env=static function(?PDO $pdo=null,array $options=[]):array{
    $db=$pdo?new PdoDb($pdo):PdoDb::memory();$clock=new FixedClock(NOW);
    $config=new Config($options+['phone_number_id'=>'111222333'],static fn(string $n):?string=>['HASH_KEY'=>'k','APP_SECRET'=>'s','VERIFY_TOKEN'=>'v'][$n]??null);
    (new Migrator($db))->migrate();$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $flows=new WorkflowStore($store);$engine=new WorkflowEngine($store,$policy,$config,$clock,new Notifier());$ai=new Ai();
    $inbound=new InboundProcessor($store,$config,$policy,new Agent($ai,$config,$store),null,new Satisfaction($store),$engine,new Marketing($store,$policy,$config,$clock));
    $worker=new Worker($store,$inbound,null,$clock,$engine);$rest=new Rest($config,$store,$inbound);
    return compact('db','clock','config','store','policy','flows','ai','worker','rest');
};
/** Posts one signed webhook with the given changes and answers how many events were new. */
function post(array $e,array ...$changes): int
{
    $raw=json_encode(['object'=>'whatsapp_business_account','entry'=>[['id'=>'1','changes'=>$changes]]],JSON_THROW_ON_ERROR);
    $request=new class($raw){public function __construct(private string $raw){}public function get_method(){return 'POST';}public function get_body(){return $this->raw;}public function get_header($n){return 'sha256='.hash_hmac('sha256',$this->raw,'s');}};
    $response=$e['rest']->webhook($request);ok($response instanceof WP_REST_Response&&$response->status===200,'the webhook is accepted');
    return $response->data['accepted'];
}
function work(array $e): void{$run=$e['worker']->run(50);ok(($run['errors']??[])===[]&&$run['inbox_failed']===0,'clean worker pass: '.json_encode($run));}
function change(string $field,string $list,array $items,string $phoneId='111222333'): array
{ return ['field'=>$field,'value'=>['messaging_product'=>'whatsapp','metadata'=>['phone_number_id'=>$phoneId],$list=>$items]]; }
function echoed(string $id,string $type,array $object=[],array $to=['to'=>'573001112233']): array
{ return ['from'=>'573009998877','id'=>$id,'timestamp'=>(string)NOW,'type'=>$type]+$to+($object===[]?[]:[$type=>$object]); }
function echoes(array ...$items): array{return change('smb_message_echoes','message_echoes',$items);}
function customer(string $id,string $text,string $from='573001112233'): array
{ return change('messages','messages',[['from'=>$from,'id'=>$id,'timestamp'=>(string)NOW,'type'=>'text','text'=>['body'=>$text]]]); }
function rows(array $e,string $table): array{return $e['db']->all('SELECT * FROM '.$e['db']->table($table).' ORDER BY id');}
function thread(array $e,int $chat): string{return AdminViews::chat($e['store'],$e['config'],$chat,Admin::filters([]));}
function listing(array $e): string{return AdminViews::rows((new Inbox($e['store']))->rows(Admin::filters([]),7),Admin::filters([]),0,Presenter::fromConfig($e['config'],NOW),[],true);}
function article(array $e,int $chat,int $message): string{ok(preg_match('#<article [^>]*data-id="'.$message.'">(.*?)</article>#s',thread($e,$chat),$m)===1,"message $message is on screen");return $m[1];}
$flow=static function(array $e,string $trigger):void{
    $id=$e['flows']->save(null,$trigger,['version'=>1,'nodes'=>[['id'=>'n1','type'=>$trigger,'x'=>1,'y'=>1,'config'=>[]],['id'=>'n2','type'=>'action.reply','x'=>200,'y'=>1,'config'=>['text'=>'Bienvenida']]],'edges'=>[['from'=>'n1','out'=>'main','to'=>'n2']]],'wp:1',1);
    ok($e['flows']->setActive($id,true,'wp:1')===[],'automation is active');
};

// ---------------------------------------------------------------- S1, S2, S3: a chat that starts on the phone
$e=$env();$flow($e,'trigger.message');$flow($e,'trigger.conversation');
ok(post($e,echoes(echoed('wamid.E1','text',['body'=>'STOP'])))===1,'the echo is stored');work($e);
$m=rows($e,'messages');$c=rows($e,'conversations');$p=rows($e,'contacts');
ok(count($m)===1&&$m[0]['direction']==='out'&&$m[0]['body']==='STOP'&&$m[0]['wamid']==='wamid.E1','one outgoing message');
ok(count($c)===1&&$c[0]['status']==='open'&&$c[0]['mode']==='human'&&(int)$c[0]['unread']===0,'a new chat, held by a person, nothing unread');
ok($p[0]['last_inbound_at']===null&&$p[0]['phone_last4']==='2233','the 24 h window does not start');
ok(!$e['policy']->isSuppressed($p[0],'marketing')&&$e['ai']->calls===0&&rows($e,'workflow_runs')===[]&&rows($e,'outbox')===[]&&rows($e,'consents')===[],'no opt-out, AI, automation or send');
ok(!str_contains((string)rows($e,'inbox')[0]['payload'],'573001112233'),'the receipt keeps no plain phone');
$chat=(int)$c[0]['id'];$one=article($e,$chat,(int)$m[0]['id']);
ok(str_contains($one,'>Desde el celular</p>')&&str_contains($one,'STOP')&&!str_contains($one,'bk-wa-state'),'labelled as sent from the phone, with no invented delivery state');
ok(str_contains(listing($e),'Desde el celular: ')&&!str_contains(listing($e),'Por responder'),'the list says so and nobody is waiting');
ok(post($e,echoes(echoed('wamid.E1','text',['body'=>'STOP'])))===0,'redelivery is not a new event');
// Even once the receipt was purged, and after the chat went back to the AI.
$e['db']->exec('DELETE FROM '.$e['db']->table('inbox'));$e['store']->setMode($chat,'ai',null,'wp:1');
post($e,echoes(echoed('wamid.E1','text',['body'=>'STOP'])));work($e);
ok(count(rows($e,'messages'))===1&&rows($e,'conversations')[0]['mode']==='ai','redelivery changes nothing');
// A status for an echo shows nothing and changes nothing.
$before=rows($e,'messages');post($e,change('messages','statuses',[['id'=>'wamid.E1','status'=>'delivered','timestamp'=>(string)NOW,'recipient_id'=>'573001112233']]));work($e);
ok(rows($e,'messages')===$before,'a status for an echo leaves the message alone');
ok(post($e,change('smb_message_echoes','message_echoes',[echoed('wamid.other','text',['body'=>'x'])],'999'))===0,'another phone number is ignored');

// ---------------------------------------------------------------- S2, S3: a customer who was waiting
$e=$env();post($e,customer('wamid.C1','¿Tienen envíos?'));work($e);
$contact=rows($e,'contacts')[0];$chat=(int)rows($e,'conversations')[0]['id'];$calls=$e['ai']->calls;$flow($e,'trigger.message');
$e['clock']->advance(600);
post($e,echoes(echoed('wamid.E2','text',['body'=>'Sí, a todo el país'])));work($e);
$c=rows($e,'conversations')[0];
ok((int)$c['unread']===1&&rows($e,'contacts')[0]['last_inbound_at']===$contact['last_inbound_at']&&$e['ai']->calls===$calls,'unread, window and AI are untouched');
ok($c['mode']==='human'&&(new Inbox($e['store']))->counts(7)['waiting']===0,'no longer waiting, held by a person');
post($e,customer('wamid.C2','gracias'));work($e);
ok($e['ai']->calls===$calls&&!in_array('workflow',array_column(rows($e,'messages'),'author'),true),'AI and automations stay quiet while held');
$e['store']->setMode($chat,'paused',null,'wp:1');post($e,echoes(echoed('wamid.E3','text',['body'=>'Con gusto'])));work($e);
ok(rows($e,'conversations')[0]['mode']==='paused','a paused chat stays paused');
$e['store']->closeConversation($chat,'wp:1');post($e,echoes(echoed('wamid.E4','text',['body'=>'Hola de nuevo'])));work($e);
$c=rows($e,'conversations');ok(count($c)===2&&$c[0]['status']==='closed'&&$c[0]['mode']==='paused'&&$c[1]['status']==='open'&&$c[1]['mode']==='human','a closed chat stays closed');

// A "customer is waiting" automation that already started gives up once the phone answered.
$e=$env();
$id=$e['flows']->save(null,'espera',['version'=>1,'nodes'=>[['id'=>'n1','type'=>'trigger.waiting','x'=>1,'y'=>1,'config'=>['minutes'=>5]],['id'=>'n2','type'=>'logic.wait','x'=>200,'y'=>1,'config'=>['amount'=>10,'unit'=>'minutes']],['id'=>'n3','type'=>'action.reply','x'=>400,'y'=>1,'config'=>['text'=>'Ya casi']]],
    'edges'=>[['from'=>'n1','out'=>'main','to'=>'n2'],['from'=>'n2','out'=>'main','to'=>'n3']]],'wp:1',1);
ok($e['flows']->setActive($id,true,'wp:1')===[],'waiting automation is active');
post($e,customer('wamid.W1','hola?'));work($e);$e['clock']->advance(360);work($e);
ok(array_column($e['flows']->runs($id),'status')===['waiting'],'the run is in its wait');
post($e,echoes(echoed('wamid.W2','text',['body'=>'Aquí estoy'])));$e['clock']->advance(900);work($e);work($e);
ok(rows($e,'outbox')===[]&&array_column($e['flows']->runs($id),'status')===['cancelled'],'it does not write after the phone answered');

// A BSUID-only echo, and a batch of two.
$e=$env();ok(post($e,echoes(echoed('wamid.B1','text',['body'=>'uno'],['to_user_id'=>'CO.ana']),echoed('wamid.B2','text',['body'=>'dos'],['to_user_id'=>'CO.ana'])))===2,'both echoes of a batch');work($e);
ok(count(rows($e,'contacts'))===1&&rows($e,'contacts')[0]['bsuid']==='CO.ana'&&count(rows($e,'messages'))===2&&count(rows($e,'conversations'))===1,'same chat by BSUID');

// ---------------------------------------------------------------- S1: already sent from Bakatá
$e=$env();post($e,customer('wamid.C1','hola'));work($e);
$row=$e['store']->enqueue('op:1',1,'service','text',['text'=>['body'=>'desde el panel']],'human',null,1,'sent');
$e['store']->addMessage($e['store']->conversationById(1),'out','text','desde el panel','human',null,null,(int)$row['id'],'sent');
$e['db']->update('outbox',['wamid'=>'wamid.panel'],['id'=>(int)$row['id']]);$e['store']->setMode(1,'ai',null,'wp:1');
$before=[rows($e,'messages'),rows($e,'conversations')];
post($e,echoes(echoed('wamid.panel','text',['body'=>'desde el panel'])));work($e);
ok([rows($e,'messages'),rows($e,'conversations')]===$before,'an echo of a Bakatá send adds nothing');

// ---------------------------------------------------------------- S4: files and unknown types
$e=$env();
$kinds=['image'=>'image/jpeg','video'=>'video/mp4','document'=>'application/pdf','audio'=>'audio/ogg','sticker'=>'image/webp'];
$n=0;foreach($kinds as $type=>$mime)post($e,echoes(echoed('wamid.F'.$type,$type,['id'=>'777000'.(++$n),'mime_type'=>$mime]+($type==='image'?['caption'=>'la foto']:[]))));
post($e,echoes(echoed('wamid.U','hologram',['x'=>1])));work($e);
$files=rows($e,'media_files');ok(count($files)===5&&array_unique(array_column($files,'status'))===['pending'],'every file is queued for download');
$source=new Source();$library=MediaLibrary::fromWordPress($e['store']);$library->run($source);
ok($source->asked===5&&array_unique(array_column(rows($e,'media_files'),'status'))===['stored'],'and downloaded by the media pass');
$m=rows($e,'messages');$html=article($e,1,(int)$m[0]['id']);
ok(str_contains($html,'<img src="/wp-admin/admin-post.php?action=bakata_bcc_media')&&str_contains($html,'la foto')&&str_contains($html,'Imagen enviada por el equipo'),'an echoed image is shown');
foreach(['video'=>'<video ','document'=>'Descargar documento','audio'=>'<audio ','sticker'=>'Descargar sticker'] as $type=>$say){$i=array_search($type,array_column($m,'type'),true);ok(str_contains(article($e,1,(int)$m[$i]['id']),$say),"an echoed $type is shown");}
$unknown=$m[5];ok($unknown['type']==='unsupported'&&str_contains(article($e,1,(int)$unknown['id']),'Mensaje que el panel no puede mostrar'),'an unknown type has a placeholder');
(new Privacy($e['store'],$e['config']))->eraseContact(1,'wp:1');
ok(rows($e,'messages')===[]&&rows($e,'media_files')===[]&&rows($e,'inbox')===[]&&!$library->has($files[0]['file']),'erasure removes echoes, receipts and files');

// ---------------------------------------------------------------- S5: delete and edit
$e=$env();
post($e,echoes(echoed('wamid.T','text',['body'=>'precio 10'])),echoes(echoed('wamid.I','image',['id'=>'7770001','mime_type'=>'image/jpeg','caption'=>'foto vieja'])));work($e);
$library=MediaLibrary::fromWordPress($e['store']);$library->run(new Source());$file=rows($e,'media_files')[0]['file'];ok($library->has($file),'stored before the delete');
$edit=static fn(string $id,string $of,array $message,int $at=NOW):array=>['timestamp'=>(string)$at]+echoed($id,'edit',['original_message_id'=>$of,'message'=>$message]);
post($e,echoes($edit('wamid.X1','wamid.T',['type'=>'text','text'=>['body'=>'precio 12']],NOW+10)));work($e);
$m=rows($e,'messages');$html=article($e,1,(int)$m[0]['id']);
ok(count($m)===2&&$m[0]['body']==='precio 12'&&str_contains($html,'precio 12')&&str_contains($html,'Editado')&&!str_contains(thread($e,1),'precio 10'),'an edit replaces the text and marks it');
ok(!str_contains(article($e,1,(int)$m[1]['id']),'Editado'),'only the edited one is marked');
post($e,echoes($edit('wamid.X0','wamid.T',['type'=>'text','text'=>['body'=>'precio 11']],NOW+5)));work($e);
ok(rows($e,'messages')[0]['body']==='precio 12','an older edit that arrives late does not win');
post($e,echoes($edit('wamid.X2','wamid.I',['type'=>'image','image'=>['caption'=>'foto nueva','id'=>'7770001']])));work($e);
ok(rows($e,'messages')[1]['body']==='foto nueva'&&str_contains(article($e,1,(int)$m[1]['id']),'<img')&&str_contains(listing($e),'foto nueva'),'an edit changes the caption and keeps the file');
$e['store']->setMode(1,'ai',null,'wp:1');
post($e,echoes(echoed('wamid.R','revoke',['original_message_id'=>'wamid.I'])));work($e);
$html=article($e,1,(int)$m[1]['id']);
ok(str_contains($html,'Se eliminó este mensaje')&&!str_contains($html,'foto nueva')&&!str_contains($html,'<img')&&!str_contains($html,'todavía no muestra'),'a deleted message says so');
ok(rows($e,'media_files')===[]&&!$library->has($file)&&rows($e,'messages')[1]['body']===null&&rows($e,'messages')[1]['media']===null,'and its file is gone');
ok(str_contains(listing($e),'Se eliminó este mensaje')&&!str_contains((string)rows($e,'conversations')[0]['last_preview'],'foto')&&rows($e,'conversations')[0]['mode']==='ai','the list shows it; deleting does not take the chat');
post($e,echoes($edit('wamid.X3','wamid.I',['type'=>'image','image'=>['caption'=>'otra']],NOW+20)));work($e);
ok(rows($e,'messages')[1]['body']===null,'a deleted message cannot be edited');
// An unknown original changes nothing, also after its retries.
$before=[rows($e,'messages'),rows($e,'conversations'),rows($e,'contacts')];
post($e,echoes(echoed('wamid.R2','revoke',['original_message_id'=>'wamid.nothing']),$edit('wamid.X4','wamid.none',['type'=>'text','text'=>['body'=>'x']])));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok([rows($e,'messages'),rows($e,'conversations'),rows($e,'contacts')]===$before&&array_column(array_slice(rows($e,'inbox'),-2),'status')===['done','awaiting'],'unknown originals change nothing; the delete is remembered and the edit waits');
// A customer message cannot be rewritten by an echo.
post($e,customer('wamid.C9','mío'));work($e);post($e,echoes(echoed('wamid.R3','revoke',['original_message_id'=>'wamid.C9'])));work($e);
ok(in_array('mío',array_column(rows($e,'messages'),'body'),true),'customer messages are left alone');
// The delete arrives before its original: it is applied once the original is there.
$e=$env();post($e,echoes(echoed('wamid.R','revoke',['original_message_id'=>'wamid.L']),echoed('wamid.L','text',['body'=>'secreto'])));work($e);
$e['clock']->advance(600);work($e);
ok(rows($e,'messages')[0]['type']==='revoked'&&rows($e,'messages')[0]['body']===null,'out of order delete is applied on retry');
// A message sent from Bakatá and deleted on the phone.
$row=$e['store']->enqueue('op:1',1,'service','text',['text'=>['body'=>'panel']],'human',null,1,'sent');
$id=$e['store']->addMessage($e['store']->conversationById(1),'out','text','panel','human',null,null,(int)$row['id'],'sent');
$e['db']->update('outbox',['wamid'=>'wamid.panel'],['id'=>(int)$row['id']]);
post($e,echoes(echoed('wamid.R4','revoke',['original_message_id'=>'wamid.panel'])));work($e);
ok(str_contains(article($e,1,$id),'Se eliminó este mensaje'),'a Bakatá send deleted on the phone is shown as deleted');
// ---------------------------------------------------------------- S5: the file goes only once the delete is committed
$image=static function(?PDO $pdo=null)use($env):array{
    $e=$env($pdo);post($e,echoes(echoed('wamid.I','image',['id'=>'7770001','mime_type'=>'image/jpeg','caption'=>'foto'])));work($e);
    $library=MediaLibrary::fromWordPress($e['store']);$library->run(new Source());$file=rows($e,'media_files')[0]['file'];ok($library->has($file),'stored before the delete');
    return [$e,$library,$file,(int)rows($e,'messages')[0]['id']];
};
$revoke=static fn():array=>echoes(echoed('wamid.R','revoke',['original_message_id'=>'wamid.I']));
$pdo=new Dies('sqlite::memory:');[$e,$library,$file,$message]=$image($pdo);
$pdo->armed='before';post($e,$revoke());$e['worker']->run(50);
ok($pdo->armed===''&&rows($e,'messages')[0]['type']==='image'&&rows($e,'messages')[0]['body']==='foto','a rolled back delete keeps the message');
ok(rows($e,'media_files')[0]['status']==='stored'&&$library->has($file)&&$library->response($message)!==null,'and its file');
$e['clock']->advance(600);work($e);
ok(rows($e,'messages')[0]['type']==='revoked'&&rows($e,'media_files')===[]&&!$library->has($file),'the retry deletes it');
foreach(['the retried job','the media pass','the daily sweep','the next worker pass'] as $later){
    $pdo=new Dies('sqlite::memory:');[$e,$library,$file,$message]=$image($pdo);
    $pdo->armed='after';post($e,$revoke());$e['worker']->run(50);
    ok($pdo->armed===''&&rows($e,'messages')[0]['type']==='revoked'&&$library->has($file)&&count(rows($e,'media_files'))===1,'interrupted after the commit: the cleanup is still recorded');
    $source=new Source();
    ok($library->response($message)===null&&$library->fetch($source)===null&&$source->asked===0,'meanwhile it is neither served nor downloaded');
    ok((new Inbox($e['store']))->thread(1)['messages'][0]['media_status']!=='stored'&&str_contains(article($e,1,$message),'Se eliminó este mensaje')&&!str_contains(article($e,1,$message),'<img'),'nor shown');
    if($later==='the retried job'){$e['clock']->advance(600);work($e);}
    elseif($later==='the media pass')$library->run(null);
    elseif($later==='the daily sweep')$library->sweep();
    else{$e['db']->exec('DELETE FROM '.$e['db']->table('inbox'));work($e);}
    ok(!$library->has($file)&&rows($e,'media_files')===[],"$later finishes the cleanup");
}
// Deleted while its download was travelling: nothing comes back.
$e=$env();post($e,echoes(echoed('wamid.I','image',['id'=>'7770001','mime_type'=>'image/jpeg'])));work($e);
$racing=new class(static function()use($e,$revoke):void{post($e,$revoke());work($e);}) implements MediaSource{
    public function __construct(private Closure $meanwhile){}
    public function media(string $mediaId): array{return (new Source())->media($mediaId);}
    public function download(array $media): string{($this->meanwhile)();return 'foto';}
};
$library=MediaLibrary::fromWordPress($e['store']);$file=rows($e,'media_files')[0]['file'];$library->run($racing);$library->run(null);
ok(!$library->has($file)&&rows($e,'media_files')===[],'a file deleted mid-download is not kept');

// ---------------------------------------------------------------- S5: only in the chat of the recipient
$e=$env();post($e,echoes(echoed('wamid.T','text',['body'=>'precio 10'])),echoes(echoed('wamid.B','text',['body'=>'para ana'],['to_user_id'=>'CO.ana'])),customer('wamid.C','hola','573004445566'));work($e);
$before=[rows($e,'messages'),rows($e,'conversations'),rows($e,'contacts')];
$change=static fn(string $id,string $of,array $to,string $type='revoke'):array=>echoes(echoed($id,$type,['original_message_id'=>$of]+($type==='edit'?['message'=>['type'=>'text','text'=>['body'=>'otro']]]:[]),$to));
post($e,$change('wamid.1','wamid.T',['to'=>'573004445566']),$change('wamid.2','wamid.T',['to_user_id'=>'CO.ana'],'edit'),$change('wamid.3','wamid.B',['to'=>'573001112233']),$change('wamid.4','wamid.B',['to_user_id'=>'CO.eva'],'edit'));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok([rows($e,'messages'),rows($e,'conversations'),rows($e,'contacts')]===$before,'another recipient changes nothing');
post($e,$change('wamid.5','wamid.T',['to'=>'573001112233']),$change('wamid.6','wamid.B',['to_user_id'=>'CO.ana'],'edit'));work($e);
ok(rows($e,'messages')[0]['type']==='revoked'&&rows($e,'messages')[1]['body']==='otro','the right one does, by phone or BSUID');

// ---------------------------------------------------------------- S5: the delete arrives long before its original
$e=$env();post($e,echoes(echoed('wamid.R','revoke',['original_message_id'=>'wamid.L'])));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok(rows($e,'messages')===[]&&rows($e,'conversations')===[]&&rows($e,'contacts')===[]&&array_column(rows($e,'inbox'),'status')===['done'],'nothing is shown for an unknown original');
post($e,echoes(echoed('wamid.L','image',['id'=>'7770001','mime_type'=>'image/jpeg','caption'=>'secreto'])));work($e);
$m=rows($e,'messages');
ok(count($m)===1&&$m[0]['type']==='revoked'&&$m[0]['body']===null&&$m[0]['media']===null&&rows($e,'media_files')===[],'the late original has no content and no download');
ok(str_contains(article($e,1,(int)$m[0]['id']),'Se eliminó este mensaje')&&!str_contains(thread($e,1).listing($e),'secreto'),'it shows as deleted');
post($e,echoes(echoed('wamid.R5','revoke',['original_message_id'=>'wamid.M'])),echoes(echoed('wamid.M','text',['body'=>'sigue'],['to'=>'573004445566'])));work($e);
ok(rows($e,'messages')[1]['body']==='sigue','the marker is only for that recipient');

// ---------------------------------------------------------------- S3: automations and queued AI replies after the phone took the chat
$graph=static function(array $e,string $name,array ...$steps):void{
    $nodes=[];$edges=[];
    foreach($steps as $i=>[$type,$config]){$nodes[]=['id'=>'n'.($i+1),'type'=>$type,'x'=>1+200*$i,'y'=>1,'config'=>$config];if($i)$edges[]=['from'=>'n'.$i,'out'=>'main','to'=>'n'.($i+1)];}
    $id=$e['flows']->save(null,$name,['version'=>1,'nodes'=>$nodes,'edges'=>$edges],'wp:1',1);ok($e['flows']->setActive($id,true,'wp:1')===[],"$name is active");
};
$wait=['logic.wait',['amount'=>10,'unit'=>'minutes']];
$later=static function(array $e):void{$e['clock']->advance(900);work($e);work($e);};
$closes=static function(array $e)use($graph,$wait):void{$graph($e,'cierre',['trigger.message',[]],$wait,['action.close',[]]);};
$e=$env();$closes($e);post($e,customer('wamid.C1','hola'));work($e);
post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'])));$later($e);
ok(rows($e,'conversations')[0]['status']==='open','a waiting automation does not close a chat the phone took');
post($e,customer('wamid.C2','ok'));work($e);$later($e);
ok(rows($e,'conversations')[0]['status']==='open','nor does a new one while it is held');
$e['store']->setMode(1,'human',7,'wp:1');post($e,customer('wamid.C3','sigo'));work($e);$later($e);
ok(rows($e,'conversations')[0]['status']==='open','taking it in the panel does not release it');
$e['store']->setMode(1,'ai',null,'wp:1');post($e,customer('wamid.C4','listo'));work($e);$later($e);
ok(rows($e,'conversations')[0]['status']==='closed','back with the AI, automations act again');
$e=$env();$closes($e);post($e,customer('wamid.C1','hola'));work($e);$e['store']->setMode(1,'human',7,'wp:1');$later($e);
ok(rows($e,'conversations')[0]['status']==='closed','a chat taken in the panel behaves as before');
$e=$env();$graph($e,'modo',['trigger.message',[]],$wait,['action.mode',['mode'=>'ai']],['action.tag',['operation'=>'add','tag'=>'visto']]);
post($e,customer('wamid.C1','hola'));work($e);post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'])));$later($e);
ok(rows($e,'conversations')[0]['mode']==='human'&&str_contains((string)rows($e,'contacts')[0]['tags'],'visto'),'the chat is not given back; steps outside it still happen');
// Order and shipping notices keep going out: waiting, queued or retrying, also after a second echo. The rest is cancelled.
$e=$env();$graph($e,'saludo',['trigger.message',[]],['action.reply',['text'=>'Hola']]);
$graph($e,'pedido',['trigger.order',['status'=>'processing']],$wait,['action.reply',['text'=>'Pedido {{pedido}}']]);
$graph($e,'envio',['trigger.shipping',['stage'=>'guide']],$wait,['action.reply',['text'=>'Guia {{guia}}']]);
post($e,customer('wamid.C1','hola'));work($e);$engine=new WorkflowEngine($e['store'],$e['policy'],$e['config'],$e['clock'],new Notifier());
$engine->onOrder(1,1,'processing',1000);$engine->onShipping(1,1,['guide'=>'G1','carrier'=>'X','stage'=>'guide','turn'=>1],1000);work($e);$later($e);
$e['db']->exec('UPDATE '.$e['db']->table('outbox').' SET status=? WHERE order_id=? AND id=(SELECT MIN(id) FROM '.$e['db']->table('outbox').' WHERE order_id=?)',['retry',1,1]);
$engine->onOrder(1,2,'processing',1000);work($e);
post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'])));work($e);post($e,echoes(echoed('wamid.E2','text',['body'=>'otra'])));$later($e);
ok(array_column(rows($e,'outbox'),'status')===['cancelled','retry','queued','queued'],'notices survive the echoes; the automation reply does not');
$sender=new class implements Sender{public array $texts=[];public function send(array $job,array $contact): SendResult{$this->texts[]=$job['payload']['text']['body'];return new SendResult('wamid.S'.count($this->texts),null,null);}};
(new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$sender,new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])))->run();
ok($sender->texts===['Pedido 1','Guia G1','Pedido 2'],'and they reach the sender');
// A queued AI reply.
$e=$env(null,['auto_reply'=>true]);post($e,customer('wamid.C1','precio?'));work($e);
ok(array_column(rows($e,'outbox'),'status')===['queued'],'the AI reply is queued');
post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'])));work($e);
ok(array_column(rows($e,'outbox'),'status')===['cancelled']&&str_contains(thread($e,1),'Cancelado'),'and is not sent once the phone took the chat');

// ---------------------------------------------------------------- S5: phone and BSUID of two different people
$e=$env();post($e,customer('wamid.C1','hola'),echoes(echoed('wamid.A','text',['body'=>'para uno']),echoed('wamid.B','text',['body'=>'para ana'],['to_user_id'=>'CO.ana'])));work($e);
$both=['to'=>'573001112233','to_user_id'=>'CO.ana'];$before=[rows($e,'messages'),rows($e,'conversations'),rows($e,'contacts')];
foreach(['wamid.A','wamid.B'] as $i=>$of)post($e,echoes(echoed("wamid.KE$i",'edit',['original_message_id'=>$of,'message'=>['type'=>'text','text'=>['body'=>'cruzado']]],$both)),echoes(echoed("wamid.KR$i",'revoke',['original_message_id'=>$of],$both)));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok([rows($e,'messages'),rows($e,'conversations'),rows($e,'contacts')]===$before,'conflicting recipient identifiers revoke and edit nothing');
post($e,echoes(echoed('wamid.KR9','revoke',['original_message_id'=>'wamid.Z'],$both),echoed('wamid.KE9','edit',['original_message_id'=>'wamid.Y','message'=>['type'=>'text','text'=>['body'=>'cruzado']]],$both)));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
post($e,echoes(echoed('wamid.Z','text',['body'=>'queda']),echoed('wamid.Y','text',['body'=>'igual'])));work($e);
ok(array_slice(array_column(rows($e,'messages'),'body'),-2)===['queda','igual'],'nor is anything remembered for later');

// ---------------------------------------------------------------- S3: a later customer message on a held chat
foreach(['human','paused'] as $mode)foreach(['trigger.message','trigger.conversation'] as $trigger){
    $e=$env(null,['auto_reply'=>true]);post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'])));work($e);
    if($mode==='paused')$e['store']->setMode(1,'paused',null,'wp:1');
    foreach(['reply'=>['action.reply',['text'=>'Hola']],'close'=>['action.close',[]],'mode'=>['action.mode',['mode'=>'ai']],'tag'=>['action.tag',['operation'=>'add','tag'=>'visto']]] as $name=>$step)$graph($e,$name,[$trigger,[]],$step);
    post($e,customer('wamid.C1','hola'));work($e);
    $c=rows($e,'conversations')[0];
    ok(count(rows($e,'conversations'))===1&&$c['status']==='open'&&$c['mode']===$mode&&rows($e,'outbox')===[]&&count(rows($e,'messages'))===2&&$e['ai']->calls===0,"held ($mode, $trigger): no reply, send, close or mode change");
    ok(str_contains((string)rows($e,'contacts')[0]['tags'],'visto'),'tag steps still run');
}

// ---------------------------------------------------------------- S3: the hold does not expire
$e=$env();$closes($e);post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'])));work($e);
$e['clock']->advance(3*365*86400);post($e,customer('wamid.C1','hola'));work($e);$later($e);
ok($e['store']->heldByPhone(1)&&rows($e,'conversations')[0]['status']==='open','years later the chat is still held');
$e['store']->setMode(1,'ai',null,'wp:1');ok(!$e['store']->heldByPhone(1),'returning it to the AI releases it');

// ---------------------------------------------------------------- S5: a campaign message deleted before Chats shows it
$e=$env();$e['store']->contact(null,'573001112233');
$campaign=$e['db']->insert('campaigns',['name'=>'Oferta','template'=>'oferta','language'=>'es_CO','segment'=>'{}','status'=>'planned','stats'=>'{}','created_at'=>NOW,'updated_at'=>NOW]);
$row=$e['store']->enqueue("campaign:$campaign:contact:1",1,'marketing','template',['_read'=>'oferta secreta'],'campaign',null,null,'sent');
$e['db']->update('outbox',['wamid'=>'wamid.camp'],['id'=>(int)$row['id']]);
post($e,echoes(echoed('wamid.R','revoke',['original_message_id'=>'wamid.camp'])));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok(rows($e,'messages')===[],'nothing in Chats yet');
post($e,customer('wamid.C1','hola'));work($e);
$m=rows($e,'messages');
ok($m[0]['type']==='revoked'&&$m[0]['body']===null&&str_contains(article($e,1,(int)$m[0]['id']),'Se eliminó este mensaje')&&!str_contains(thread($e,1).listing($e),'oferta secreta'),'a deleted campaign message never shows its words');

// ---------------------------------------------------------------- S5: an edit that arrives long before its original
$e=$env();
$early=static fn(string $id,string $of,string $text,int $at,array $to=['to'=>'573001112233']):array=>echoes(['timestamp'=>(string)$at]+echoed($id,'edit',['original_message_id'=>$of,'message'=>['type'=>'text','text'=>['body'=>$text]]],$to));
post($e,$early('wamid.X2','wamid.L','precio 12',NOW+10),$early('wamid.X1','wamid.L','precio 11',NOW+5),$early('wamid.X3','wamid.L','ajeno',NOW+20,['to'=>'573004445566']));
for($i=0;$i<6;$i++){work($e);$e['clock']->advance(600);}
ok(rows($e,'messages')===[]&&rows($e,'conversations')===[]&&rows($e,'contacts')===[],'an unknown original shows nothing');
post($e,echoes(echoed('wamid.L','text',['body'=>'precio 10'])));work($e);
$m=rows($e,'messages');
ok(count($m)===1&&$m[0]['body']==='precio 12'&&str_contains(article($e,1,(int)$m[0]['id']),'Editado')&&str_contains(listing($e),'precio 12'),'the waiting edit is applied to the late original');
// Bounded text, erased with the person, and dropped when the original was deleted.
post($e,$early('wamid.X4','wamid.M',str_repeat('a',9000),NOW+5,['to'=>'573004445566']));for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok(max(array_map(static fn(array $r):int=>strlen((string)$r['payload']),rows($e,'inbox')))<6000,'what waits is bounded');
$e['store']->contact(null,'573004445566');(new Privacy($e['store'],$e['config']))->eraseContact(2,'wp:1');
ok(!str_contains(Store::json(rows($e,'inbox')),'aaaa'),'erasure removes a waiting edit');
post($e,echoes(echoed('wamid.R','revoke',['original_message_id'=>'wamid.N'])),$early('wamid.X5','wamid.N','no volver',NOW+5));for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
post($e,echoes(echoed('wamid.N','text',['body'=>'secreto'])));work($e);
$m=rows($e,'messages');ok(end($m)['type']==='revoked'&&end($m)['body']===null,'a deleted original stays deleted');

// ---------------------------------------------------------------- S1: malformed recipient fields
$e=$env();$warnings=[];set_error_handler(static function(int $n,string $message) use(&$warnings):bool{$warnings[]=$message;return true;});
$bad=[];$n=0;foreach([['to_user_id'=>['x']],['to'=>['573001112233']],['to'=>'573001112233','to_user_id'=>['x']],['to_user_id'=>'CO.ana','to'=>['x']],['to_user_id'=>5]] as $to){
    $bad[]=echoed('wamid.bad'.(++$n),'text',['body'=>'x'],$to);$bad[]=echoed('wamid.badr'.$n,'revoke',['original_message_id'=>'wamid.q'],$to);
}
$new=post($e,echoes(...$bad));restore_error_handler();
ok($new===0&&$warnings===[]&&rows($e,'inbox')===[],'malformed recipients are rejected without warnings');

// ---------------------------------------------------------------- S1: an echo naming two different people is ignored
$e=$env();$e['store']->contact('CO.ana','573001112233');$e['store']->contact('CO.beto','573004445566');
$graph($e,'saludo',['trigger.message',[]],['action.reply',['text'=>'Hola']]);
post($e,customer('wamid.C1','hola','573004445566'));work($e);
ok(array_column(rows($e,'outbox'),'status')===['queued'],'a workflow reply is queued for Beto');
$state=static fn():array=>[rows($e,'contacts'),rows($e,'conversations'),rows($e,'messages'),rows($e,'outbox')];$before=$state();
post($e,echoes(echoed('wamid.E1','text',['body'=>'voy'],['to'=>'573001112233','to_user_id'=>'CO.beto'])));work($e);
ok($state()===$before&&!$e['store']->heldByPhone(2),'an echo with conflicting recipients changes nothing');

// ---------------------------------------------------------------- S1: a recipient BSUID with an invalid format
$e=$env();$warnings=[];set_error_handler(static function(int $n,string $message) use(&$warnings):bool{$warnings[]=$message;return true;});
$new=post($e,echoes(echoed('wamid.f1','text',['body'=>'x'],['to_user_id'=>'nope']),echoed('wamid.f2','text',['body'=>'x'],['to'=>'573001112233','to_user_id'=>'co.ana']),
    echoed('wamid.f3','revoke',['original_message_id'=>'wamid.q'],['to'=>'573001112233','to_user_id'=>'CO.a b'])));restore_error_handler();
ok($new===0&&$warnings===[]&&rows($e,'inbox')===[],'an invalid BSUID is rejected at normalization');

// ---------------------------------------------------------------- S5: an edit waiting for a campaign message not yet in Chats
$e=$env();$e['store']->contact(null,'573001112233');
$campaign=$e['db']->insert('campaigns',['name'=>'Oferta','template'=>'oferta','language'=>'es_CO','segment'=>'{}','status'=>'planned','stats'=>'{}','created_at'=>NOW,'updated_at'=>NOW]);
$row=$e['store']->enqueue("campaign:$campaign:contact:1",1,'marketing','template',['_read'=>'precio viejo'],'campaign',null,null,'sent');
$e['db']->update('outbox',['wamid'=>'wamid.camp'],['id'=>(int)$row['id']]);
post($e,echoes(echoed('wamid.X','edit',['original_message_id'=>'wamid.camp','message'=>['type'=>'text','text'=>['body'=>'precio nuevo']]])));
for($i=0;$i<4;$i++){work($e);$e['clock']->advance(600);}
ok(rows($e,'messages')===[]&&array_column(rows($e,'inbox'),'status')===['awaiting'],'the edit waits');
post($e,customer('wamid.C1','hola'));work($e);
$m=rows($e,'messages');
ok($m[0]['body']==='precio nuevo'&&str_contains(article($e,1,(int)$m[0]['id']),'Editado')&&!str_contains(thread($e,1),'precio viejo')&&rows($e,'inbox')[0]['status']==='done','the waiting edit applies to the campaign message');

// ---------------------------------------------------------------- S8: the name shows again when the author changes
$e=$env();post($e,customer('wamid.C1','hola'));work($e);
$panel=$e['store']->addMessage($e['store']->conversationById(1),'out','text','desde el panel','human',null,null,null,'sent');
post($e,echoes(echoed('wamid.E1','text',['body'=>'uno'])),echoes(echoed('wamid.E2','text',['body'=>'dos'])));work($e);
$grouped=static fn(int $id):bool=>preg_match('#<article class="[^"]*\bis-next\b[^"]*" data-id="'.$id.'">#',thread($e,1))===1;
[$first,$second]=array_map('intval',array_slice(array_column(rows($e,'messages'),'id'),-2));
ok(!$grouped($first)&&str_contains(article($e,1,$first),'>Desde el celular</p>'),'a phone message after a panel one is named');
ok($grouped($second)&&!$grouped($panel),'the same author in a row is named once');

// ---------------------------------------------------------------- S7: the album placeholder of the app is not a bubble
$album=static fn(string $id):array=>echoes(echoed($id,'unsupported',['type'=>'album']));
$e=$env();post($e,customer('wamid.C1','hola'));work($e);$e['clock']->advance(60);
ok(post($e,$album('wamid.AL'))===1,'the placeholder is stored');work($e);
$row=static fn(string $wamid):int=>(int)(array_column(rows($e,'messages'),'id','wamid')[$wamid]??0);
$id=$row('wamid.AL');$c=rows($e,'conversations')[0];
ok($id>0&&$c['mode']==='human'&&$e['store']->heldByPhone(1)&&(int)$c['unread']===1,'it holds the chat like any echo');
ok(!str_contains(thread($e,1),'data-id="'.$id.'"')&&!str_contains(thread($e,1),'no puede mostrar'),'and is not shown in the thread');
ok(str_contains(listing($e),'Desde el celular: </span>Álbum</span>'),'the list names it if it is the last message');
ok(post($e,$album('wamid.AL'))===0,'redelivery is not a new event');
post($e,echoes(echoed('wamid.P','image',['id'=>'7770001','mime_type'=>'image/jpeg'])));work($e);
$photo=$row('wamid.P');
ok(str_contains(article($e,1,$photo),'Imagen')&&preg_match('#<article class="[^"]*is-next[^"]*" data-id="'.$photo.'">#',thread($e,1))===0,'the files show, with their author');
// A chat that starts with the placeholder has no empty day and says there is nothing yet.
$e=$env();post($e,$album('wamid.AL'));work($e);
ok(str_contains(thread($e,1),'Todavía no hay mensajes en este chat.')&&!str_contains(thread($e,1),'bk-wa-day'),'nothing to show yet');
// Any other unsupported echo, and a customer album, keep their notice.
$e=$env();post($e,echoes(echoed('wamid.O','unsupported',['type'=>'poll_creation'])),change('messages','messages',[['from'=>'573001112233','id'=>'wamid.CA','timestamp'=>(string)NOW,'type'=>'unsupported','unsupported'=>['type'=>'album']]]));work($e);
foreach(rows($e,'messages') as $row)ok($row['type']==='unsupported'&&str_contains(article($e,1,(int)$row['id']),'Mensaje que el panel no puede mostrar'),'the notice stays for '.$row['wamid']);

echo "BCC echoes: OK\n";
