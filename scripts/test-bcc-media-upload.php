<?php
declare(strict_types=1);
// WA-13 offline checks: media upload through the Cloud API client and image/video payloads. Synthetic data only.
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';

use Bakata\Core\WhatsApp\{CloudApi,Config,FakeTransport,HttpResponse,MessageBuilder,MetaApiException,TransportException};

function check(bool $ok,string $label): void { if (!$ok) { throw new RuntimeException('BCC media upload assertion failed: '.$label); } }
function throws(callable $fn,string $class,string $label): Throwable {
    try { $fn(); } catch (Throwable $e) { check($e instanceof $class,$label.' ('.get_class($e).')'); return $e; }
    throw new RuntimeException('BCC media upload assertion failed: '.$label.' did not throw');
}

$lookup=static fn(string $n): ?string => $n==='ACCESS_TOKEN'?'test-token':null;
$config=new Config(['phone_number_id'=>'123456789'],$lookup);
$http=new FakeTransport();
$api=new CloudApi($config,$http);

// --- Upload: multipart string body with the file bytes untouched.
$bytes="\x89PNG\r\n\x1a\n\x00\xff".implode('',array_map('chr',range(0,255)))."\r\n--end\r\n";
foreach (['image/jpeg'=>'photo.jpg','image/png'=>'photo.png','video/mp4'=>'video.mp4'] as $mime=>$file) {
    $http->push(new HttpResponse(200,'{"id":"1037543291543636"}'));
    check($api->uploadMedia($bytes,$mime)==='1037543291543636','media id returned: '.$mime);
    $request=$http->requests[count($http->requests)-1];
    check($request['method']==='POST' && $request['url']==='https://graph.facebook.com/v24.0/123456789/media','upload route');
    check(array_keys($request['headers'])===['Authorization','Content-Type'] && $request['headers']['Authorization']==='Bearer test-token','upload headers');
    check(preg_match('~\Amultipart/form-data; boundary=([A-Za-z0-9-]{20,70})\z~',$request['headers']['Content-Type'],$m)===1,'multipart content type');
    $b=$m[1];
    $expected="--$b\r\nContent-Disposition: form-data; name=\"messaging_product\"\r\n\r\nwhatsapp\r\n"
        ."--$b\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\n$mime\r\n"
        ."--$b\r\nContent-Disposition: form-data; name=\"file\"; filename=\"$file\"\r\nContent-Type: $mime\r\n\r\n"
        .$bytes."\r\n--$b--\r\n";
    check($request['body']===$expected,'multipart body: '.$mime);
}
// The largest allowed file fits the proxy's limit of 16 MiB plus 64 KiB.
$http->push(new HttpResponse(200,'{"id":"55555"}'));
$api->uploadMedia(str_repeat('a',16*1024*1024),'video/mp4');
check(strlen($http->requests[count($http->requests)-1]['body'])<=16*1024*1024+65536,'multipart overhead');

// --- Invalid input sends nothing.
$before=count($http->requests);
throws(fn()=>$api->uploadMedia('','image/png'),InvalidArgumentException::class,'empty file');
throws(fn()=>$api->uploadMedia(str_repeat('a',16*1024*1024+1),'video/mp4'),InvalidArgumentException::class,'over 16 MiB');
throws(fn()=>$api->uploadMedia('x','image/gif'),InvalidArgumentException::class,'unsupported type');
throws(fn()=>$api->uploadMedia('x',"image/png\r\nX: y"),InvalidArgumentException::class,'type injection');
throws(fn()=>(new CloudApi(new Config([],$lookup),$http))->uploadMedia('x','image/png'),InvalidArgumentException::class,'no phone id');
throws(fn()=>(new CloudApi(new Config(['phone_number_id'=>'123456789']),$http))->uploadMedia('x','image/png'),LogicException::class,'no token');
check(count($http->requests)===$before,'rejected input sends no request');

// --- Errors map like send.
$http->push(new HttpResponse(429,'{"error":{"code":130429,"message":"Rate limit hit"}}'));
$e=throws(fn()=>$api->uploadMedia('x','image/png'),MetaApiException::class,'throttled');
check($e->retryable && $e->metaCode===130429 && $e->httpStatus===429,'throttling retryable');
$http->push(new HttpResponse(400,'{"error":{"code":131053,"message":"Media upload error"}}'));
$e=throws(fn()=>$api->uploadMedia('x','image/png'),MetaApiException::class,'rejected file');
check(!$e->retryable && $e->metaCode===131053 && $e->getMessage()==='Media upload error','rejected file is final');
$http->push(new HttpResponse(502,'<html>'));
$e=throws(fn()=>$api->uploadMedia('x','image/png'),MetaApiException::class,'gateway error');
check($e->retryable && $e->httpStatus===502,'gateway error retryable');
foreach (['{}','{"id":""}','{"id":12}'] as $answer) {
    $http->push(new HttpResponse(200,$answer));
    $e=throws(fn()=>$api->uploadMedia('x','image/png'),MetaApiException::class,'missing media id: '.$answer);
    check(!$e->retryable && $e->httpStatus===200,'missing media id is final');
}
$http->push(new TransportException('timeout'));
throws(fn()=>$api->uploadMedia('x','image/png'),TransportException::class,'timeout surfaces as ambiguous');

// --- Image and video payloads.
$to=['to'=>'573001112233'];
foreach (['image','video'] as $type) {
    check(MessageBuilder::$type($to,'1037543291543636','intent:7')===['messaging_product'=>'whatsapp','recipient_type'=>'individual',
        'to'=>'573001112233','type'=>$type,$type=>['id'=>'1037543291543636'],'biz_opaque_callback_data'=>'intent:7'],$type.' without caption');
    check(MessageBuilder::$type(['recipient'=>'CO.1'],'55555','x',"  Así se ve \n")[$type]===['id'=>'55555','caption'=>'Así se ve'],$type.' caption');
    check(MessageBuilder::$type($to,'55555','x','   ')[$type]===['id'=>'55555'],$type.' blank caption omitted');
    check(mb_strlen(MessageBuilder::$type($to,'55555','x',str_repeat('ñ',1024))[$type]['caption'])===1024,$type.' 1024 characters');
    throws(fn()=>MessageBuilder::$type($to,'55555','x',str_repeat('ñ',1025)),InvalidArgumentException::class,$type.' caption too long');
    throws(fn()=>MessageBuilder::$type($to,'../me','x'),InvalidArgumentException::class,$type.' media id');
    throws(fn()=>MessageBuilder::$type($to,'55555','bad opaque!'),InvalidArgumentException::class,$type.' opaque');
}
// The built payload goes out through send.
$http->push(new HttpResponse(200,'{"messages":[{"id":"wamid.IMG"}]}'));
check($api->send(MessageBuilder::image($to,'55555','intent:8'))->wamid==='wamid.IMG','image send');
echo "BCC media upload checks passed.\n";
