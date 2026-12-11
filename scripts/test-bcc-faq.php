<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
use Bakata\Core\WhatsApp\{Config,FaqAgent,FaqCatalog,FaqResponder,RuleBasedAgent};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC faq: '.$label);}

// Sanitization: invalid, duplicate and oversized entries are dropped.
$clean=FaqCatalog::sanitize([
    ['id'=>'Envio','keywords'=>['Envío','envío',' entrega '],'answer'=>'  <b>Llega en 3 días</b>  '],
    ['id'=>'envio','keywords'=>['otra'],'answer'=>'duplicado'],
    ['id'=>'','keywords'=>['x'],'answer'=>'sin id'],
    ['id'=>'sin-respuesta','keywords'=>['x'],'answer'=>''], // rejected: no answer
    ['id'=>'sin-claves','keywords'=>[],'answer'=>'x'], // rejected: no keywords
    ['id'=>'largo','keywords'=>['x'],'answer'=>str_repeat('y',1001)], // rejected: too long
    ['id'=>'ok_2','keywords'=>['hola'],'answer'=>'Saludo'],
]);
co(count($clean)===2&&$clean[0]['id']==='envio'&&$clean[1]['id']==='ok_2','only valid unique entries survive');
co($clean[0]['keywords']===['envío','entrega'],'keywords are trimmed, lowercased and deduplicated');
co($clean[0]['answer']==='Llega en 3 días','answer is plain text');
$many=[];for($i=0;$i<80;$i++)$many[]=['id'=>'e'.$i,'keywords'=>['k'.$i],'answer'=>'a'.$i];
co(count(FaqCatalog::sanitize($many))===FaqCatalog::MAX_ENTRIES,'entries are capped');
$wide=['id'=>'w','keywords'=>array_map(static fn($i)=>'k'.$i,range(1,30)),'answer'=>'a'];
co(count(FaqCatalog::sanitize([$wide])[0]['keywords'])===20,'keywords are capped');

// Textarea format: comments and blanks ignored, invalid lines reported.
$parsed=FaqCatalog::parseLines("# comentario\n\nenvio | envío, entrega | Llega en 3 días\nlinea invalida\notra | hola | Hola!");
co(count($parsed['entries'])===2,'valid lines parsed');
co(count($parsed['errors'])===1&&str_contains($parsed['errors'][0],'línea 4'),'invalid line is reported with its number');
$catalog=new FaqCatalog($parsed['entries']);
co(FaqCatalog::parseLines(implode("\n",$catalog->lines()))['entries']===$catalog->entries(),'lines roundtrip');
co($catalog->save()===false,'save without WordPress fails closed');
co(FaqCatalog::fromWordPress()->entries()===[],'empty catalog outside WordPress');

// Responder and agent: FAQ match wins, otherwise deterministic fallback.
$faq=new FaqResponder($catalog->entries());
co($faq->answer('¿Cuánto tarda el envío?')['text']==='Llega en 3 días','FAQ match');
$agent=new FaqAgent($faq,new RuleBasedAgent());
$answer=$agent->answer([], '¿Cuánto tarda el envío?', []);
co(($answer['faq_id']??'')==='envio'&&$answer['text']==='Llega en 3 días','agent uses the FAQ');
$fallback=$agent->answer([], '¿Cuál es el precio?', []);
co(($fallback['tool']??null)==='catalog'&&!isset($fallback['faq_id']),'agent falls back to rules');
$emptyAgent=new FaqAgent(new FaqResponder([]),new RuleBasedAgent());
co(($emptyAgent->answer([], 'hola', [])['text']??'')!=='','empty FAQ still answers deterministically');
co((new FaqAgent(new FaqResponder([]),new RuleBasedAgent()))->answer([], 'desconocido', [])['text']!=='','unknown input gets a safe bounded answer');

echo "BCC faq: OK\n";
