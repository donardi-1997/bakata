<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Operator.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Media.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,CloudApi,Config,Dispatcher,FakeTransport,FixedClock,HttpResponse,Migrator,Operator,PdoDb,Policy,SimulatedSender,Store,TemplateCatalog,MediaLibrary,MediaSource,Privacy};

function op(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC operator: '.$label);}
function op_throws(callable $fn,string $class,string $label):void{
    try{$fn();}catch(Throwable $e){op($e instanceof $class,$label.' wrong exception '.get_class($e));return;}
    op(false,$label.' did not throw');
}
function op_env(array $settings=[]): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config($settings+['monthly_budget_minor'=>1000000,'waba_id'=>'123456','phone_number_id'=>'999'],
        static fn(string $n):?string=>match($n){'HASH_KEY'=>'operator-key','ACCESS_TOKEN'=>'test-token',default=>null});
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);
    return compact('db','clock','config','store');
}
function op_conversation(array $e,string $bsuid,string $mode,?int $inboundAgo): array
{
    $c=$e['store']->contact($bsuid,null);$conversation=$e['store']->conversation((int)$c['id']);
    if($inboundAgo!==null)$e['db']->update('contacts',['last_inbound_at'=>$e['clock']->now()-$inboundAgo],['id'=>(int)$c['id']]);
    if($mode!=='ai')$e['store']->setMode((int)$conversation['id'],$mode,null,'test');
    return $e['store']->conversationById((int)$conversation['id']);
}

// 1. Human reply: only in human mode, only inside the 24h window, validated, idempotent on double submit.
$e=op_env();
$human=op_conversation($e,'CO.human','human',600);
$row=Operator::reply($e['store'],(int)$human['id'],"  Hola, soy Laura de Bakatá  ",'wp:7');
op($row['purpose']==='service'&&$row['kind']==='text'&&$row['status']==='queued'&&$row['source']==='human','reply enqueues a service text intent');
op(Store::decode($row['payload'])['text']['body']==='Hola, soy Laura de Bakatá','body is trimmed');
$history=$e['store']->history((int)$human['id'],10);
op(count($history)===1&&$history[0]['direction']==='out'&&$history[0]['author']==='human'&&(int)$history[0]['outbox_id']===(int)$row['id'],'reply is recorded in the conversation');
$again=Operator::reply($e['store'],(int)$human['id'],"Hola, soy Laura de Bakatá",'wp:7');
op((int)$again['id']===(int)$row['id']&&count($e['store']->history((int)$human['id'],10))===1,'double submit creates neither a second intent nor a second message');
op(!str_contains((string)json_encode($e['db']->all('SELECT detail FROM '.$e['db']->table('audit'))),'Laura'),'audit never stores the message text');
$audit=$e['db']->one('SELECT actor,action FROM '.$e['db']->table('audit').' WHERE action=?',['conversation.reply']);
op($audit!==null&&$audit['actor']==='wp:7','reply is audited with the operator');
op_throws(fn()=>Operator::reply($e['store'],(int)$human['id'],'   ','wp:7'),InvalidArgumentException::class,'blank text');
op_throws(fn()=>Operator::reply($e['store'],(int)$human['id'],str_repeat('a',Operator::MAX_TEXT+1),'wp:7'),InvalidArgumentException::class,'too long');
op_throws(fn()=>Operator::reply($e['store'],999,'hola','wp:7'),InvalidArgumentException::class,'unknown conversation');
op_throws(fn()=>Operator::reply($e['store'],(int)$human['id'],"hola \xE1\xFF mundo",'wp:7'),InvalidArgumentException::class,'malformed UTF-8 is a validation error, not a fatal JsonException');
op(count($e['store']->history((int)$human['id'],10))===1,'a malformed reply leaves no trace');
$ai=op_conversation($e,'CO.ai','ai',600);
op_throws(fn()=>Operator::reply($e['store'],(int)$ai['id'],'hola','wp:7'),DomainException::class,'AI mode conversation');
$stale=op_conversation($e,'CO.stale','human',2*86400);
op_throws(fn()=>Operator::reply($e['store'],(int)$stale['id'],'hola','wp:7'),DomainException::class,'outside the 24h window');
op(count($e['store']->history((int)$stale['id'],10))===0&&$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('outbox').' WHERE conversation_id=?',[(int)$stale['id']])['n']==0,'rejected replies leave no trace');

