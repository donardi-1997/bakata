<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Bedrock.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Control.php';
use Bakata\Core\WhatsApp\{AiBudget,Config,ContractValidator,ControlProjection,FixedClock,IdentityVerifier,Migrator,PdoDb,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC control contract: '.$label);}

$schemaPath=__DIR__.'/../services/contracts/bcs/control-projection-v1.schema.json';
co(is_file($schemaPath),'versioned schema exists');
$schema=json_decode((string)file_get_contents($schemaPath),true);
co(is_array($schema)&&($schema['$schema']??'')==='https://json-schema.org/draft/2020-12/schema','schema is draft 2020-12 JSON');
co(($schema['properties']['privacy']['properties']['contains_pii']['const']??null)===false,'schema forbids PII');

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$cfg=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'control-test-key':null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$cfg);
$control=new ControlProjection($store,$cfg);

// Empty but healthy database: a complete, valid, non-PII document.
$p=$control->build(0,$clock->now()+1);
co($p['schema']==='bakata-bcs-control-v1','schema id');
co(ContractValidator::validate($p,$schema)===[],'empty projection validates: '.implode('; ',ContractValidator::validate($p,$schema)));
co(ContractValidator::piiFindings($p)===[],'empty projection has no PII');
co($p['privacy']===['aggregate_only'=>true,'contains_pii'=>false],'privacy invariants');
foreach(['live_send','campaigns','order_writes','ai_external','kill_switch'] as $flag)co($p['activation'][$flag]===false,'activation false: '.$flag);
co($p['activation']['ai_provider']==='rules'&&$p['health']['ok']===true,'safe defaults and healthy empty state');
co($p['messages']['recorded']===0&&$p['conversations']['total']===0,'zeroed counters');
foreach(['resolution_rate','first_response_seconds','csat_average','cost_per_resolution_minor','messages_per_conversation'] as $key)
    co($p['metrics'][$key]===null,'empty metric is unknown: '.$key);

// Populate operational data through the public store API only.
$contact=$store->contact('CO.control','573001112233','Ana');
$conversation=$store->conversation((int)$contact['id']);
$store->addMessage($conversation,'in','text','hola','customer','wamid.in.1');
$store->addMessage($conversation,'out','text','respuesta','agent','wamid.out.1',null,null,'sent');
$store->setMode((int)$conversation['id'],'human',7,'test');
$store->audit('system','ai.injection_blocked','agent','guard');
$store->audit('system','ai.fallback','agent','rules',['reason'=>'bedrock_http_500']);
$store->bump(AiBudget::KEY,86400,120);
$store->bump('identity:fail:'.$contact['id'],IdentityVerifier::LOCK_SECONDS,IdentityVerifier::MAX_FAILURES);
$db->insert('attributions',['order_id'=>91,'contact_id'=>(int)$contact['id'],'source'=>'cart_recovery','outbox_id'=>0,'revenue_minor'=>125000,'created_at'=>$clock->now()]);

$p=$control->build(0,$clock->now()+1);
co(ContractValidator::validate($p,$schema)===[],'populated projection validates');
co($p['conversations']['total']===1&&$p['conversations']['human']===1&&$p['conversations']['assigned']===1,'conversation aggregates');
co($p['messages']['recorded']===2&&$p['messages']['inbound']===1&&$p['messages']['outbound']===1&&$p['messages']['sent']===1,'message aggregates');
co($p['quality']['injection_blocked']===1&&$p['quality']['ai_fallbacks']===1,'quality aggregates');
co($p['ai']['spent_micros_usd']===120,'AI spend aggregate');
co($p['health']['identity_locked']===1,'identity lock aggregate');
co($p['commerce']['recovered_revenue_minor']===125000&&$p['commerce']['profitability_minor']===null,'commerce aggregates with explicit unknown profitability');
co(($p['quality']['satisfaction']['responses']??null)===0,'satisfaction aggregate starts empty');
$csat=new \Bakata\Core\WhatsApp\Satisfaction($store,$clock);
$csat->request(1);$csat->record(1,'5');
$p=$control->build(0,$clock->now()+1);
co(($p['quality']['satisfaction']['responses']??0)===1&&($p['quality']['satisfaction']['average']??null)===5.0,'satisfaction aggregate published to Control');
co(ContractValidator::validate($p,$schema)===[],'projection with satisfaction validates');

// Consolidated resolution and latency metrics are derived, never invented.
$second=$store->contact('CO.second','573002223333','Luis');
$secondConversation=$store->conversation((int)$second['id']);
$store->closeConversation((int)$secondConversation['id'],'test');
$p=$control->build(0,$clock->now()+1);
co(($p['metrics']['resolution_rate']??null)===0.5,'resolution rate is closed over total');
co(($p['metrics']['first_response_seconds']??null)===0,'first response latency');
co(($p['metrics']['csat_average']??null)===5.0,'CSAT average metric');
co(($p['metrics']['cost_per_resolution_minor']??null)===0,'cost per resolution');
co(($p['metrics']['messages_per_conversation']??null)===1.0,'messages per conversation');
co(ContractValidator::validate($p,$schema)===[],'projection with metrics validates');
co(ContractValidator::piiFindings($p)===[],'metrics contain no PII');

// The projection never contains the seeded identity or message body.
$json=json_encode($p,JSON_UNESCAPED_UNICODE);
foreach(['573001112233','CO.control','Ana','hola','respuesta','wamid.in.1'] as $sensitive)co(!str_contains($json,$sensitive),'projection omits: '.$sensitive);

