<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
use Bakata\Core\WhatsApp\{Config,MetaSandboxReadiness};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC sandbox: '.$label);}

// Closed by default: nothing configured.
$empty=new MetaSandboxReadiness(new Config());
$report=$empty->report();
co(!$report['ready'],'not ready by default');
foreach(['secret:ACCESS_TOKEN','secret:APP_SECRET','secret:VERIFY_TOKEN','setting:phone_number_id','setting:waba_id','webhook:public_https'] as $name)
    co(in_array($name,$report['missing'],true),'missing reported: '.$name);
co($report['manual']===MetaSandboxReadiness::MANUAL&&in_array('sandbox:authorization',$report['manual'],true),'manual steps are explicit');
foreach($report['items'] as $value)co(is_bool($value),'items are booleans only');

// Fully configured sandbox: automatic prerequisites complete, authorization still manual.
$secrets=['ACCESS_TOKEN'=>'super-token','APP_SECRET'=>'super-secret','VERIFY_TOKEN'=>'verify-value'];
$config=new Config(['phone_number_id'=>'123456789','waba_id'=>'987654321'],static fn(string $n):?string=>$secrets[$n]??null);
$sandbox=new MetaSandboxReadiness($config,'https://shop.example.co');
$report=$sandbox->report();
co($report['ready']&&$report['missing']===[],'ready when every automated prerequisite exists');
co(str_contains($sandbox->summary(),'número de prueba')&&str_contains($sandbox->summary(),'autorización'),'summary states the manual steps');

// Transport and kill switch still gate readiness.
co(!(new MetaSandboxReadiness($config,'http://shop.example.co'))->report()['ready'],'public HTTPS is required');
$killed=new Config(['phone_number_id'=>'123456789','waba_id'=>'987654321'],static fn(string $n):?string=>$secrets[$n]??null,true);
co(!(new MetaSandboxReadiness($killed,'https://shop.example.co'))->report()['ready'],'kill switch closes readiness');

// Values never appear in the report or summary.
$serialized=json_encode($report).$sandbox->summary();
foreach(['super-token','super-secret','verify-value','123456789','987654321'] as $value)co(!str_contains($serialized,$value),'no value leaked: '.$value);

echo "BCC sandbox readiness: OK\n";
