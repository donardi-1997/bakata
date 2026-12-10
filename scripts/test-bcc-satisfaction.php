<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,Migrator,PdoDb,Satisfaction,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC satisfaction: '.$label);}

// Only whole-message ratings are parsed.
foreach([['5',5],[' 4 ',4],['excelente',5],['Excelente',5],['bueno',4],['regular',3],['malo',2],['pésimo',1],['pesimo',1]] as [$text,$score])
    co(Satisfaction::parse($text)===$score,'parse '.$text);
foreach(['','6','0','pedido 5','5 estrellas','hola','1 2'] as $text)co(Satisfaction::parse($text)===null,'not a rating: '.$text);

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config([],static fn(string $n):?string=>null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$config);
$csat=new Satisfaction($store,$clock);

// Without a pending survey nothing is recorded.
co($csat->record(1,'5')===null,'no survey, no rating');
co($csat->aggregate(0,$clock->now()+1)['responses']===0,'empty aggregate');

// A pending survey consumes exactly one whole-message rating.
$csat->request(1);
co($store->meta('csat_request:1')!==null,'survey requested');
co($csat->record(1,'5')===5,'rating recorded');
co($store->meta('csat_request:1')===null,'pending survey cleared');
co($csat->record(1,'4')===null,'a second message is not a rating');
$aggregate=$csat->aggregate(0,$clock->now()+1);
co($aggregate['responses']===1&&$aggregate['average']===5.0&&$aggregate['distribution'][5]===1,'aggregate after one rating');

// A new survey replaces the previous rating for the same conversation.
$clock->advance(10);
$csat->request(1);
co($csat->record(1,'2')===2,'re-rating');
$aggregate=$csat->aggregate(0,$clock->now()+1);
co($aggregate['responses']===1&&$aggregate['average']===2.0&&$aggregate['distribution'][2]===1&&$aggregate['distribution'][5]===0,'one rating per conversation');

// Multiple conversations and the period filter.
$csat->request(2);$csat->record(2,'4');
$aggregate=$csat->aggregate(0,$clock->now()+1);
co($aggregate['responses']===2&&$aggregate['average']===3.0,'average across conversations');
co($csat->aggregate($clock->now()+1,$clock->now()+2)['responses']===0,'period filter excludes older ratings');
co(array_keys((new Satisfaction($store))->aggregate(0,$clock->now()+1)['distribution'])===[1,2,3,4,5],'fixed distribution buckets');

// The audit trail stores the score, not the message text.
$audit=json_encode($db->all('SELECT detail FROM '.$db->table('audit').' WHERE action=?',['satisfaction.recorded']));
co(str_contains((string)$audit,'score')&&!str_contains((string)$audit,'csat'),'audit has score only');

// Stored values are bounded metadata, never the original message.
$raw=json_encode($db->all('SELECT k,v FROM '.$db->table('meta')));
co(!str_contains((string)$raw,'excelente')&&str_contains((string)$raw,'source')&&str_contains((string)$raw,'inbound'),'meta stores structured rating only');

echo "BCC satisfaction: OK\n";