// Publisher does not require WordPress in CLI context and returns the document.
co($control->publish(0,$clock->now()+1)['schema']==='bakata-bcs-control-v1','publish returns document without WordPress');
$export=json_decode($control->export(0,$clock->now()+1),true);
co(is_array($export)&&ContractValidator::validate($export,$schema)===[],'JSON export validates');

// PII is rejected even when the versioned schema file is not shipped with the plugin.
$leaky=$p;$leaky['health']['contact_phone']='573001112233';
$threw=false;
try{ControlProjection::assertContract($leaky,null);}
catch(DomainException $e){$threw=true;co(!str_contains($e->getMessage(),'573001112233'),'violation message never echoes the PII value');}
co($threw,'PII rejected without schema');
ControlProjection::assertContract($p,null);
co(true,'clean projection passes without schema');

// Negative contract tests: the validator rejects real violations.
$missing=$p;unset($missing['health']['ok']);
co(ContractValidator::validate($missing,$schema)!==[],'missing required field rejected');
$wrong=$p;$wrong['messages']['sent']='1';
co(ContractValidator::validate($wrong,$schema)!==[],'wrong type rejected');
$extra=$p;$extra['health']['phone']='x';
co(ContractValidator::validate($extra,$schema)!==[],'additional property rejected');
$const=$p;$const['schema']='bakata-bcs-control-v0';
co(ContractValidator::validate($const,$schema)!==[],'const mismatch rejected');
$enum=$p;$enum['activation']['ai_provider']='meta-agent';
co(ContractValidator::validate($enum,$schema)!==[],'enum mismatch rejected');

// PII scanner catches leaked identities in any string position.
$leak=$p;$leak['quality']['avg_response_seconds']='573001112233';
co(ContractValidator::piiFindings($leak)!==[],'phone-like value detected');
$leak=$p;$leak['activation']['ai_provider']='cliente@example.com';
co(ContractValidator::piiFindings($leak)!==[],'email value detected');
$leak=$p;$leak['activation']['ai_provider']='CO.abc123';
co(ContractValidator::piiFindings($leak)!==[],'BSUID value detected');
$leak=$p;$leak['health']['contact_name']='Ana';
co(ContractValidator::piiFindings($leak)!==[],'forbidden key detected');

// CLI transport payload: pure, bounded and fail-closed.
co(ControlProjection::cliPayload(null)===['exit'=>3,'json'=>null,'error'=>'projection-unavailable'],'CLI unavailable');
$wrong=$p;$wrong['schema']='bakata-bcs-control-v0';
co(ControlProjection::cliPayload($wrong)['exit']===5,'CLI rejects an unsupported schema');
$leaky=$p;$leaky['privacy']['contains_pii']=true;
co(ControlProjection::cliPayload($leaky)['error']==='projection-privacy-invalid','CLI rejects a privacy violation');
$oversized=$p;$oversized['transport_note']=str_repeat('x',70000);
co(ControlProjection::cliPayload($oversized)['exit']===4,'CLI rejects oversize documents');
co(ControlProjection::cliPayload($p,1)===ControlProjection::cliPayload($p,1024),'CLI clamps the minimum limit');
$invalid=$p;$invalid['transport_note']="\xB1\x31";
co(ControlProjection::cliPayload($invalid)['error']==='projection-encoding-invalid','CLI rejects invalid UTF-8');
$ok=ControlProjection::cliPayload($p);
// JSON does not preserve int vs float (5.0 becomes 5): compare values, not PHP types.
co($ok['exit']===0&&json_decode((string)$ok['json'],true)==$p&&strlen((string)$ok['json'])<=ControlProjection::MAX_TRANSPORT_BYTES,'CLI payload roundtrips');

// Private atomic export for Control's read_export transport (no wp-cli).
$tmp=sys_get_temp_dir().'/bcs-export-'.bin2hex(random_bytes(6));
$cleanup=static function(string $dir):void{
    if(!is_dir($dir)&&!is_link($dir))return;
    if(is_link($dir)){@unlink($dir);return;}
    foreach(scandir($dir)?:[] as $entry){
        if($entry==='.'||$entry==='..')continue;
        $path=$dir.'/'.$entry;
        if(is_link($path)||is_file($path))@unlink($path);
    }
    @rmdir($dir);
};
mkdir($tmp,0700);
$linkDir=$tmp.'-link';$targetDir=$tmp.'-target';
try{
    $export=$control->exportTo(0,$clock->now()+1,$tmp);
    co($export['ok']===true&&$export['reason']==='exported'&&$export['bytes']>0,'atomic export succeeds');
    $path=$tmp.'/control-projection.json';
    co(is_file($path)&&!is_link($path),'export is a regular file');
    $decoded=json_decode((string)file_get_contents($path),true);
    co(is_array($decoded)&&ContractValidator::validate($decoded,$schema)===[]&&ContractValidator::piiFindings($decoded)===[],'exported document validates and has no PII');
    co(($decoded['schema']??'')==='bakata-bcs-control-v1','exported schema');
    $missing=$control->exportTo(0,$clock->now()+1,$tmp.'-missing');
    co($missing['ok']===false&&$missing['reason']==='export_dir_unavailable','missing directory fails closed');
    symlink($tmp,$linkDir);
    co($control->exportTo(0,$clock->now()+1,$linkDir)['reason']==='export_dir_unavailable','symlink directory rejected');
    mkdir($targetDir,0700);
    symlink($targetDir.'/elsewhere.json',$targetDir.'/control-projection.json');
    co($control->exportTo(0,$clock->now()+1,$targetDir)['reason']==='target_is_symlink','symlink target rejected');
} finally {
    $cleanup($targetDir);$cleanup($linkDir);$cleanup($tmp);
}

echo "BCC control contract: OK\n";