// 2. The queued human reply goes out through the normal gated Dispatcher.
$policy=new Policy($e['store'],$e['config'],$e['clock']);$sender=new SimulatedSender();
$dispatcher=new Dispatcher($e['store'],$policy,$e['config'],$e['clock'],$sender,new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config']));
op($dispatcher->run()['sent']===1&&$e['store']->outbox((int)$row['id'])['status']==='sent','human reply is dispatched');

// 3. Ambiguous sends are listed and can be resolved explicitly; nothing is resent unless the operator says so.
$e=op_env();$c=$e['store']->contact('CO.amb',null);
$ids=[];
foreach([1,2,3,4] as $n){
    $ids[$n]=(int)$e['store']->enqueue("amb:$n",(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test')['id'];
}
$e['store']->enqueue('queued:ok',(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test');
$e['db']->exec('UPDATE '.$e['db']->table('outbox').' SET status=? WHERE id IN (?,?,?,?)',['ambiguous',...array_values($ids)]);
$list=$e['store']->ambiguousOutbox();
op(count($list)===4&&!array_key_exists('payload',$list[0]),'ambiguous list excludes payloads');
op(Operator::resolveAmbiguous($e['store'],$ids[1],'confirmed_sent','wp:7')===true&&$e['store']->outbox($ids[1])['status']==='sent','confirmed_sent');
op(Operator::resolveAmbiguous($e['store'],$ids[2],'not_sent','wp:7')===true&&$e['store']->outbox($ids[2])['status']==='failed'&&$e['store']->outbox($ids[2])['error']==='operator_not_sent','not_sent closes as failed');
op(Operator::resolveAmbiguous($e['store'],$ids[3],'resend','wp:7')===true,'resend accepted');
$r=$e['store']->outbox($ids[3]);
op($r['status']==='queued'&&(int)$r['attempts']===0&&(int)$r['next_attempt_at']<=$e['clock']->now(),'resend requeues for immediate dispatch');
op(Operator::resolveAmbiguous($e['store'],$ids[1],'resend','wp:7')===false,'a settled row cannot be resolved again');
op(Operator::resolveAmbiguous($e['store'],$ids[4]+500,'resend','wp:7')===false,'unknown row');
op_throws(fn()=>Operator::resolveAmbiguous($e['store'],$ids[4],'delete','wp:7'),InvalidArgumentException::class,'unknown resolution');
op($e['store']->outbox($ids[4])['status']==='ambiguous','invalid resolution leaves the row untouched');
op(count($e['store']->ambiguousOutbox())===1,'only unresolved rows remain listed');
op($e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('audit').' WHERE action=?',['outbox.resolved'])['n']==3,'each resolution is audited');

// 4. Template sync upserts: a later status change reaches an already synced template.
$e=op_env();$http=new FakeTransport();$api=new CloudApi($e['config'],$http);
$tpl=static fn(string $status,string $name='order_update')=>['id'=>'1','name'=>$name,'language'=>'es_CO','status'=>$status,'category'=>'UTILITY','components'=>[['type'=>'BODY','text'=>'Pedido {{1}}']],'quality_score'=>['score'=>'GREEN']];
$http->push(new HttpResponse(200,json_encode(['data'=>[$tpl('PENDING'),$tpl('APPROVED','shipping_update')]])));
$catalog=new TemplateCatalog($e['store'],$e['config']);
op($catalog->sync($api)===2,'first sync stores two templates');
$http->push(new HttpResponse(200,json_encode(['data'=>[$tpl('APPROVED')]])));
op($catalog->sync($api)===1,'second sync reports one template');
$rows=$e['db']->all('SELECT name,status FROM '.$e['db']->table('templates').' ORDER BY name');
op(count($rows)===2,'no duplicate rows');
op($rows[0]['name']==='order_update'&&$rows[0]['status']==='APPROVED','existing template status updated by sync');
op($rows[1]['name']==='shipping_update'&&$rows[1]['status']==='APPROVED','untouched template kept');
$e['db']->exec('UPDATE '.$e['db']->table('templates').' SET reason=? WHERE name=?',['INVALID_FORMAT','order_update']);
$http->push(new HttpResponse(200,json_encode(['data'=>[$tpl('APPROVED')]])));
$catalog->sync($api);
op($e['db']->one('SELECT reason FROM '.$e['db']->table('templates').' WHERE name=?',['order_update'])['reason']==='','stale rejection reason is cleared on resync');

// 5. A form submission token (not a time bucket) makes double submits idempotent, even across a 30 s boundary;
//    a deliberate repeat from a fresh form is a new message.
$e=op_env();$conversation=op_conversation($e,'CO.token','human',600);$id=(int)$conversation['id'];
$token=bin2hex(random_bytes(16));
$e['clock']->advance(9);
$first=Operator::reply($e['store'],$id,'Un momento por favor','wp:7',$token);
$e['clock']->advance(2); // 1 s later but in the next 30 s bucket
$second=Operator::reply($e['store'],$id,'Un momento por favor','wp:7',$token);
op((int)$first['id']===(int)$second['id']&&count($e['store']->history($id,10))===1,'same submission token across a bucket boundary creates one intent and one message');
$third=Operator::reply($e['store'],$id,'Un momento por favor','wp:7',bin2hex(random_bytes(16)));
op((int)$third['id']!==(int)$first['id']&&count($e['store']->history($id,10))===2,'a fresh form with the same text is a deliberate new message');
$bad=Operator::reply($e['store'],$id,'Otro texto','wp:7','not a token!');
op((int)$bad['id']>0,'a malformed token falls back to the bucket key instead of failing');

// 6. Template sync says when it did not run because of the kill switch.
$killed=new Config(['waba_id'=>'123456','phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='HASH_KEY'?'k':null,true);
$http=new FakeTransport();
op_throws(fn()=>(new TemplateCatalog($e['store'],$killed))->sync(new CloudApi($killed,$http)),DomainException::class,'sync under kill switch');
op($http->requests===[],'no request is made under the kill switch');

// 7. WA-13: one photo or video from a chat. Same guards as a text reply, type read from the bytes, stored like a
//    received file, queued with a reference to it, and nothing at all for a rejected input.
$roots=[];
function op_wipe(string $path):void{if(is_link($path)||is_file($path)){@unlink($path);return;}if(!is_dir($path))return;foreach(scandir($path) as $n)if($n!=='.'&&$n!=='..')op_wipe($path.'/'.$n);@rmdir($path);}
register_shutdown_function(static function()use(&$roots):void{foreach($roots as $root)op_wipe($root);});
function op_media(array $e,?Closure $free=null,int $quota=MediaLibrary::QUOTA):array
{
    global $roots;
    $base=sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-send-'.bin2hex(random_bytes(6));mkdir($base);$roots[]=$base;
    $root=$base.'/bakata-private-media';
    return $e+['root'=>$root,'library'=>new MediaLibrary($e['store'],$root,$free??static fn():float=>1e12,$quota)];
}
function op_count(array $e,string $table):int{return (int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table($table))['n'];}
function op_files(array $e):array{return array_values(array_map('basename',glob($e['root'].'/*')?:[]));}
/** Runs a rejected call and checks its code and that nothing was stored, queued, recorded or audited. */
function op_rejected(array $e,callable $fn,string $class,string $code,string $label):void
{
    $state=static fn():array=>[op_count($e,'outbox'),op_count($e,'messages'),op_count($e,'media_files'),op_count($e,'audit'),op_files($e),
        $e['db']->all('SELECT * FROM '.$e['db']->table('conversations'))];
    $before=$state();
    try{$fn();}catch(Throwable $x){op($x instanceof $class&&$x->getMessage()===$code,$label.': '.get_class($x).' '.$x->getMessage());op($state()===$before,$label.' left a trace');return;}
    op(false,$label.' did not throw');
}
// Smallest files with the real structure of a photo and a video; no decoder is involved.
$sof="\xFF\xC0\x00\x0B\x08\x00\x01\x00\x01\x01\x01\x11\x00";$sos="\xFF\xDA\x00\x08\x01\x01\x00\x00\x3F\x00";
$jfif="\xFF\xD8\xFF\xE0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00";$jpeg=$jfif.$sof.$sos."synthetic\xFF\xD9";
$chunk=static fn(string $type,string $data=''):string=>pack('N',strlen($data)).$type.$data.pack('N',crc32($type.$data));
$signature="\x89PNG\r\n\x1a\n";$ihdr=$chunk('IHDR',pack('NNC5',1,1,8,0,0,0,0));$zlib="\x78\x9c\x63\x60\x00\x00\x00\x02\x00\x01";$idat=$chunk('IDAT',$zlib);$iend=$chunk('IEND');
$png=$signature.$ihdr.$idat.$iend;
$box=static fn(string $type,string $data=''):string=>pack('N',8+strlen($data)).$type.$data;
$wide=static fn(string $type,string $data):string=>pack('N',1).$type.pack('J',16+strlen($data)).$data;
$hdlr=static fn(string $kind):string=>$box('hdlr',pack('NN',0,0).$kind);$track=static fn(string $kind):string=>$box('trak',$box('mdia',$hdlr($kind)));
$ftyp=$box('ftyp',"mp42\0\0\0\0");$trak=$box('trak',$box('tkhd',str_repeat("\0",84)).$box('mdia',$box('mdhd').$hdlr('vide')));$moov=$box('moov',$box('mvhd',str_repeat("\0",100)).$trak);
$mdat=$box('mdat','frames');$mp4=$ftyp.$moov.$mdat;$open=$ftyp.$moov."\0\0\0\0mdatframes"; // a last box of size 0 runs to the end
$sized=static fn(string $head,int $size):string=>$head.str_repeat('a',$size-strlen($head));

$e=op_media(op_env());$chat=op_conversation($e,'CO.media','human',600);$id=(int)$chat['id'];$token=bin2hex(random_bytes(16));
$send=static fn(string $bytes,string $caption='',?string $submission=null,?int $conversation=null)=>Operator::sendMedia($e['store'],$conversation??$id,$bytes,$caption,'wp:7',$submission,$e['library']);
$row=$send($jpeg,"  Así se ve \n",$token);
op($row['created']===true&&$row['purpose']==='service'&&$row['kind']==='image'&&$row['status']==='queued'&&$row['source']==='human'&&(int)$row['conversation_id']===$id,'a photo enqueues a service image intent');
$history=$e['store']->history($id,10);
op(count($history)===1&&$history[0]['direction']==='out'&&$history[0]['type']==='image'&&$history[0]['body']==='Así se ve'&&$history[0]['author']==='human'&&$history[0]['status']==='queued'&&(int)$history[0]['outbox_id']===(int)$row['id'],'one bubble with its caption');
$message=(int)$history[0]['id'];$file=$e['library']->get($message);
op($file!==null&&$file['status']==='stored'&&$file['mime']==='image/jpeg'&&(int)$file['size']===strlen($jpeg)&&$file['sha256']===hash('sha256',$jpeg)&&(int)$file['contact_id']===(int)$chat['contact_id'],'the file row is already stored');
op(op_files($e)===[$file['file']]&&file_get_contents($e['root'].'/'.$file['file'])===$jpeg&&is_file($e['root'].'/.htaccess'),'one private file with the exact bytes');
if(DIRECTORY_SEPARATOR==='/')op((fileperms($e['root'])&0777)===0700&&(fileperms($e['root'].'/'.$file['file'])&0777)===0600,'directory 0700 and file 0600');
$payload=Store::decode($row['payload']);
op($payload['type']==='image'&&$payload['_file']===$file['file']&&$payload['_mime']==='image/jpeg'&&$payload['image']===['caption'=>'Así se ve']&&!str_contains((string)$row['payload'],'synthetic')&&strlen((string)$row['payload'])<600,'the payload names the local file and carries no bytes');
$audit=$e['db']->one('SELECT actor,detail FROM '.$e['db']->table('audit').' WHERE action=?',['conversation.reply']);
op($audit['actor']==='wp:7'&&!str_contains((string)$audit['detail'],'se ve'),'audited without the caption');
$again=$send($jpeg,'Así se ve',$token);
op((int)$again['id']===(int)$row['id']&&$again['created']===false&&op_count($e,'outbox')===1&&op_count($e,'messages')===1&&op_count($e,'media_files')===1&&count(op_files($e))===1,'a repeated submit leaves no duplicate and no orphan file');
$second=$send($jpeg,'Así se ve',bin2hex(random_bytes(16)));
op((int)$second['id']!==(int)$row['id']&&count(op_files($e))===2,'a fresh form is a new message');
$e['clock']->advance(1);
$one=$send($png);$two=$send($png);
op((int)$one['id']===(int)$two['id']&&Store::decode($one['payload'])['_mime']==='image/png'&&Store::decode($one['payload'])['image']===[]&&count(op_files($e))===3,'PNG without caption; without a token the 30 s bucket deduplicates');
op($e['store']->history($id,10)[2]['body']===null,'no caption, no body');
$video=$send($mp4,'',bin2hex(random_bytes(16)));
$history=$e['store']->history($id,10);$last=end($history);
op($video['kind']==='video'&&Store::decode($video['payload'])['type']==='video'&&$last['type']==='video'&&$e['library']->get((int)$last['id'])['mime']==='video/mp4','an MP4 is a video');

// The stored file behaves like a received one: served, never downloaded, swept and erased.
$served=$e['library']->response($message);
op($served!==null&&$served['status']===200&&$served['headers']['Content-Type']==='image/jpeg'&&str_starts_with($served['headers']['Content-Disposition'],'inline')&&file_get_contents($served['path'])===$jpeg,'served by the authenticated endpoint');
$source=new class implements MediaSource{public int $calls=0;public function media(string $id):array{$this->calls++;return [];}public function download(array $m):string{$this->calls++;return '';}};
$e['clock']->advance(3600);$run=$e['library']->run($source);
op($source->calls===0&&$run['media']===null&&$run['errors']===[]&&$e['library']->get($message)['status']==='stored','the media worker never asks Meta for a sent file');
foreach(op_files($e) as $name)touch($e['root'].'/'.$name,time()-7200);
$e['library']->sweep();
op(count(op_files($e))===4,'the sweep keeps files of live messages');
(new Privacy($e['store'],$e['config'],$e['library']))->eraseContact((int)$chat['contact_id'],'test');
op(op_files($e)===[]&&op_count($e,'media_files')===0&&op_count($e,'outbox')===0,'erasing the contact removes sent files');
$e=op_media(op_env(['retention_days'=>365]));$chat=op_conversation($e,'CO.old','human',600);
Operator::sendMedia($e['store'],(int)$chat['id'],$jpeg,'','wp:7',null,$e['library']);
$e['clock']->advance(181*86400);(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()-365*86400);
op(op_files($e)===[]&&op_count($e,'media_files')===0,'the 180-day sweep removes sent files');

// Limits and rejections.
$e=op_media(op_env());$chat=op_conversation($e,'CO.limits','human',600);$id=(int)$chat['id'];
$send=static fn(string $bytes,string $caption='',?int $conversation=null)=>Operator::sendMedia($e['store'],$conversation??$id,$bytes,$caption,'wp:7',bin2hex(random_bytes(16)),$e['library']);
op($send($sized($jpeg,5*1024*1024))['kind']==='image','a photo of exactly 5 MB');
op($send($sized($open,16*1024*1024))['kind']==='video','a video of exactly 16 MB');
op($send($png,str_repeat('ñ',1024))['kind']==='image','a caption of 1024 characters');
op($send($png,str_repeat('🐶',1024))['kind']==='image','a caption of 1024 supplementary-plane characters');
foreach(['isom','iso2','mp41','avc1','M4V '] as $brand)op($send($box('ftyp',$brand."\0\0\0\0").$moov.$mdat)['kind']==='video','MP4 brand '.$brand);
foreach([
    ['','empty_file'],['GIF89a...','unsupported_type'],['%PDF-1.4','unsupported_type'],['plain text photo.jpg','unsupported_type'],
    ["\x00\x00\x00\x14ftypqt  ",'unsupported_type'],["\x00\x00\x00\x18ftypheic",'unsupported_type'],["\x00\x00\x00\x18ftypM4A ",'unsupported_type'],["\x00\x00\x00\x18ftyp3gp4",'unsupported_type'],
    [$sized($jpeg,5*1024*1024+1),'image_too_large'],[$sized($png,5*1024*1024+1),'image_too_large'],[$sized($open,16*1024*1024+1),'video_too_large'],
] as $n=>[$bytes,$code])op_rejected($e,fn()=>$send($bytes),InvalidArgumentException::class,$code,"rejected file $n $code");
// Truncated or hollow files: a good signature and an end marker are not enough.
$zeroWidth=substr_replace($sof,"\0\0",7,2);$zeroHeight=substr_replace($sof,"\0\0",5,2);
foreach(['JPEG without end'=>substr($jpeg,0,-2),'JPEG cut in a header'=>substr($jpeg,0,10),'JPEG thumbnail end only'=>"\xFF\xD8\xFF\xE1\x00\x04\xFF\xD9".$sof.$sos.'x',
    'JPEG scan and end markers only'=>"\xFF\xD8\xFF\xDA\x00\x02x\xFF\xD9",'JPEG without a frame header'=>$jfif.$sos."x\xFF\xD9",'JPEG frame after the scan'=>$jfif.$sos."x".$sof."\xFF\xD9",
    'JPEG zero width'=>$jfif.$zeroWidth.$sos."x\xFF\xD9",'JPEG zero height'=>$jfif.$zeroHeight.$sos."x\xFF\xD9",'JPEG short frame header'=>$jfif."\xFF\xC0\x00\x04\x08\x00".$sos."x\xFF\xD9",
    'JPEG empty scan header'=>$jfif.$sof."\xFF\xDA\x00\x02x\xFF\xD9",'JPEG scan header of the wrong length'=>$jfif.$sof.substr_replace($sos,"\x03",4,1)."x\xFF\xD9",
    'JPEG without scan data'=>$jfif.$sof.$sos."\xFF\xD9",'JPEG segment past the end'=>$jfif."\xFF\xE1\xFF\xFF",
    'PNG without IEND'=>substr($png,0,-12),'PNG cut in IEND'=>substr($png,0,-1),'PNG end only'=>$signature.$iend,'PNG without IDAT'=>$signature.$ihdr.$iend,'PNG empty IDAT'=>$signature.$ihdr.$chunk('IDAT').$iend,
    'PNG IHDR not first'=>$signature.$chunk('tEXt','a').$ihdr.$idat.$iend,'PNG short IHDR'=>$signature.$chunk('IHDR',pack('NN',1,1)).$idat.$iend,
    'PNG zero width'=>$signature.$chunk('IHDR',pack('NNC5',0,1,8,0,0,0,0)).$idat.$iend,'PNG zero height'=>$signature.$chunk('IHDR',pack('NNC5',1,0,8,0,0,0,0)).$idat.$iend,
    'MP4 cut box'=>substr($mp4,0,20),'MP4 short mdat'=>$ftyp.$moov.substr($mdat,0,-1),'MP4 without moov'=>$ftyp.$mdat,'MP4 without mdat'=>$ftyp.$moov,'MP4 stray bytes'=>$mp4.'xx',
    'MP4 empty moov'=>$ftyp.$box('moov').$mdat,'MP4 moov without trak'=>$ftyp.$box('moov',$box('mvhd')).$mdat,'MP4 trak without mdia'=>$ftyp.$box('moov',$box('trak',$box('tkhd'))).$mdat,
    'MP4 mdia outside trak'=>$ftyp.$box('moov',$box('trak').$box('mdia')).$mdat,'MP4 trak past moov'=>$ftyp.$box('moov',pack('N',999).'trak'.$box('mdia')).$mdat,
    'MP4 empty mdat'=>$ftyp.$moov.$box('mdat'),
    'MP4 audio only'=>$ftyp.$box('moov',$track('soun')).$mdat,'MP4 mdia without hdlr'=>$ftyp.$box('moov',$box('trak',$box('mdia'))).$mdat,
    'MP4 short hdlr'=>$ftyp.$box('moov',$box('trak',$box('mdia',$box('hdlr',"\0\0\0\0vide")))).$mdat,
    'MP4 hdlr outside mdia'=>$ftyp.$box('moov',$box('trak',$hdlr('vide').$box('mdia'))).$mdat,
    'MP4 stray bytes in moov'=>$ftyp.$box('moov',$trak.'xx').$mdat,'MP4 stray bytes in trak'=>$ftyp.$box('moov',$box('trak',$box('mdia',$hdlr('vide')).'xx')).$mdat,
    'MP4 stray bytes in mdia'=>$ftyp.$box('moov',$box('trak',$box('mdia',$hdlr('vide').'xx'))).$mdat,
    'PNG flipped IDAT CRC'=>$signature.$ihdr.substr($idat,0,-1).($idat[-1]^"\x01").$iend,'PNG flipped IHDR CRC'=>$signature.substr($ihdr,0,-1).($ihdr[-1]^"\x01").$idat.$iend,
    'PNG junk IDAT'=>$signature.$ihdr.$chunk('IDAT',str_repeat('j',10)).$iend,'PNG cut zlib stream'=>$signature.$ihdr.$chunk('IDAT',substr($zlib,0,-1)).$iend] as $label=>$bytes)op_rejected($e,fn()=>$send($bytes),InvalidArgumentException::class,'damaged_file',$label);
// What phones, cameras and editors really write.
$progressive=substr_replace($sof,"\xC2",1,1);
foreach(['JPEG trailing bytes'=>$jpeg."motion photo",'progressive JPEG with two scans'=>$jfif.$progressive.$sos."a\xFF\x00".$sos."b\xFF\xD9",'JPEG fill bytes'=>$jfif."\xFF\xFF".$sof.$sos."x\xFF\xD9",
    'moov after mdat'=>$ftyp.$mdat.$moov,'free boxes and an empty mdat beside the full one'=>$ftyp.$box('free').$box('mdat').$mdat.$moov,
    '64-bit boxes'=>$ftyp.$wide('mdat','frames').$wide('moov',$wide('trak',$wide('mdia',$hdlr('vide')))),
    'audio track before the video track'=>$ftyp.$box('moov',$track('soun').$track('vide')).$mdat,
    'PNG with IDAT split in two'=>$signature.$ihdr.$chunk('IDAT',substr($zlib,0,3)).$chunk('IDAT',substr($zlib,3)).$iend] as $label=>$bytes)
    op($send($bytes)['status']==='queued',$label);
op_rejected($e,fn()=>$send($jpeg,str_repeat('ñ',1025)),InvalidArgumentException::class,'caption_too_long','long caption');
op_rejected($e,fn()=>$send($jpeg,str_repeat('🐶',1025)),InvalidArgumentException::class,'caption_too_long','long supplementary-plane caption');
op_rejected($e,fn()=>$send($jpeg,"\xE1\xFF"),InvalidArgumentException::class,'invalid_text','malformed caption');
op_rejected($e,fn()=>$send($jpeg,'',999),InvalidArgumentException::class,'conversation_not_found','unknown conversation');
$ai=op_conversation($e,'CO.ai','ai',600);$stale=op_conversation($e,'CO.stale','human',86400);$silent=op_conversation($e,'CO.silent','human',null);
$closed=op_conversation($e,'CO.closed','human',600);$e['store']->closeConversation((int)$closed['id'],'test');
op_rejected($e,fn()=>$send($jpeg,'',(int)$ai['id']),DomainException::class,'not_in_human_mode','AI mode');
op_rejected($e,fn()=>$send($jpeg,'',(int)$stale['id']),DomainException::class,'outside_service_window','24 h exactly');
op_rejected($e,fn()=>$send($jpeg,'',(int)$silent['id']),DomainException::class,'outside_service_window','never wrote');
op_rejected($e,fn()=>$send($jpeg,'',(int)$closed['id']),DomainException::class,'closed','closed chat');
foreach([[static fn():float=>1e12,10],[static fn():float=>(float)(MediaLibrary::FREE_FLOOR+5),MediaLibrary::QUOTA]] as [$free,$quota]){
    $full=op_media(op_env(),$free,$quota);$chat=op_conversation($full,'CO.full','human',600);
    op_rejected($full,fn()=>Operator::sendMedia($full['store'],(int)$chat['id'],$jpeg,'','wp:7',null,$full['library']),DomainException::class,'no_space','store limits');
}
$broken=op_media(op_env());$chat=op_conversation($broken,'CO.broken','human',600);
op_rejected($broken,fn()=>Operator::sendMedia($broken['store'],(int)$chat['id'],$jpeg,'','wp:7',null,new MediaLibrary($broken['store'],null)),DomainException::class,'storage_failed','no folder');
// A failure while recording leaves no file behind.
$broken['db']->exec('DROP TABLE '.$broken['db']->table('audit'));
try{Operator::sendMedia($broken['store'],(int)$chat['id'],$jpeg,'','wp:7',null,$broken['library']);op(false,'a database failure must surface');}catch(PDOException){}
op(op_files($broken)===[]&&op_count($broken,'outbox')===0&&op_count($broken,'messages')===0,'a database failure leaves no row and no orphan file');

echo "BCC operator checks passed.\n";
