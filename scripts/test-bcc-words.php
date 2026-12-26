<?php
declare(strict_types=1);
// Words as people write them in a chat, and products found by them.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Catalogue,Words};
function at(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC words: $l\n");exit(1);}}

at(Words::read('Devolusion con garantya, x favor')==='devolucion con garantia por favor'&&Words::read('la correa RETRÁCTIL')==='la correa retractil','a word that matters is read right, the rest stays');
foreach(['toallas','toalla','tazas','calor','comparar','perdido'] as $word)at(Words::read('tienen '.$word)==='tienen '.$word,'a word of its own is not a mistake: '.$word);
at(Words::read('embio en trajeta, desponible con descunto')==='envio en tarjeta disponible con descuento','a mistake in a word that matters is');
foreach(['precip'=>'precio','cuesya'=>'cuesta','tallaz'=>'tallas','pediso'=>'pedido'] as $typo=>$word)at(Words::read($typo)===$word,"also in a short one: $typo");
at(Words::likeness('relok','reloj')===.6&&Words::likeness('cocin','cojin')===.6&&Words::likeness('lampr','lampar')===.75,'another letter in a word of five may be another word; one that is missing is not');
at(Words::likeness('regadera','rejadera')>.7&&Words::likeness('fuente','fuetne')>.7&&Words::likeness('puente','fuente')<.7&&Words::likeness('gato','pato')<.7,'one wrong letter, never the first');
at(Words::colours('rosada y negritas')===['rosado','negro']&&Words::content('hola tienen la camita para el perrito')===['cam','perr'],'plurals, gender and diminutives');
at(Words::plain('X fa, q precio tiene el de 8,40 m2?')==='por fa que precio tiene el de 8.40 m2'&&Words::plain('el color D de papel')==='el color d de papel','short forms, decimals and options of one letter');
at(Words::content('una negrita grande, por favor')===[]&&Words::root('luces')==='luz','colours, sizes and courtesy name nothing');

// ---------------------------------------------------------------- Products by their words
$row=static fn(int $id,string $name,string $text=''):array=>['id'=>$id,'name'=>$name,'group'=>'Hogar','text'=>$text,'min'=>1000,'sale'=>false,'in_stock'=>true];
$few=new Catalogue([$row(7,'Mini lavadora plegable'),$row(8,'Cámara wifi','Se maneja desde el celular.'),$row(9,'Cama para perro')]);
at($few->headOf(7)==='lavador'&&$few->headOf(99)==='','a mini lavadora is a lavadora');
at($few->hits('labador',false)===[0=>.95]&&$few->hits('celular',false)===[]&&round($few->hits('celular',true)[1],2)===.33,'a name counts more than a page, and a page only when it is asked for');
$strange=new Catalogue([$row(1,'Embases de vidrio')]);at($strange->names('embases')&&!$strange->names('vidrios de')&&Words::read('tienen embases?',$strange)==='tienen embases'&&Words::read('hacen embios?',$strange)==='hacen envios','what the shop sells is never corrected');
$both=new Catalogue([$row(1,'Cama labrador'),$row(2,'Mini lavadora')]);$hits=$both->hits('labrador',false);at($hits[0]===.95&&$hits[1]>0&&$hits[1]<.35,'what only looks like it counts much less than what it is');
$towels=new Catalogue([$row(1,'Toallas de baño'),$row(2,'Tolla de manos')]);foreach(['tienen toallas?','una toalla'] as $q)at(array_keys($towels->hits(Words::content(Words::read($q))[0]??'',false))===[0],'a towel is found as it is written, not what looks like it: '.$q);
at(array_keys($few->called(['cam'],.95))===[2]&&array_keys($few->called(['labrador'],.95))===[]&&array_keys($few->called(['labrador'],.7))===[0],'called by its first word, and how much alike it has to be');
// A big shop and a message written to block it: every customer waits for the same worker.
$many=[];for($i=1;$i<=400;$i++)$many[]=['id'=>$i,'name'=>'Producto '.substr(md5((string)$i),0,9),'group'=>'Hogar','text'=>implode(' ',str_split(md5('t'.$i).md5('u'.$i),8)),'min'=>1000,'sale'=>false,'in_stock'=>true];
$started=microtime(true);$index=new Catalogue($many);$long='';for($i=0;$i<600;$i++)$long.='pa'.substr(strtr(md5('w'.$i),'0123456789','ghijklmnop'),0,8).' ';foreach(array_slice(Words::content(Words::read($long)),0,40) as $word)$index->hits($word,true);
at(strlen(Words::read(str_repeat('palabra ',2000)))<=1000,'the first thousand letters of a message say enough');
at(microtime(true)-$started<3,'a message of 600 words does not stop the shop: '.round(microtime(true)-$started,2).' s');
if(Words::plain('el color  D')!==Words::plain('el color D')||Words::plain('el color D')!=='el color d')fwrite(STDERR,"BCC words: an option letter is the same with two spaces\n")&&exit(1);
echo "BCC words: OK\n";
