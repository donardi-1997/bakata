<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
use Bakata\Core\WhatsApp\Tags;

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC tags: '.$label);}

$tags=Tags::normalize(' VIP, vip , Cliente-Frecuente, con espacios, 123, a_b, ñandú ');
co($tags===['vip','cliente-frecuente','con-espacios','123','a_b','nandu'],'normalization: '.implode(',',$tags));
co(Tags::normalize('Garantía  extendida')===['garantia-extendida'],'Spanish letters and spaces keep their meaning');
foreach(['vip','cliente-nuevo','a_b','2026','x--y'] as $stored)co(Tags::normalize($stored)===[$stored],'an already stored tag never changes');
co(Tags::normalize('')===[],'empty input');
co(Tags::normalize(str_repeat('x',50))===[str_repeat('x',40)],'length is bounded');
$many=array_map(static fn(int $i):string=>'t'.$i,range(1,15));
co(count(Tags::normalize(implode(',',$many)))===Tags::MAX,'entry count is bounded');
co(Tags::normalize('%$#@!')===[],'invalid characters are removed');

co(Tags::add(['vip'],'vip')===['vip'],'add is idempotent');
co(Tags::add(['vip'],'mayorista')===['vip','mayorista'],'add appends');
co(Tags::remove(['vip','mayorista'],'vip')===['mayorista'],'remove');
co(Tags::remove(['vip'],'missing')===['vip'],'remove unknown is a no-op');

co(Tags::matches('vip,mayorista','mayorista'),'match exact tag');
co(!Tags::matches('vip,mayorista','may'),'no substring match');
co(!Tags::matches('',''),'empty tag never matches');
co(Tags::matches('vip','VIP'),'match is case-insensitive');

echo "BCC tags: OK\n";
