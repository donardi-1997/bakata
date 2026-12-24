<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Marketing.php';require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,LogisticsGateway,LogisticsNotifications,Marketing,Migrator,PdoDb,Policy,Store,TemplateAllowlist};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC templates: '.$label);}
final class TemplateLogistics implements LogisticsGateway
{
    public function lookup(int $orderId):?array{return ['status'=>'dispatched','tracking'=>'TRK','order_status'=>'processing'];}
}
function base(): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config(['campaigns'=>true],static fn(string $n):?string=>$n==='HASH_KEY'?'template-key':null);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);
    return [$db,$clock,$config,$store,new Policy($store,$config,$clock)];
}

// Allowlist normalization and matching.
$entries=TemplateAllowlist::normalize(['Bcc_Order:ES_CO','bcc_order:es_co','invalid','x:y','a b:es']);
co($entries===['bcc_order:es_co'],'normalization: '.implode(',',$entries));
co((new TemplateAllowlist([]))->allowed('anything','es_CO'),'empty allowlist does not restrict');
co((new TemplateAllowlist(['bcc_order:es_co']))->allowed('bcc_order','es_CO'),'listed template allowed');
co(!(new TemplateAllowlist(['bcc_order:es_co']))->allowed('other','es_CO'),'unlisted template blocked');
co((new TemplateAllowlist(['bcc_order:es_co']))->allowed('BCC_ORDER','ES_CO'),'matching is case-insensitive');
co((new TemplateAllowlist())->save()===false,'save without WordPress fails closed');
$many=[];for($i=0;$i<300;$i++)$many[]='t'.$i.':es';
co(count(TemplateAllowlist::normalize($many))===TemplateAllowlist::MAX,'entries are capped');

// Logistics templates honor the allowlist only when it is non-empty.
[$db,$clock,$config,$store,$policy]=base();
$contact=$store->contact('CO.tpl','573001112233','Ana');
$db->insert('templates',['name'=>'bcc_order_dispatched','language'=>'es_CO','category'=>'UTILITY','status'=>'APPROVED','purpose'=>'utility','synced_at'=>$clock->now()]);
$blocked=new LogisticsNotifications(new TemplateLogistics(),$store,$config,new TemplateAllowlist(['other:es_co']));
co($blocked->enqueue(9,(int)$contact['id'],'dispatched',[],'one')['reason']==='template_not_allowed','logistics blocked by allowlist');
$open=new LogisticsNotifications(new TemplateLogistics(),$store,$config,new TemplateAllowlist());
co($open->enqueue(9,(int)$contact['id'],'dispatched',[],'two')['created']===true,'empty allowlist permits logistics');
$listed=new LogisticsNotifications(new TemplateLogistics(),$store,$config,new TemplateAllowlist(['bcc_order_dispatched:es_CO']));
co($listed->enqueue(9,(int)$contact['id'],'dispatched',[],'three')['created']===true,'listed logistics template permitted');

function campaign(?TemplateAllowlist $allowlist): array
{
    [$db,$clock,$config,$store,$policy]=base();
    $contact=$store->contact('CO.campaign','573001112233','Ana');
    $policy->consent((int)$contact['id'],'marketing',true,'test');
    $db->insert('templates',['name'=>'bcc_campaign','language'=>'es_CO','category'=>'MARKETING','status'=>'APPROVED','purpose'=>'marketing','synced_at'=>$clock->now()]);
    $marketing=new Marketing($store,$policy,$config,$clock,$allowlist);
    $id=$marketing->createCampaign('Prueba','bcc_campaign','es_CO',['contact_ids'=>[(int)$contact['id']]],1);
    co($marketing->approve($id,1),'campaign approved');
    return [$marketing->expand($id),$db];
}
[$result]=campaign(new TemplateAllowlist(['other:es_co']));
co(($result['blocked']??'')==='template_not_allowed'&&($result['created']??1)===0,'campaign blocked by allowlist');
[$result]=campaign(new TemplateAllowlist(['bcc_campaign:es_CO']));
co(($result['planned']??0)===1&&($result['created']??0)===1,'listed campaign template planned');
[$result,$db]=campaign(null);
co(($result['planned']??0)===1&&($result['created']??0)===1,'default campaign behavior unchanged');

echo "BCC templates: OK\n";
