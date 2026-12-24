<?php
declare(strict_types=1);
// The "Campañas" section without a WordPress runtime: list, choosing the message, draft, confirmation and results.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';$GLOBALS['options']=[];define('BAKATA_BCC_HASH_KEY','k');
foreach(['esc_html','esc_attr','esc_textarea'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return str_starts_with((string)$s,'javascript:')?'':(string)$s;} function admin_url($p=''){return '/wp-admin/'.$p;} function absint($v){return abs((int)$v);}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '<input type="hidden" name="'.$n.'" value="NONCE-'.$a.'"/>';}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));} function wp_unslash($v){return $v;} function sanitize_text_field($s){return trim(strip_tags((string)$s));}
function get_option($k,$v=false){return $GLOBALS['options'][$k]??$v;} function update_option($k,$v,$a=null){$GLOBALS['options'][$k]=$v;return true;} function get_privacy_policy_url(){return 'https://tienda.test/privacidad';}
function get_userdata($id){return $id===7?(object)['display_name'=>'Adrián <b>']:false;}
foreach(glob($d.'src/Intelligence/Admin*.php') as $x)require_once $x;
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{AccountLimit,CampaignAdmin,Config,FixedClock,Marketing,Migrator,PdoDb,Policy,Store,TemplateAllowlist};
function cv(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC campaign admin: $l\n");exit(1);}}
const BODY='Hola {{1}}, *{{2}}* en toda la tienda.';
$world=static function(array $settings=[]):array{
    $GLOBALS['options']=[];$db=PdoDb::memory();$clock=new FixedClock(1766600000);$config=new Config($settings+['campaigns'=>true,'live_send'=>true,'phone_number_id'=>'123456789'],static fn(string $n):?string=>['HASH_KEY'=>'k','ACCESS_TOKEN'=>'t'][$n]??null);
    (new Migrator($db))->migrate();$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);return ['db'=>$db,'clock'=>$clock,'store'=>$store,'config'=>$config,'policy'=>$policy,'m'=>new Marketing($store,$policy,$config,$clock)];
};
$template=static function(array $w,string $name,array $parts,string $status='APPROVED',string $purpose='marketing'):void{$w['db']->insert('templates',['name'=>$name,'language'=>'es_CO','category'=>strtoupper($purpose),'status'=>$status,'purpose'=>$purpose,'components'=>Store::json($parts),'synced_at'=>1]);};
$person=static function(array $w,int $i,string $tags='',string $source='checkout'):int{$id=(int)$w['store']->contact(null,'5730'.sprintf('%08d',$i),'Persona '.$i)['id'];if($tags!=='')$w['db']->update('contacts',['tags'=>$tags],['id'=>$id]);$w['policy']->consent($id,'marketing',true,$source);return $id;};
$see=static function(array $w,string $which=''):string{$_GET=$which===''?[]:['campana'=>$which];return CampaignAdmin::view($w['store'],$w['config']);};
$do=static fn(array $w,string $operation,array $post=[]):array=>CampaignAdmin::apply($w['store'],['operation'=>$operation]+$post,7);

// With nothing yet: who said yes, what is missing to begin, and nothing that promises a message.
$off=$world(['campaigns'=>false,'live_send'=>false]);$html=$see($off);
cv(str_contains($html,'Todavía no tienes campañas')&&str_contains($html,'envío real está apagado')&&str_contains($html,'Nadie ha aceptado todavía')&&str_contains($html,'aparece en la compra'),'the empty section explains itself');
cv(str_contains($see($off,'nueva'),'Meta')&&str_contains($see($off,'nueva'),'Responde BAJA')&&!str_contains($see($off,'nueva'),'value="create"'),'without approved messages it tells how to get one');

// The list of people, counted by where they said yes; no phone or name appears.
$w=$world();foreach([1,2,3] as $i)$person($w,$i,$i<3?'vip':'mayorista');$person($w,4,'','registration');$gone=$person($w,5);$w['policy']->handleInbound($gone,'BAJA');$w['store']->contact(null,'573099999999','Sin permiso');
$html=$see($w);cv(str_contains($html,'<strong>4</strong>')&&str_contains($html,'3 al comprar')&&str_contains($html,'1 al registrarse')&&str_contains($html,'1 pidió no recibirlas')&&str_contains($html,'1 no ha dado permiso')&&!str_contains($html,'Persona')&&!str_contains($html,'573'),'people by origin, without personal data');

