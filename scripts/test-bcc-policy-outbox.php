<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,Migrator,PdoDb,Policy,SimulatedSender,Store};
function po(bool $ok,string $s):void{if(!$ok)throw new RuntimeException('BCC policy/outbox: '.$s);}
$db=PdoDb::memory();$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC'));$cfg=new Config(['monthly_budget_minor'=>10000,'price_utility_minor'=>100,'price_marketing_minor'=>100],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$st=new Store($db,$clock,$cfg);$policy=new Policy($st,$cfg,$clock);$c=$st->contact('CO.user1','573001112233','Ana');$con=$st->conversation((int)$c['id']);
po($policy->withinAttentionWindow(new DateTimeImmutable('2026-12-01 10:00:00',new DateTimeZone('America/Bogota'))),'weekday window');po(!$policy->withinAttentionWindow(new DateTimeImmutable('2026-12-01 20:00:00',new DateTimeZone('America/Bogota'))),'night blocked');po(!$policy->withinAttentionWindow(new DateTimeImmutable('2026-12-06 10:00:00',new DateTimeZone('America/Bogota'))),'sunday blocked');
po($policy->handleInbound((int)$c['id'],' STOP ')==='suppressed','stop keyword');po($policy->isSuppressed($c,'marketing'),'suppression persisted');po($policy->handleInbound((int)$c['id'],'resume')==='resumed','resume keyword');$c=$st->contactById((int)$c['id']);po(!$policy->isSuppressed($c,'marketing'),'resume removes suppression');$policy->consent((int)$c['id'],'marketing',true,'fixture',['ref'=>'unit']);po($policy->canSend($c,'marketing')[0]===true,'consent and window allow marketing');
$sender=new SimulatedSender();$dispatcher=new Dispatcher($st,$policy,$cfg,$clock,$sender,new CircuitBreaker($st,$cfg,$clock),new BudgetGuard($st,$cfg));$out=$st->enqueue('outbox:test',(int)$c['id'],'utility','template',['simulation'=>true,'text'=>'hola'],'unit',null,(int)$con['id']);$r=$dispatcher->run();po($r['sent']===1&&count($sender->sent)===1,'simulated send');po($st->outbox((int)$out['id'])['status']==='sent','outbox settled');
$bad=$st->enqueue('outbox:blocked',(int)$c['id'],'marketing','template',['simulation'=>true,'text'=>'promo'],'unit');$policy->suppress((int)$c['id'],'marketing','test');$r=$dispatcher->run();po($r['blocked']===1&&$st->outbox((int)$bad['id'])['status']==='blocked','suppressed outbox blocked');
po((new BudgetGuard($st,new Config(['monthly_budget_minor'=>0])))->allowed('utility',1)===true,'without a chosen amount nothing is blocked');echo "BCC policy and outbox checks passed.\n";
