<?php
declare(strict_types=1);
// Renders the WhatsApp operator screens and runs their form handlers with minimal WordPress stubs (no WordPress runtime needed).
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
final class Redirected extends RuntimeException {}
foreach(['esc_html','esc_attr','esc_textarea'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return (string)$s;} function admin_url($p=''){return '/wp-admin/'.$p;}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '<input type="hidden" name="'.$n.'" value="NONCE-'.$a.'"/>';}
function wp_create_nonce($a){return 'NONCE-'.$a;}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));}
function sanitize_title($s){return trim(preg_replace('/[^a-z0-9]+/','-',strtolower((string)$s)),'-');}
function sanitize_text_field($s){return trim(strip_tags((string)$s));}
function wp_unslash($v){return $v;} function absint($v){return abs((int)$v);}
function selected($a,$b,$e=true){return $a==$b?' selected':'';}
function get_users($a=[]){return [(object)['ID'=>7,'display_name'=>'Adrián']];}
function get_current_user_id(){return 7;} function current_user_can($c){return true;} function check_admin_referer($a){return 1;}
$GLOBALS['options']=[]; function get_option($k,$v=false){return $GLOBALS['options'][$k]??$v;} function update_option($k,$v,$a=null){$GLOBALS['options'][$k]=$v;return true;}
function wp_safe_redirect($u){throw new Redirected($u);}
foreach(glob($d.'src/Intelligence/Admin*.php') as $x)require_once $x;
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Admin,AdminViews,Config,FaqCatalog,FixedClock,Migrator,Operator,PdoDb,Store,TemplateAllowlist};
function ok(bool $c,string $l){if(!$c){fwrite(STDERR,"BCC admin UI: $l\n");exit(1);}}