// Choosing the message: as the customer reads it, and what cannot be used says why.
$template($w,'rebajas',[['type'=>'BODY','text'=>BODY,'example'=>['body_text'=>[['Ana','20 %']]]],['type'=>'FOOTER','text'=>'Responde BAJA para no recibir más <b>']]);$template($w,'con_video',[['type'=>'HEADER','format'=>'VIDEO'],['type'=>'BODY','text'=>'Mira']]);$template($w,'pausada',[['type'=>'BODY','text'=>'x']],'PAUSED');$template($w,'pedido',[['type'=>'BODY','text'=>'Tu pedido']],'APPROVED','utility');
$html=$see($w,'nueva');
cv(str_contains($html,'<strong><span class="bk-ca-value" data-ca-value="body:2">20 %</span></strong>')&&str_contains($html,'más &lt;b&gt;')&&substr_count($html,'value="create"')===1&&str_contains($html,'un video')&&str_contains($html,'Pausada')&&!str_contains($html,'Tu pedido'),'messages with their example, escaped, and only the usable one can be chosen');
cv($do($w,'create',['template'=>'con_video:es_CO'])[0]==='campaign_template'&&$do($w,'create',['template'=>'pedido:es_CO'])[0]==='campaign_template'&&$do($w,'create',['template'=>'nada:es'])[0]==='campaign_template'&&$w['m']->all()===[],'nor by hand');
[$code,$id]=$do($w,'create',['template'=>'rebajas:es_CO']);cv($code==='campaign_created'&&$w['m']->find($id)['status']==='draft','a draft starts from a message');

// The draft tells what is missing and does not offer to send until it is complete.
$html=$see($w,(string)$id);cv(str_contains($html,'name="params[body:1]"')&&str_contains($html,'name="params[body:2]"')&&str_contains($html,'Falta')&&preg_match('/<button[^>]*disabled[^>]*data-ca-send/',$html)===1,'what is missing');
$fill=['campaign_id'=>(string)$id,'name'=>'Rebajas <i>','params'=>['body:1'=>'{{primer_nombre}}','body:2'=>'20 % <script>','evil'=>'x'],'no_name'=>'amigo','tags_any'=>['vip'],'tags_none'=>['mayorista'],'scheduled'=>'','until'=>''];
cv($do($w,'save',$fill)===['campaign_saved',$id]&&$w['m']->find($id)['segment']['params']===['body:1'=>'{{primer_nombre}}','body:2'=>'20 %'],'saved, without markup or unknown fields');
$html=$see($w,(string)$id);cv(str_contains($html,'Hola <span class="bk-ca-value" data-ca-value="body:1">Laura</span>')&&str_contains($html,'<strong data-ca-count>2</strong>')&&str_contains($html,'Enviar a 2 personas')&&!str_contains($html,'<script>')&&!str_contains($html,'<i>')&&preg_match('/<button[^>]*disabled[^>]*data-ca-send/',$html)===0,'the message for a sample customer, and how many receive it');
cv(preg_match('/value="vip" checked/',$html)===1&&str_contains($html,'No sabemos a cuántas personas'),'chosen labels stay, and what Meta allows is not invented');AccountLimit::save('TIER_250');cv(!str_contains($see($w,(string)$id),'No sabemos a cuántas'),'once known it is used');

// Dates are typed and read in Bogotá time.
$do($w,'save',['scheduled'=>'2025-12-29T08:30','until'=>'2025-12-31']+$fill);$c=$w['m']->find($id);
cv((int)$c['scheduled_at']===(new DateTimeImmutable('2025-12-29 08:30 America/Bogota'))->getTimestamp()&&$c['segment']['until']===(new DateTimeImmutable('2025-12-31 23:59:59 America/Bogota'))->getTimestamp(),'both in local time, the last day complete');
$html=$see($w,(string)$id);cv(str_contains($html,'value="2025-12-29T08:30"')&&str_contains($html,'value="2025-12-31"')&&str_contains($html,'Programar para 2 personas')&&str_contains($html,'quien acepte ofertas antes de esa fecha'),'and shown as they were typed, saying who else receives it');
$do($w,'save',['scheduled'=>'2025-12-20T08:30']+$fill);cv(str_contains($see($w,(string)$id),'ya pasó'),'a past date is pointed out');$do($w,'save',['scheduled'=>'2025-12-29T08:30','until'=>'2025-12-26']+$fill);cv(str_contains($see($w,(string)$id),'antes de empezar'),'and a last day before the first');
foreach(['mañana','2025-13-40T99:99',''] as $odd){$do($w,'save',['scheduled'=>$odd]+$fill);cv($w['m']->find($id)['scheduled_at']===null,"not a date: $odd");}

