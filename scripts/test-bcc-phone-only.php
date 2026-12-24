<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Worker.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,InboundProcessor,Migrator,PdoDb,Policy,Privacy,Satisfaction,Store,Worker};

function po(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC phone-only/privacy: '.$label);}

function po_env(): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config(['retention_days'=>30],static fn(string $n):?string=>$n==='HASH_KEY'?'phone-only-key':null);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    return ['db'=>$db,'clock'=>$clock,'config'=>$config,'store'=>$store,'inbound'=>new InboundProcessor($store,$config,$policy)];
}
function po_inbox(array $e,string $key): array { return $e['db']->one('SELECT * FROM '.$e['db']->table('inbox').' WHERE event_key=?',[$key]); }
function df_drain_po(array $e): void { while(($jobs=$e['store']->claim('inbox',1))!==[])$e['inbound']->processOne($jobs[0]); }

// 1. A sender identified only by phone (no BSUID) is processed, and the number is never stored in clear.
$e=po_env();
$phone='573001112233';
po($e['inbound']->accept(['kind'=>'message','key'=>'msg:p1','wamid'=>'wamid.p1','bsuid'=>null,'phone'=>$phone,'name'=>'Ana','type'=>'text','text'=>'hola'])===true,'phone-only event accepted');
$row=po_inbox($e,'msg:p1');
po(!str_contains((string)$row['payload'],$phone),'inbox payload holds no plaintext phone');
po(!preg_match('/\d{10,}/',(string)$row['payload']),'inbox payload holds no long digit run');
$job=$e['store']->claim('inbox')[0];
po($e['inbound']->processOne($job)===true,'phone-only event processed without failure');
po(po_inbox($e,'msg:p1')['status']==='done','inbox row done');
$contact=$e['store']->contactByPhone($phone);
po($contact!==null,'contact created from the sealed phone');
po($e['store']->phoneOf($contact)===$phone,'phone stays recoverable for replies');
po(count($e['store']->history((int)$e['store']->conversation((int)$contact['id'])['id'],10))===1,'message stored in the conversation');

// 2. A second phone-only message resolves the same contact; a later BSUID event links to it.
$e['inbound']->accept(['kind'=>'message','key'=>'msg:p2','wamid'=>'wamid.p2','bsuid'=>null,'phone'=>$phone,'type'=>'text','text'=>'otra vez']);
foreach($e['store']->claim('inbox') as $j)$e['inbound']->processOne($j);
po((int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('contacts'))['n']===1,'same phone, same contact');

// 3. Preference events from phone-only users are handled instead of failing forever.
$e['inbound']->accept(['kind'=>'preference','key'=>'pref:1','bsuid'=>null,'phone'=>$phone,'value'=>'stop']);
$j=$e['store']->claim('inbox')[0];
po($e['inbound']->processOne($j)===true,'phone-only preference processed');

// 4. An event with no identity at all is still invalid and goes through failure handling.
$e2=po_env();
$e2['inbound']->accept(['kind'=>'message','key'=>'msg:none','wamid'=>'wamid.n','bsuid'=>null,'phone'=>null,'type'=>'text','text'=>'x']);
po($e2['inbound']->processOne($e2['store']->claim('inbox')[0])===false,'identity-less event fails');

// 5. Erasing a contact removes its phone-only inbox rows (matched by phone reference), not other people's.
$e=po_env();
$e['inbound']->accept(['kind'=>'message','key'=>'msg:a','wamid'=>'wamid.a','bsuid'=>null,'phone'=>'573001112233','type'=>'text','text'=>'A']);
$e['inbound']->accept(['kind'=>'message','key'=>'msg:b','wamid'=>'wamid.b','bsuid'=>null,'phone'=>'573009998877','type'=>'text','text'=>'B']);
foreach($e['store']->claim('inbox') as $j)$e['inbound']->processOne($j);
// processed rows are 'done'; add fresh unprocessed ones for both people
$e['inbound']->accept(['kind'=>'message','key'=>'msg:a2','wamid'=>'wamid.a2','bsuid'=>null,'phone'=>'573001112233','type'=>'text','text'=>'A2']);
$e['inbound']->accept(['kind'=>'message','key'=>'msg:b2','wamid'=>'wamid.b2','bsuid'=>null,'phone'=>'573009998877','type'=>'text','text'=>'B2']);
$a=$e['store']->contactByPhone('573001112233');
$conversationA=$e['store']->conversation((int)$a['id']);
(new Satisfaction($e['store']))->request((int)$conversationA['id']);
(new Satisfaction($e['store']))->record((int)$conversationA['id'],'5');
po($e['store']->meta('csat_score:'.$conversationA['id'])!==null,'csat score stored before erase');
(new Privacy($e['store'],$e['config']))->eraseContact((int)$a['id'],'test');
$left=array_column($e['db']->all('SELECT event_key FROM '.$e['db']->table('inbox')),'event_key');
po(!in_array('msg:a',$left,true)&&!in_array('msg:a2',$left,true),'erased contact has no inbox rows left');
po(in_array('msg:b',$left,true)&&in_array('msg:b2',$left,true),'other contact inbox rows untouched');
po($e['store']->meta('csat_score:'.$conversationA['id'])===null,'erase removes the contact csat score');

