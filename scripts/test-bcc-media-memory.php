<?php
declare(strict_types=1);
// WA-13 offline check: PHP memory the largest video needs on top of the application, when the panel stores it
// and when the worker uploads it. Synthetic data only.
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Media.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Operator.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,CloudApi,CloudSender,Config,Dispatcher,FixedClock,HttpResponse,HttpTransport,MediaLibrary,Migrator,Operator,PdoDb,Policy,Store};
function ok(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC media memory: $l\n");exit(1);}}
const MIB=1048576;
/** Stands in for WordPress: the worker runs with PHP's 128M, and the application takes an unknown part of it. */
function wp_raise_memory_limit(string $context='admin'):void{$GLOBALS['raised'][]=$context;}

/** Keeps nothing of the body, like the commerce proxy, which hands the same string to cURL. */
final class MeasuringTransport implements HttpTransport
{
    public int $uploaded=0;
    public int $heldWhileSending=0;
    public function request(string $method,string $url,array $headers,?string $body,int $timeout):HttpResponse
    {
        if(str_ends_with($url,'/media')){ok(($GLOBALS['raised']??[])===['admin'],'the worker raises the memory limit before uploading');$this->uploaded=strlen((string)$body);return new HttpResponse(200,'{"id":"55555"}');}
        $this->heldWhileSending=memory_get_usage();
        return new HttpResponse(200,'{"messages":[{"id":"wamid.M"}]}');
    }
}

$base=sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-memory-'.bin2hex(random_bytes(6));mkdir($base);$root=$base.'/bakata-private-media';
register_shutdown_function(static function()use($base,$root):void{foreach(glob($root.'/{,.}[!.]*',GLOB_BRACE)?:[] as $f)@unlink($f);@rmdir($root);@rmdir($base);});
$db=PdoDb::memory();$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC'));
$cfg=new Config(['live_send'=>true,'phone_number_id'=>'123456789'],static fn($n)=>match($n){'HASH_KEY'=>'k','ACCESS_TOKEN'=>'test-token',default=>null});
(new Migrator($db))->migrate();$st=new Store($db,$clock,$cfg);$policy=new Policy($st,$cfg,$clock);$http=new MeasuringTransport();
$library=new MediaLibrary($st,$root,static fn():float=>1e12);
$c=$st->contact('CO.memory','573001112233','Ana');$con=$st->conversation((int)$c['id']);$db->update('contacts',['last_inbound_at'=>$clock->now()-60],['id'=>(int)$c['id']]);
$st->setMode((int)$con['id'],'human',null,'test');
$dispatcher=new Dispatcher($st,$policy,$cfg,$clock,new CloudSender(new CloudApi($cfg,$http),$cfg,$library),new CircuitBreaker($st,$cfg,$clock),new BudgetGuard($st,$cfg));

// The panel: the request holds the file it read while it stores and queues it.
$bytes=str_pad("\0\0\0\x10ftypmp42\0\0\0\0\0\0\0\x2cmoov\0\0\0\x24trak\0\0\0\x1cmdia\0\0\0\x14hdlr\0\0\0\0\0\0\0\0vide\0\0\0\0mdatframes",Operator::MAX_VIDEO,'v');
$before=memory_get_usage();memory_reset_peak_usage();
$row=Operator::sendMedia($st,(int)$con['id'],$bytes,'Mira','wp:7',null,$library);
$panel=memory_get_peak_usage()-$before;
unset($bytes);

// The worker: read the private file, build the multipart body, upload, then send the message.
$before=memory_get_usage();memory_reset_peak_usage();
$result=$dispatcher->run();
$worker=memory_get_peak_usage()-$before;
ok($result['sent']===1&&$st->outbox((int)$row['id'])['status']==='sent','the 16 MiB video is sent');
ok($http->uploaded>Operator::MAX_VIDEO&&$http->uploaded<=Operator::MAX_VIDEO+65536,'upload body size');
$held=$http->heldWhileSending-$before;

printf("BCC media memory: panel peak +%.1f MiB over the file it read, worker peak +%.1f MiB, held while sending +%.1f MiB\n",$panel/MIB,$worker/MIB,$held/MIB);
ok($panel<=4*MIB,'the panel makes no second copy of the file');
ok($worker<=40*MIB,'the upload holds at most the file and its multipart body');
ok($held<=4*MIB,'no copy of the file is kept while the message is sent');
echo "BCC media memory checks passed.\n";