$rev=static fn(array $w,int $id):string=>$w['m']->revision($w['m']->find($id),$w['m']->template($w['m']->find($id)));
// Confirming: exactly what is on screen, for that number of people, on purpose.
$confirm=static function(array $w,int $id,array $more=[]) use($do,$rev):string{return $do($w,'confirm',$more+['campaign_id'=>(string)$id,'revision'=>$rev($w,$id),'expected'=>'2','understood'=>'1'])[0];};$draft=fn():bool=>$w['m']->find($id)['status']==='draft';
cv($confirm($w,$id,['understood'=>''])==='campaign_unconfirmed'&&$confirm($w,$id,['revision'=>'otra'])==='campaign_changed'&&$confirm($w,$id,['expected'=>'1'])==='campaign_audience'&&$confirm($w,$id,['expected'=>'3'])==='campaign_audience'&&$draft(),'nothing leaves by accident, with old data or to another number of people');
$do($w,'save',['params'=>['body:1'=>'x']]+$fill);cv($confirm($w,$id)==='campaign_incomplete'&&$draft(),'nor incomplete');$do($w,'save',$fill);
(new TemplateAllowlist(['otra:es_CO']))->save();cv($confirm($w,$id)==='campaign_incomplete'&&str_contains($see($w,(string)$id),'entre las permitidas'),'nor with a message that is not allowed');update_option(TemplateAllowlist::OPTION,[]);
foreach([['campaigns'=>false],['live_send'=>false]] as $closed){$x=$world($closed);foreach([1,2] as $i)$person($x,$i,'vip');$template($x,'rebajas',[['type'=>'BODY','text'=>'Rebajas']]);$n=$do($x,'create',['template'=>'rebajas:es_CO'])[1];cv($do($x,'confirm',['campaign_id'=>(string)$n,'revision'=>$rev($x,$n),'expected'=>'9','understood'=>'1'])[0]==='campaign_off'&&$x['m']->find($n)['status']==='draft'&&str_contains($see($x,(string)$n),'está')&&str_contains($see($x,(string)$n),'no dice cómo dejar de recibir'),'with sending off it stays as a draft; a message without a way out is pointed out');}
// What was read is what leaves: neither another text nor more people.
preg_match('/name="revision" value="([a-f0-9]+)"/',$see($w,(string)$id),$read);$stored=(string)$w['db']->one('SELECT components FROM '.$w['db']->table('templates').' WHERE name=?',['rebajas'])['components'];
$w['db']->update('templates',['components'=>str_replace('en toda la tienda','solo en hogar',$stored)],['name'=>'rebajas']);cv($confirm($w,$id,['revision'=>$read[1]])==='campaign_changed'&&$draft()&&str_contains($see($w,(string)$id),'solo en hogar'),'a text that Meta changed with the page open is shown before confirming it');$w['db']->update('templates',['components'=>$stored],['name'=>'rebajas']);
foreach([['',2],['2025-12-24T13:14',2],['2025-12-29T08:30',3]] as [$when,$reach]){
    $y=$world();foreach([1,2] as $i)$person($y,$i,'vip');$template($y,'rebajas',[['type'=>'BODY','text'=>'Rebajas'],['type'=>'FOOTER','text'=>'Responde BAJA']]);$n=$do($y,'create',['template'=>'rebajas:es_CO'])[1];$do($y,'save',['campaign_id'=>(string)$n,'name'=>'x','scheduled'=>$when,'until'=>'']);if($when==='2025-12-24T13:14')$y['clock']->advance(40);
    cv($confirm($y,$n)==='campaign_confirmed','confirmed for two');$person($y,3,'vip');if($when!=='')$y['clock']->advance(5*86400);$y['m']->feed(20);$y['m']->feed(20);
    cv(count($y['db']->all('SELECT id FROM '.$y['db']->table('outbox')))===$reach&&$y['m']->find($n)['status']==='planned','right away, or at that very minute, it reaches two; scheduled, also who accepted before its date, as it said');
}
cv($confirm($w,$id)==='campaign_confirmed'&&$w['m']->find($id)['status']==='approved'&&$confirm($w,$id)==='campaign_gone'&&$do($w,'save',$fill)[0]==='campaign_gone','confirmed once, and then it does not change');

