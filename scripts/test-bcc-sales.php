<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Catalog.php';
use Bakata\Core\WhatsApp\{CatalogGateway,CatalogResponder,CheckoutLinks,CommerceAgent,Config,FaqResponder,GroundedRecommender,IntentEngine,RuleBasedAgent,SalesContext};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC sales: '.$label);}

final class SalesCatalog implements CatalogGateway
{
    public function __construct(public array $products=[]) {}
    public function product(int $productId):?array{foreach($this->products as $p)if((int)$p['id']===$productId)return $p;return null;}
    public function search(string $query,int $limit=5):array{return array_slice($this->products,0,$limit);}
}

$sales=new SalesContext();
$cases=[
    ['Hola, buenas','greeting'],
    ['Busco una camisa','exploring'],
    ['¿Cuál es la diferencia entre estas dos?','evaluating'],
    ['Está muy caro','objection'],
    ['Lo quiero, ¿cómo compro?','ready'],
    ['Mi pedido llegó roto','post_sale'],
    ['xyz','unknown'],
];
foreach($cases as [$text,$stage])co($sales->analyze($text)['stage']===$stage,'stage '.$stage.' for '.$text);
co(in_array('price',$sales->analyze('Está muy caro')['objections'],true),'price objection');
co(in_array('trust',$sales->analyze('No confío en la garantía')['objections'],true),'trust objection');
co(in_array('availability',$sales->analyze('No hay stock')['objections'],true),'availability objection');
co($sales->analyze('Hola')['objections']===[],'greeting has no objection');

co(SalesContext::budget('$120.000')===12000000,'currency budget in minor units');
co(SalesContext::budget('mi presupuesto es 150.000')===15000000,'explicit budget');
co(SalesContext::budget('hasta 200 mil')===20000000,'thousands budget');
co(SalesContext::budget('pedido 123456')===null,'order number is not a budget');
co(SalesContext::budget('hola')===null,'no budget');
co(SalesContext::budget('$0')===null,'zero budget is not accepted');
co(SalesContext::budget('$99999999999')===null,'absurd budget is rejected');

$config=new Config(['catalog_base_url'=>'https://shop.example.co','checkout_base_url'=>'https://shop.example.co/checkout']);
$recommender=new GroundedRecommender($config);
$cheap=['sku'=>'C-1','name'=>'Camisa económica','price_minor'=>1500000,'in_stock'=>true,'url'=>''];
$expensive=['sku'=>'C-2','name'=>'Camisa premium','price_minor'=>9000000,'in_stock'=>true,'url'=>''];
co(count($recommender->recommend([$cheap,$expensive],[],3,2000000))===1,'budget filters recommendations');
co($recommender->recommend([$cheap,$expensive],[],3,2000000)[0]['sku']==='C-1','the affordable product is kept');
co(count($recommender->recommend([$cheap,$expensive]))===2,'no budget keeps both');

$responder=new CatalogResponder(new SalesCatalog([$cheap,$expensive]),$recommender);
co(count($responder->search('camisa',[],2000000)['products'])===1,'responder applies the budget');
co($responder->search('camisa',[],100000)['ok']===false&&str_contains($responder->search('camisa',[],100000)['text'],'presupuesto'),'empty budget result is explicit');

$links=new CheckoutLinks($config);
$agent=new CommerceAgent(new IntentEngine(),$responder,new FaqResponder([]),new RuleBasedAgent(),null,$sales,$links);
$ready=$agent->answer([],'busco una camisa, lo quiero',[]);
co(($ready['stage']??'')==='ready'&&str_contains($ready['text'],'https://shop.example.co/checkout'),'ready stage appends the configured checkout');
$noLink=new CommerceAgent(new IntentEngine(),$responder,new FaqResponder([]),new RuleBasedAgent(),null,$sales);
co(!str_contains($noLink->answer([],'busco una camisa, lo quiero',[])['text'],'checkout'),'no link without configuration');
$objection=$agent->answer([],'está muy caro',[]);
co(($objection['stage']??'')==='objection'&&str_contains($objection['text'],'no aplico descuentos'),'objection is answered without invented discounts');
co(!str_contains($objection['text'],'%')&&!str_contains($objection['text'],'gratis'),'no fabricated discount or benefit');
$budgeted=$agent->answer([],'busco camisa con presupuesto de 20.000',[]);
co(($budgeted['budget_minor']??null)===2000000,'agent forwards the parsed budget');
co(str_contains($budgeted['text'],'Camisa económica')&&!str_contains($budgeted['text'],'Camisa premium'),'agent respects the budget');

co($sales->analyze('Hola')===$sales->analyze('Hola'),'deterministic analysis');
co($sales->analyze(str_repeat('a',10000))['stage']==='unknown','input is bounded');

echo "BCC sales: OK\n";
