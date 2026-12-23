<?php
declare(strict_types=1);
// Exercises Rest::webhook end to end with minimal WordPress REST stubs (no WordPress runtime needed).
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Worker.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,InboundProcessor,Migrator,PdoDb,Policy,Rest,Store,Worker};

final class WP_Error { public function __construct(public string $code,public string $message,public array $data=[]) {} public function get_error_code(): string {return $this->code;} }
final class WP_REST_Response { public function __construct(public mixed $data,public int $status) {} public function get_data(): mixed { return $this->data; } public function get_status(): int { return $this->status; } }
final class FakeRequest
{
    public function __construct(private string $method,private string $body='',private array $headers=[],private array $params=[],private string $route='/bakata-bcc/v1/webhook') {}
    public function get_method(): string { return $this->method; }
    public function get_body(): string { return $this->body; }
    public function get_header(string $name): ?string { return $this->headers[strtolower($name)]??null; }
    public function get_param(string $name): mixed { return $this->params[$name]??null; }
    public function get_route(): string { return $this->route; }
}

function rs(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC REST: '.$label);}

const APP_SECRET='rest-app-secret';
$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config([],static fn(string $n):?string=>match($n){'HASH_KEY'=>'rest-key','APP_SECRET'=>APP_SECRET,'VERIFY_TOKEN'=>'rest-verify',default=>null});
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
$processor=new InboundProcessor($store,$config,$policy);
$rest=new Rest($config,$store,$processor);
$inbox=static fn():int=>(int)$db->one('SELECT COUNT(*) n FROM '.$db->table('inbox'))['n'];
$sign=static fn(string $raw):string=>'sha256='.hash_hmac('sha256',$raw,APP_SECRET);
$payload=static fn(string $id,string $text='hola')=>json_encode(['object'=>'whatsapp_business_account','entry'=>[['changes'=>[['field'=>'messages','value'=>[
    'metadata'=>['phone_number_id'=>'1'],'contacts'=>[['user_id'=>'CO.rest','profile'=>['name'=>'Ana']]],
    'messages'=>[['from_user_id'=>'CO.rest','id'=>$id,'type'=>'text','text'=>['body'=>$text]]]]]]]]]);

// GET handshake: echoes the challenge only with the right mode and token.
$ok=$rest->webhook(new FakeRequest('GET','',[],['hub_mode'=>'subscribe','hub_verify_token'=>'rest-verify','hub_challenge'=>'abc123']));
rs($ok instanceof WP_REST_Response&&$ok->data==='abc123'&&$ok->status===200,'handshake echoes the challenge');
foreach([['subscribe','wrong-token','abc'],['unsubscribe','rest-verify','abc'],['subscribe','rest-verify','<script>']] as [$mode,$token,$challenge]){
    $r=$rest->webhook(new FakeRequest('GET','',[],['hub_mode'=>$mode,'hub_verify_token'=>$token,'hub_challenge'=>$challenge]));
    rs($r instanceof WP_Error&&$r->data['status']===403,"handshake refused: $mode/$token/$challenge");
}

// The GET handshake must reach Meta as the bare challenge in text/plain: a JSON-encoded string ("123") never matches.
$serve=static function(object $result,string $method='GET',string $route='/bakata-bcc/v1/webhook') use ($rest):array{
    $req=new FakeRequest($method,'',[],[],$route);
    ob_start();$served=Rest::servePlain(false,$result,$req,new stdClass());$out=(string)ob_get_clean();return [$served,$out];
};
[$served,$out]=$serve($ok);
rs($served===true&&$out==='abc123','handshake challenge is served raw, unquoted ('.json_encode($out).')');
[$served,$out]=$serve(new WP_REST_Response('abc123',200),'POST');
rs($served===false&&$out==='','POST responses keep the normal JSON serialisation');
[$served,$out]=$serve(new WP_REST_Response(['received'=>true],200));
rs($served===false&&$out==='','a GET that is not a string challenge is left to the default serialiser');
[$served,$out]=$serve(new WP_REST_Response('abc123',403));
rs($served===false&&$out==='','a refused handshake is not served as a challenge');
[$served,$out]=$serve(new WP_REST_Response('abc123',200),'GET','/other/v1/route');
rs($served===false&&$out==='','other routes are never touched');
[$served,$out]=$serve(new WP_REST_Response('<script>alert(1)</script>',200));
rs($served===false&&$out==='','anything that is not a safe challenge token is never echoed');

// POST: no signature, wrong signature, malformed header and a signature over a different body are all rejected before anything is stored.
$raw=$payload('wamid.rest.1');
foreach([[null,'missing signature'],['sha256='.str_repeat('0',64),'wrong signature'],['md5=abc','wrong scheme'],[$sign($raw.' '),'signature of another body'],['sha256='.strtoupper(substr($sign($raw),7)).'x','malformed digest']] as [$header,$label]){
    $r=$rest->webhook(new FakeRequest('POST',$raw,$header===null?[]:['x-hub-signature-256'=>$header]));
    rs($r instanceof WP_Error&&$r->get_error_code()==='bcc_signature'&&$r->data['status']===403,"rejected: $label");
}
rs($inbox()===0,'nothing stored for rejected requests');

// POST: valid signature is accepted, stored once, and a Meta retry of the same event is not stored twice.
$r=$rest->webhook(new FakeRequest('POST',$raw,['x-hub-signature-256'=>$sign($raw)]));
rs($r instanceof WP_REST_Response&&$r->status===200&&$r->data['accepted']===1,'valid event accepted');
$r=$rest->webhook(new FakeRequest('POST',$raw,['x-hub-signature-256'=>$sign($raw)]));
rs($r instanceof WP_REST_Response&&$r->data['received']===true&&$r->data['accepted']===0&&$inbox()===1,'duplicate delivery acknowledged but not stored again');
rs(!str_contains((string)$db->one('SELECT payload FROM '.$db->table('inbox'))['payload'],'+57'),'stored payload carries no phone');

// POST: signed but not a WhatsApp payload -> 400 with a generic message (no content echoed).
$bad=json_encode(['object'=>'page','entry'=>[]]);
$r=$rest->webhook(new FakeRequest('POST',$bad,['x-hub-signature-256'=>$sign($bad)]));
rs($r instanceof WP_Error&&$r->get_error_code()==='bcc_payload'&&$r->data['status']===400&&$r->message==='Invalid webhook','signed junk gets a generic 400');
$junk='{not json';
$r=$rest->webhook(new FakeRequest('POST',$junk,['x-hub-signature-256'=>$sign($junk)]));
rs($r instanceof WP_Error&&$r->get_error_code()==='bcc_payload','signed invalid JSON gets a generic 400');

// The webhook never processes: only the worker turns the stored event into a conversation.
rs((int)$db->one('SELECT COUNT(*) n FROM '.$db->table('conversations'))['n']===0,'webhook alone creates no conversation');
$run=(new Worker($store,$processor,null,$clock))->run();
rs($run['inbox']===1&&(int)$db->one('SELECT COUNT(*) n FROM '.$db->table('conversations'))['n']===1,'worker pass creates the conversation');

echo "BCC REST webhook checks passed.\n";