// Everybody left before the first round: it ends without a single message, and says so.
$y=$world();$only=$person($y,1,'vip');$template($y,'rebajas',[['type'=>'BODY','text'=>'Rebajas'],['type'=>'FOOTER','text'=>'Responde BAJA']]);$n=$do($y,'create',['template'=>'rebajas:es_CO'])[1];cv($confirm($y,$n,['expected'=>'1'])==='campaign_confirmed','confirmed for one');
$y['policy']->handleInbound($only,'BAJA');$y['m']->feed(20);cv($y['m']->find($n)['status']==='planned'&&$y['db']->all('SELECT id FROM '.$y['db']->table('outbox'))===[]&&str_contains($see($y,(string)$n),'Nadie la recibió')&&!str_contains($see($y),'>Enviada<'),'nobody received it');

// Afterwards: what happened, in words, and only the actions that apply.
$w['m']->feed(20);$rows=array_column($w['db']->all('SELECT id FROM '.$w['db']->table('outbox').' ORDER BY id'),'id');$put=static fn(int $i,array $v)=>$w['db']->update('outbox',$v,['id'=>(int)$rows[$i]]);
$put(0,['status'=>'read','conversation_id'=>1]);$html=$see($w,(string)$id);
cv(str_contains($html,'Enviando')&&str_contains($html,'value="stop"')&&str_contains($html,'value="duplicate"')&&!str_contains($html,'value="delete"')&&preg_match('#<dt>Faltan</dt><dd>1</dd>#',$html)===1&&!str_contains($html,'name="params'),'while something is waiting it can be stopped, never edited');
$put(1,['status'=>'failed','error_code'=>131049,'error'=>'raw meta text']);$html=$see($w,(string)$id);
cv(str_contains($html,'Enviada')&&!str_contains($html,'value="stop"')&&preg_match('#<dt>Leídos</dt><dd>1</dd>#',$html)===1&&preg_match('#<dt>Respondieron</dt><dd>1</dd>#',$html)===1&&str_contains($html,'1 · Meta decidió no entregarles')&&!str_contains($html,'raw meta text')&&str_contains($html,'Adrián &lt;b&gt;'),'results and what went wrong, in words');
$put(1,['status'=>'queued','error_code'=>null,'error'=>null]);
$w['db']->update('templates',['status'=>'PAUSED'],['name'=>'rebajas']);$html=$see($w,(string)$id);cv(str_contains($html,'En espera')&&str_contains($html,'Meta la pausó')&&str_contains($see($w),'En espera'),'a message paused by Meta is told, not "Enviando"');$w['db']->update('templates',['status'=>'APPROVED','components'=>str_replace('en toda la tienda','otra cosa',$stored)],['name'=>'rebajas']);cv(str_contains($see($w,(string)$id),'en toda la tienda')&&!str_contains($see($w,(string)$id),'otra cosa'),'afterwards the text shown is the confirmed one');$w['db']->update('templates',['components'=>$stored],['name'=>'rebajas']);
foreach([0,1] as $i)$put($i,['status'=>'failed','error_code'=>131026]);cv(str_contains($see($w,(string)$id),'Nadie la recibió')&&!str_contains($see($w),'>Enviada<'),'it does not say "Enviada" when nobody got it');$put(0,['status'=>'ambiguous']);cv(str_contains($see($w,(string)$id),'Sin confirmar')&&!str_contains($see($w),'>Enviada<'),'nor when Meta did not answer');$put(0,['status'=>'read','error_code'=>null]);$put(1,['status'=>'queued','error_code'=>null]);
cv($do($w,'stop',['campaign_id'=>(string)$id])[0]==='campaign_stopped'&&$do($w,'stop',['campaign_id'=>(string)$id])[0]==='campaign_gone'&&str_contains($see($w,(string)$id),'Detenida')&&!str_contains($see($w,(string)$id),'value="stop"'),'stopped once');
$do($w,'save',$fill);[$code,$copy]=$do($w,'duplicate',['campaign_id'=>(string)$id]);$c=$w['m']->find($copy);cv($code==='campaign_duplicated'&&$c['status']==='draft'&&$c['segment']['params']['body:1']==='{{primer_nombre}}'&&!isset($c['segment']['until'])&&$c['scheduled_at']===null,'a copy starts without dates');
cv($do($w,'delete',['campaign_id'=>(string)$id])[0]==='campaign_gone'&&$do($w,'delete',['campaign_id'=>(string)$copy])===['campaign_deleted',0]&&$do($w,'other')[0]==='campaign_gone','only drafts are deleted');
$html=$see($w);cv(str_contains($html,'Rebajas')&&str_contains($html,'Detenida')&&!str_contains($html,'<i>')&&$see($w,'999')===$html,'the list; an unknown one falls back to it');
echo "BCC campaign admin checks passed.\n";