$db=PdoDb::memory();$clock=new FixedClock(1700000000);$cfg=new Config([],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$store=new Store($db,$clock,$cfg);
$now=1700000000;$none=Admin::filters([]);
/** @return array{0:array,1:array} contact and conversation with one inbound message */
$chat=static function(string $user,?string $phone,?string $name,string $text,string $mode='ai',int $ago=600)use($store,$db,$now):array{
    $c=$store->contact($user,$phone,$name);$v=$store->conversation((int)$c['id']);$store->addMessage($v,'in','text',$text,'customer','w.'.$user,null,null,'received');
    $db->update('contacts',['last_inbound_at'=>$now-$ago],['id'=>(int)$c['id']]);$store->setMode((int)$v['id'],$mode,$mode==='human'?7:null,'t');
    return [$store->contactById((int)$c['id']),$store->conversationById((int)$v['id'])];
};
[$contact,$conversation]=$chat('CO.SECRETUSER01','573001234567','Laura Méndez','<script>alert(1)</script>');$id=(int)$conversation['id'];

// The reply form exists only while a person attends, with nonce, Meta's length and a fresh one-time token.
ok(AdminViews::replyForm(['mode'=>'ai'],1)===''&&AdminViews::replyForm(['mode'=>'paused'],1)==='','no reply form outside human mode');
$form=AdminViews::replyForm(['mode'=>'human'],7);
ok(str_contains($form,'NONCE-bcc_reply')&&str_contains($form,'value="bakata_bcc_reply"')&&str_contains($form,'name="conversation_id" value="7"')&&str_contains($form,'maxlength="4096"'),'reply form fields');
preg_match('/name="submission_id" value="([a-f0-9]{32})"/',$form,$ma);preg_match('/name="submission_id" value="([a-f0-9]{32})"/',AdminViews::replyForm(['mode'=>'human'],7),$mb);
ok(isset($ma[1],$mb[1])&&$ma[1]!==$mb[1],'reply form has a fresh 32-hex submission token per render');
ok(!str_contains($form,'envío real está apagado')&&str_contains(AdminViews::replyForm(['mode'=>'human'],7,false),'envío real está apagado'),'the reply form says when real sending is off');

// The chat escapes hostile text, hides identity and offers the reply box only when it can be used.
$store->addMessage($conversation,'out','text','Texto propuesto','agent','suggested.1',null,null,'suggested');
foreach(['ai','human','paused'] as $mode){
    $store->setMode($id,$mode,$mode==='human'?7:null,'t');$html=AdminViews::chat($store,$cfg,$id,$none);
    ok(str_contains($html,'&lt;script&gt;alert(1)')&&!str_contains($html,'<script>'),"message body escaped ($mode)");
    ok(($mode==='human')===str_contains($html,'bakata_bcc_reply'),"reply form presence matches mode ($mode)");
    ok(($mode==='human')===!str_contains($html,'Tomar chat')&&($mode==='ai')===!str_contains($html,'Devolver a la IA')&&str_contains($html,'Cerrar chat'),"actions match mode ($mode)");
    ok(!str_contains($html,'573001234567')&&!str_contains($html,'3001234567')&&!str_contains($html,'SECRETUSER01')&&str_contains($html,'4567'),"only the last four digits are shown ($mode)");
    ok(str_contains($html,'Borrador de la IA · no enviado'),"a suggestion is announced as an unsent draft ($mode)");
}
$store->setMode($id,'human',7,'t');$db->update('contacts',['last_inbound_at'=>$now-90000],['id'=>(int)$contact['id']]);$html=AdminViews::chat($store,$cfg,$id,$none);
ok(!str_contains($html,'bakata_bcc_reply')&&str_contains($html,'24'),'after 24 hours the reply box gives way to the explanation');
$db->update('contacts',['last_inbound_at'=>$now-600],['id'=>(int)$contact['id']]);
ok(str_contains(AdminViews::chat($store,$cfg,99999,$none),'Este chat ya no existe'),'a missing chat explains itself');

// The header never says that the AI attends when all it does is prepare drafts.
$store->setMode($id,'ai',null,'t');ok(str_contains(AdminViews::chat($store,$cfg,$id,$none),'la IA solo prepara borradores')&&!str_contains(AdminViews::chat($store,$cfg,$id,$none),'Lo atiende la IA'),'with automatic replies off the header says so');
$store->setMode($id,'human',7,'t');$last=(int)$db->one('SELECT MAX(id) n FROM '.$db->table('messages').' WHERE conversation_id=?',[$id])['n'];ok(str_contains(AdminViews::chat($store,$cfg,$id,$none),'name="last_seen" value="'.$last.'"'),'the reply says which message was the last one on screen');
// A message handed to the renderer without the newer keys raises nothing.
$raised=[];set_error_handler(static function(int $n,string $m)use(&$raised):bool{$raised[]=$m;return true;});
AdminViews::messages(['older'=>false,'messages'=>[['id'=>1,'direction'=>'out','author'=>'human','type'=>'text','body'=>'Hola','created_at'=>$now,'delivery'=>null]]],Bakata\Core\WhatsApp\Presenter::fromConfig($cfg,$now),true,1,$none);
restore_error_handler();ok($raised===[],'no warning: '.implode(' | ',$raised));
// Sent, delivered and read are ticks with their name for screen readers; anything else stays in words. The list shows the same ticks.
$presenter=Bakata\Core\WhatsApp\Presenter::fromConfig($cfg,$now);
$thread=static fn(string $state):string=>AdminViews::messages(['older'=>false,'messages'=>[['id'=>1,'direction'=>'out','author'=>'human','type'=>'text','body'=>'Hola','created_at'=>$now,'delivery'=>['state'=>$state,'error'=>null,'next_attempt_at'=>0]]]],$presenter,true,1,$none);
foreach(['sent'=>['Enviado','check'],'delivered'=>['Entregado','checks'],'read'=>['Leído','checks']] as $state=>[$word,$icon])ok(preg_match('/<span class="bk-wa-state is-[a-z]+ is-tick" title="'.$word.'"><svg[^>]*><use href="#wa-i-'.$icon.'"\/><\/svg><span class="screen-reader-text">'.$word.'<\/span><\/span>/u',$thread($state))===1,"$state is a tick");
ok(str_contains($thread('ambiguous'),'Sin confirmar: no sabemos si llegó')&&!str_contains($thread('ambiguous'),'is-tick'),'an unconfirmed send stays in words');
$list=static fn(string $direction,string $state):string=>AdminViews::rows(['more'=>false,'next'=>null,'rows'=>[['id'=>1,'name'=>'Ana','unread'=>0,'last_inbound_at'=>$now,'last_message_at'=>$now,'waiting'=>false,'draft'=>false,'status'=>'open','mode'=>'ai','assigned_to'=>0,'tags'=>'','phone_last4'=>'1','username'=>null,
    'preview'=>['direction'=>$direction,'author'=>'human','type'=>'text','body'=>'Hola','delivery'=>$direction==='out'?['state'=>$state,'error'=>null,'next_attempt_at'=>0]:null]]]],$none,0,$presenter,[],true);
ok(preg_match('/<span class="bk-wa-row__preview"><span class="bk-wa-tick is-read"><svg[^>]*><use href="#wa-i-checks"\/><\/svg><span class="screen-reader-text">Leído: <\/span><\/span>/u',$list('out','read'))===1,'the list marks a read message');
ok(!str_contains($list('out','ambiguous'),'bk-wa-tick')&&str_contains($list('out','ambiguous'),'No llegó')&&!str_contains($list('in',''),'bk-wa-tick'),'no ticks on what was not confirmed or was received');

// Every WhatsApp section uses the shared header, with its own tabs on the menu button's row (markup: test-admin-charts.php).
$_GET['page']='bakata-bcc-inbox';$pill='<a class="bk-wa-live is-off" href="#">Envío real apagado</a>';
foreach(array_keys(AdminViews::TABS) as $view){
    $shell=AdminViews::shell($view,$pill,['bandeja'=>2]);
    ok($shell===Bakata\Core\Intelligence\AdminCharts::header('WhatsApp','Atiende a tus clientes, supervisa la IA y automatiza lo repetitivo.',$pill,AdminViews::tabs($view,['bandeja'=>2]))
        &&str_contains($shell,'<div class="bk-menu-bar">'.AdminViews::tabs($view,['bandeja'=>2]).'<div class="bk-menu-bar__status">'.$pill.'</div><button type="button" class="bk-menu-toggle" data-bk-menu'),"$view has the shared menu button");
}
unset($_GET['page']);

// A word that is also the name of a section survives in the links.
ok(str_contains(AdminViews::url(['q'=>'bandeja','conversation_id'=>3]),'q=bandeja')&&!str_contains(AdminViews::url(['view'=>'bandeja']),'view='),'searching for «bandeja» is kept');

// The page: list, chat and customer panel, with unique ids (a repeated id breaks labels and links).
[,$waiting]=$chat('CO.two',null,'<b>x</b>','¿Tienen fuente?');$inbox=AdminViews::sprite().AdminViews::inbox($store,$cfg,$none,$id,7,null);
preg_match_all('/\sid="([^"]+)"/',$inbox,$ids);$repeated=array_keys(array_filter(array_count_values($ids[1]),static fn(int $n):bool=>$n>1));
ok($repeated===[]&&count($ids[1])>30,'every id on the page is unique: '.implode(', ',$repeated));
ok(substr_count($inbox,'class="bk-bcc-thread')===2&&str_contains($inbox,'&lt;b&gt;x&lt;/b&gt;')&&!str_contains($inbox,'<b>x</b>'),'one row per chat, names escaped');
ok(str_contains($inbox,'aria-current="page"')&&str_contains($inbox,'Por responder')&&str_contains($inbox,'NONCE-bcc_live'),'the open chat is marked and live updates have their own nonce');
ok(str_contains(AdminViews::inbox($store,$cfg,Admin::filters(['q'=>'nadie']),0,7,null),'Ningún chat coincide'),'an empty search explains itself');
$narrow=AdminViews::inbox($store,$cfg,Admin::filters(['mode'=>'human','q'=>'laura']),0,7,null);
ok(str_contains($narrow,'Mostrando: «laura», los atiende una persona')&&str_contains($narrow,'mode=human&amp;q=laura')||str_contains($narrow,'mode=human&q=laura'),'active filters are named and kept in every row link');
ok(Admin::filters(['segment'=>'x','status'=>'drop','mode'=>'root','tag'=>'Garantía <b>','q'=>['a'],'n'=>'99999'])===['segment'=>'','status'=>'','mode'=>'','tag'=>'garantia-b','q'=>'','n'=>200,'desde'=>''],'filters accept only known values');
ok(Admin::filters(['desde'=>'1700000000-15'])['desde']==='1700000000-15'&&Admin::filters(['desde'=>'15 OR 1=1'])['desde']==='','so does the place where a page begins');

// Every chat can be reached: the list grows up to 200 and then goes on page by page, with a way back.
$long=['rows'=>[],'more'=>true,'next'=>'1700000000-15'];$one=(new Bakata\Core\WhatsApp\Inbox($store))->rows($none,7);$long['rows']=$one['rows'];$page=static fn(array $f,array $list):string=>AdminViews::rows($list,Admin::filters($f),0,Bakata\Core\WhatsApp\Presenter::fromConfig($cfg,$now),[],true);
ok(str_contains($page([],$long),'n=100')&&!str_contains($page([],$long),'desde='),'it grows first');
ok(str_contains($page(['n'=>'200','q'=>'ana'],$long),'desde=1700000000-15')&&str_contains($page(['n'=>'200','q'=>'ana'],$long),'q=ana')&&str_contains($page(['n'=>'200'],$long),'Ver chats anteriores'),'then it goes on from the last one, with the same filters');
ok(str_contains($page(['desde'=>'1700000000-15'],['more'=>false,'next'=>null]+$long),'Volver a los más recientes')&&!str_contains($page([],['more'=>false,'next'=>null]+$long),'bk-wa-more'),'and there is a way back');

// A closed chat takes no reply, not even from a tab that was left open.
$queued=static fn():int=>(int)$db->one('SELECT COUNT(*) n FROM '.$db->table('outbox'))['n'];
[,$closed]=$chat('CO.closed',null,'Cerrada','Gracias','human');$store->closeConversation((int)$closed['id'],'t');$before=$queued();$refused='';
try{Operator::reply($store,(int)$closed['id'],'Hola','t');}catch(\DomainException $e){$refused=$e->getMessage();}
ok($refused==='closed'&&$queued()===$before,'a reply to a closed chat is refused and queues nothing');
$html=AdminViews::chat($store,$cfg,(int)$closed['id'],$none);
ok(!str_contains($html,'bakata_bcc_reply')&&!str_contains($html,'Tomar chat')&&str_contains($html,'Este chat está cerrado'),'a closed chat is read only');

// Unconfirmed sends: empty, then with rows; the queue payload never reaches the page.
ok(str_contains(AdminViews::ambiguous($store,$cfg),'No hay envíos sin confirmar'),'empty unconfirmed panel');
$o=$store->enqueue('amb:smoke',(int)$contact['id'],'utility','template',['secret'=>'PAYLOAD-SECRET'],'t');$db->exec('UPDATE '.$db->table('outbox').' SET status=? WHERE id=?',['ambiguous',(int)$o['id']]);
$html=AdminViews::ambiguous($store,$cfg);ok(substr_count($html,'value="bakata_bcc_resolve"')===3&&substr_count($html,'NONCE-bcc_resolve')===3&&!str_contains($html,'PAYLOAD-SECRET'),'3 resolve forms with nonce, no payload');
$status=AdminViews::status($store,$cfg,['breaker_open'=>false,'dead_inbox'=>0]);ok(str_contains($status,'Nada sale hacia los clientes')&&str_contains($status,'Los valores secretos nunca se muestran'),'the status page never claims that sending is on');

/** Runs a form handler and returns the notice it redirects with. */
$run=static function(string $action,array $post):string{$_POST=$post;try{Admin::$action();}catch(Redirected $r){parse_str((string)parse_url($r->getMessage(),PHP_URL_QUERY),$q);return ($q['view']??'').':'.($q['bcc_notice']??'');}finally{$_POST=[];}return 'no redirect';};

// Frequent answers are saved by row; what is incomplete is reported, never lost in silence.
ok($run('faq',['faq_rows'=>[['id'=>'','keywords'=>'horario, abierto','answer'=>'De 7 a 7'],['id'=>'','keywords'=>'Horario','answer'=>'Otra'],['id'=>'','keywords'=>'','answer'=>'']]])==='respuestas:faq_saved','complete rows are saved');
$saved=FaqCatalog::fromWordPress()->entries();ok(array_column($saved,'id')===['horario','horario-2']&&$saved[0]['answer']==='De 7 a 7','each answer has its own id');
ok($run('faq',['faq_rows'=>[['id'=>'horario','keywords'=>'horario','answer'=>'De 8 a 6'],['id'=>'','keywords'=>'pago','answer'=>'']]])==='respuestas:faq_partial'&&count(FaqCatalog::fromWordPress()->entries())===1,'an incomplete row is reported');
$faq=AdminViews::faq();ok(str_contains($faq,'De 8 a 6')&&str_contains($faq,'faq_rows[1][keywords]')&&str_contains($faq,'faq_rows[__i__][keywords]'),'the form shows saved rows, an empty one and the row template');

// Templates: an empty selection would mean "all of them", so it is refused.
ok($run('templates',['templates_mode'=>'selected','allowed'=>['bcc_order:es_co']])==='plantillas:templates_saved'&&TemplateAllowlist::fromWordPress()->entries()===['bcc_order:es_co'],'a selection is saved');
ok($run('templates',['templates_mode'=>'selected'])==='plantillas:templates_none'&&TemplateAllowlist::fromWordPress()->entries()===['bcc_order:es_co'],'an empty selection changes nothing');
$html=AdminViews::templates($store,$cfg);ok(str_contains($html,'No aparece en la última sincronización')&&str_contains($html,'value="selected" checked'),'an allowed template that Meta no longer lists stays visible');
ok($run('templates',['templates_mode'=>'all','allowed'=>['bcc_order:es_co']])==='plantillas:templates_saved'&&TemplateAllowlist::fromWordPress()->entries()===[],'"all" clears the selection');

// Settings: only the submitted fields change, money is typed in pesos and the live switches are out of reach.
$GLOBALS['options'][Config::OPTION]=['settings_version'=>Config::SETTINGS_VERSION,'tone'=>'formal','retention_days'=>365,'waba_id'=>'987654321'];
ok($run('settings',['monthly_budget_cop'=>'50000','marketing_per_contact_days'=>'7','live_send'=>'1','auto_reply'=>'1'])==='ajustes:settings_saved','settings saved');
$after=Config::fromWordPress();
ok($after->get('monthly_budget_minor')===5000000&&$after->get('marketing_per_contact_days')===7,'pesos become cents and the chosen spacing is respected');
ok($after->get('tone')==='formal'&&$after->get('retention_days')===365&&$after->get('waba_id')==='987654321','fields that were not submitted keep their value');
ok(!$after->get('live_send')&&!$after->get('auto_reply'),'real sending and automatic replies cannot be switched on from the form');
ok(str_contains(AdminViews::settings($after),'name="monthly_budget_cop" value="50000"'),'the amount is shown in pesos');
ok($after->get('ask_permission')===true&&preg_match('/type="checkbox" name="ask_permission" value="1" checked/',AdminViews::settings($after))===1,'asking for permission stays on when the form does not mention it');
$run('settings',['ask_permission'=>'0']);$off=Config::fromWordPress();ok($off->get('ask_permission')===false&&!preg_match('/name="ask_permission" value="1" checked/',AdminViews::settings($off))&&str_contains(AdminViews::settings($off),'no se les pregunta'),'and can be turned off');
ok($run('settings',['seller_name'=>'Vendedora de Prueba','seller_nit'=>'900.123.456-7','seller_contact'=>'pqr@example.test'])==='ajustes:settings_saved'&&Config::fromWordPress()->get('seller_nit')==='900.123.456-7'&&preg_match('/name="seller_name" value="Vendedora de Prueba"/',AdminViews::settings(Config::fromWordPress()))===1&&str_contains(AdminViews::settings(Config::fromWordPress()),'No escribas aquí tu dirección ni tu celular personales'),'who sells is saved and shown, with a warning not to write personal data');
$run('settings',['ask_permission'=>'1']);ok(Config::fromWordPress()->get('ask_permission')===true&&str_contains(AdminViews::settings(Config::fromWordPress()),'Todavía no aparece'),'and on again, telling what is missing to show it');
// Any amount already stored fits in the form, and saving something else leaves it exactly as it was.
$GLOBALS['options'][Config::OPTION]['monthly_budget_minor']=5050099;$form=AdminViews::settings(Config::fromWordPress());
ok(str_contains($form,'name="monthly_budget_cop" value="50500"')&&preg_match('/name="monthly_budget_cop"[^>]*step="1"/',$form)===1,'an amount that is not in thousands does not block the form');
ok($run('settings',['monthly_budget_cop'=>'50500','retention_days'=>'90'])==='ajustes:settings_saved'&&Config::fromWordPress()->get('monthly_budget_minor')===5050099&&Config::fromWordPress()->get('retention_days')===90,'and is not rounded by saving another setting');
$GLOBALS['options'][Config::OPTION]['monthly_budget_minor']=99;ok($run('settings',['monthly_budget_cop'=>''])==='ajustes:settings_saved'&&Config::fromWordPress()->get('monthly_budget_minor')===0,'an amount under one peso can be removed too');
$GLOBALS['options'][Config::OPTION]['monthly_budget_minor']=5000000;ok($run('settings',['monthly_budget_cop'=>''])==='ajustes:settings_saved'&&Config::fromWordPress()->get('monthly_budget_minor')===0,'an empty amount means no maximum');

// Erasing needs the confirmation on the server too (the handler stops before it touches the database).
ok($run('erase',['contact_id'=>'1'])==='ajustes:erase_unconfirmed','erase without confirmation does nothing');

// Notices: only fixed codes render, unknown or hostile codes never echo.
$notice=static function(string $code,array $accept):string{$_GET['bcc_notice']=$code;$html=Admin::notice($accept);unset($_GET['bcc_notice']);return $html;};
ok(str_contains($notice('sync_kill_switch',['sync_kill_switch']),'notice-error')&&str_contains($notice('sync_kill_switch',['sync_kill_switch']),'nterruptor'),'kill-switch sync notice');
ok(str_contains($notice('reply_sent',['reply_sent']),'notice-success'),'known notice');
ok($notice('<img src=x>',['reply_sent'])===''&&$notice('sync_failed',['reply_sent'])==='','hostile codes and codes outside the accepted set render nothing');

// One voice: neutral Spanish with "tú", no internal jargon.
$all=$inbox.$narrow.$status.$faq.$html.AdminViews::settings($cfg).AdminViews::tabs('bandeja',[]);
ok(preg_match('/(?<!\pL)(podés|pasá|tenés|escribí|elegí|guardá|revisá|probá|querés|tomá|usá)(?!\pL)/iu',strip_tags($all),$m)===0,'no voseo on screen: '.($m[0]??''));
ok(preg_match('/\b(outbox|inbox|BSUID|kill switch|ambigu[oa]s?|handoff|payload)\b/iu',strip_tags($all),$m)===0,'no internal jargon on screen: '.($m[0]??''));
echo "BCC admin UI checks passed.\n";
