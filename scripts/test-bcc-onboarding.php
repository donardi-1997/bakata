<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
use Bakata\Core\WhatsApp\{Config,MetaOnboarding};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC onboarding: '.$label);}

// Closed by default: nothing is claimed as done.
$empty=(new MetaOnboarding(new Config(),'http://localhost:8080/wp-json/bakata-bcc/v1/webhook'))->report();
co($empty['completed']===0&&$empty['total']===8,'nothing complete by default');
foreach($empty['steps'] as $step){
    co($step['done']===false,'step not done: '.$step['id']);
    co(is_string($step['detail'])&&is_bool($step['manual']),'step shape: '.$step['id']);
}
co(count(array_unique(array_column($empty['steps'],'id')))===8,'unique step ids');
$byId=array_column($empty['steps'],null,'id');
co($byId['webhook_url']['done']===false,'http webhook is not accepted');

// Configured sandbox: automatic prerequisites only; manual steps stay explicit.
$secrets=['ACCESS_TOKEN'=>'onboarding-token','APP_SECRET'=>'onboarding-secret','VERIFY_TOKEN'=>'onboarding-verify'];
$config=new Config(['phone_number_id'=>'123456789','waba_id'=>'987654321'],static fn(string $n):?string=>$secrets[$n]??null);
$report=(new MetaOnboarding($config,'https://shop.example.co/wp-json/bakata-bcc/v1/webhook'))->report();
$byId=array_column($report['steps'],null,'id');
foreach(['credentials','phone_number_id','waba_id','webhook_url'] as $id)co($byId[$id]['done']===true,'automatic step done: '.$id);
foreach(['app','webhook_subscription','test_number','authorization'] as $id)co($byId[$id]['done']===false&&$byId[$id]['manual']===true,'manual step pending: '.$id);
co($report['completed']===4,'four automatic prerequisites');
co($byId['webhook_url']['detail']==='https://shop.example.co/wp-json/bakata-bcc/v1/webhook','webhook URL is shown as a non-secret detail');

// Secret values never reach the report.
$serialized=json_encode($report);
foreach(['onboarding-token','onboarding-secret','onboarding-verify','123456789','987654321'] as $value)co(!str_contains($serialized,$value),'no value leaked: '.$value);

// Partial configuration is reported per step, not as success.
$partial=(new MetaOnboarding(new Config(['phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='ACCESS_TOKEN'?'only-token':null),'https://x.example.co/webhook'))->report();
$byId=array_column($partial['steps'],null,'id');
co($byId['phone_number_id']['done']===true&&$byId['credentials']['done']===false&&$byId['waba_id']['done']===false,'partial state is explicit');
co($partial['completed']===2,'two automatic prerequisites in the partial state');

// Deterministic.
co((new MetaOnboarding($config,'https://shop.example.co/wp-json/bakata-bcc/v1/webhook'))->report()===$report,'deterministic report');

echo "BCC onboarding: OK\n";