// 6. Retention purges expired meta rows (csat scores, stale requests, expired AI cache) and keeps fresh ones.
$e=po_env();$now=$e['clock']->now();$cutoff=$now-30*86400;
$e['store']->meta('csat_score:1',Store::json(['score'=>5,'at'=>$cutoff-10,'source'=>'inbound']));
$e['store']->meta('csat_score:2',Store::json(['score'=>4,'at'=>$now-60,'source'=>'inbound']));
$e['store']->meta('csat_request:1',(string)($cutoff-10));
$e['store']->meta('csat_request:2',(string)($now-60));
$e['store']->meta('ai:cache:old',Store::json(['text'=>'t','usage'=>[],'expires_at'=>$now-1]));
$e['store']->meta('ai:cache:live',Store::json(['text'=>'t','usage'=>[],'expires_at'=>$now+600]));
$e['store']->meta('schema_version_probe','keep');
(new Privacy($e['store'],$e['config']))->purge($cutoff);
po($e['store']->meta('csat_score:1')===null&&$e['store']->meta('csat_score:2')!==null,'old csat score purged, fresh kept');
po($e['store']->meta('csat_request:1')===null&&$e['store']->meta('csat_request:2')!==null,'old csat request purged, fresh kept');
po($e['store']->meta('ai:cache:old')===null&&$e['store']->meta('ai:cache:live')!==null,'expired ai cache purged, live kept');
po($e['store']->meta('schema_version_probe')==='keep','unrelated meta rows untouched');

// 7. Real Meta messages carry BOTH the phone and the BSUID: they must link to the contact we already know by phone (or by BSUID),
//    never fork a second contact for the same person.
$e=po_env();$phone='573005556677';$bsuid='CO.900000000000001';
$known=$e['store']->contact(null,$phone,'Cliente');                       // e.g. created by an earlier template send
$e['inbound']->accept(['kind'=>'message','key'=>'both:1','wamid'=>'w.both.1','bsuid'=>$bsuid,'phone'=>$phone,'name'=>'Cliente','type'=>'text','text'=>'Hola','timestamp'=>$e['clock']->now()]);
$row=po_inbox($e,'both:1');
po(!str_contains((string)$row['payload'],$phone),'the inbox payload still holds no plaintext phone when a BSUID is present');
df_drain_po($e);
po((int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('contacts'))['n']===1,'one person, one contact (phone-known contact is linked, not duplicated)');
$c=$e['store']->contactById((int)$known['id']);
po($c['bsuid']===$bsuid&&$c['phone_hash']!==null,'the contact now holds both identifiers');
po((int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('messages').' WHERE contact_id=?',[(int)$known['id']])['n']===1,'the inbound message is stored on that contact');
po((int)$c['last_inbound_at']>0,'the 24h window starts on the contact we can reply to');
// BSUID-known contact that later shows its phone gets the phone attached.
$e=po_env();$k2=$e['store']->contact($bsuid,null,'Cliente');
$e['inbound']->accept(['kind'=>'message','key'=>'both:2','wamid'=>'w.both.2','bsuid'=>$bsuid,'phone'=>$phone,'type'=>'text','text'=>'Hola','timestamp'=>$e['clock']->now()]);
df_drain_po($e);
po((int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('contacts'))['n']===1&&$e['store']->contactByPhone($phone)!==null,'a BSUID-known contact learns its phone from a later message');
// Erasure finds events by the phone hash even when a BSUID was present.
$e['inbound']->accept(['kind'=>'status','key'=>'both:st','wamid'=>'w.both.st','status'=>'delivered','opaque'=>null,'errors'=>[],'bsuid'=>null,'phone'=>$phone]);
(new Privacy($e['store'],$e['config']))->eraseContact((int)$k2['id'],'test');
po($e['db']->one('SELECT id FROM '.$e['db']->table('inbox').' WHERE event_key=?',['both:st'])===null,'erasure removes phone-keyed receipts of a contact that also had a BSUID');

echo "BCC phone-only and privacy checks passed.\n";
