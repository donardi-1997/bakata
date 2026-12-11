<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Catalog.php';
use Bakata\Core\WhatsApp\{CatalogGateway,CatalogResponder,CheckoutLinks,CommerceAgent,CompositeCatalogGateway,Config,FaqResponder,FixedClock,GroundedRecommender,IntelligenceCatalogSource,IntentEngine,RuleBasedAgent,SalesContext,WooCatalogGateway};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC catalog: '.$label);}

final class FakeCatalog implements CatalogGateway
{
    public function __construct(public array $products=[]) {}
    public function product(int $productId): ?array
    {
        foreach($this->products as $product)if((int)$product['id']===$productId)return $product;
        return null;
    }
    public function search(string $query,int $limit=5): array
    {
        return $query===''?[]:array_slice($this->products,0,$limit);
    }
}

$config=new Config(['catalog_base_url'=>'https://shop.example.co','checkout_base_url'=>'https://shop.example.co/checkout']);
$responder=new CatalogResponder(new FakeCatalog(),new GroundedRecommender($config));

// Nothing published: an explicit unknown, never an invented product.
$empty=$responder->search('camisa');
co($empty['ok']===false&&$empty['products']===[]&&str_contains($empty['text'],'asesor'),'empty catalog is explicit');

// Published but unverifiable facts are not recommended.
$unverified=new CatalogResponder(new FakeCatalog([
    ['id'=>1,'sku'=>'U-1','name'=>'Sin stock','price_minor'=>1000,'in_stock'=>false,'url'=>''],
    ['id'=>2,'sku'=>'U-2','name'=>'Sin precio','price_minor'=>0,'in_stock'=>true,'url'=>''],
]),new GroundedRecommender($config));
$result=$unverified->search('producto');
co($result['ok']===false&&$result['products']===[],'unverified products are dropped');
co(str_contains($result['text'],'precio y disponibilidad'),'reason is explicit');

// Verified facts are formatted exactly as sourced.
$verified=new CatalogResponder(new FakeCatalog([
    ['id'=>10,'sku'=>'V-1','name'=>'Camisa lino','price_minor'=>4590000,'in_stock'=>true,'url'=>'https://shop.example.co/producto/camisa-lino'],
    ['id'=>11,'sku'=>'V-2','name'=>'Agotada','price_minor'=>9900000,'in_stock'=>false,'url'=>'https://shop.example.co/producto/agotada'],
    ['id'=>12,'sku'=>'V-3','name'=>'Gorra','price_minor'=>8900000,'in_stock'=>true,'url'=>''],
]),new GroundedRecommender($config));
$result=$verified->search('ropa');
co($result['ok']===true&&count($result['products'])===2,'only in-stock verified products');
co(str_contains($result['text'],'Camisa lino')&&str_contains($result['text'],'$45.900'),'name and verified price rendered');
co(!str_contains($result['text'],'Agotada'),'out-of-stock product is not offered');
$excluded=$verified->search('ropa',['V-1']);
co(count($excluded['products'])===1&&$excluded['products'][0]['sku']==='V-3','purchased SKU excluded');
$detail=$verified->product(10);
co($detail['ok']===true&&$detail['product']['url']==='https://shop.example.co/producto/camisa-lino','product detail with approved link');
co($verified->product(999)['ok']===false&&$verified->product(999)['product']===null,'unknown product fails closed');

// Money formatting is deterministic; COP has no decimals.
co(CatalogResponder::money(4590000)==='$45.900','COP formatting');
co(CatalogResponder::money(1234,'USD')==='$12,34','USD formatting');

// Checkout links come only from configuration, never from a guessed URL.
$links=new CheckoutLinks($config);
co($links->checkout()==='https://shop.example.co/checkout','configured checkout');
co((new CheckoutLinks(new Config(['checkout_base_url'=>'http://shop.example.co/checkout'])))->checkout()===null,'http checkout rejected');
co((new CheckoutLinks(new Config(['checkout_base_url'=>'https://shop.example.co/checkout?next=evil'])))->checkout()===null,'checkout with query rejected');
co((new CheckoutLinks(new Config([])))->checkout()===null,'unset checkout is null');
co($links->product('https://shop.example.co/producto/x')==='https://shop.example.co/producto/x','approved product link');
co($links->product('https://evil.example.com/x')===null,'foreign product link rejected');
co($links->product('http://shop.example.co/x')===null,'non-https product link rejected');
co((new CheckoutLinks(new Config([])))->product('https://shop.example.co/x')===null,'no base means no product link');

// Without WooCommerce the adapter fails closed instead of assuming data.
$woo=new WooCatalogGateway($config);
co($woo->product(1)===null&&$woo->search('camisa')===[],'Woo adapter fails closed outside WooCommerce');

// A direct ID lookup and search results must never disclose unpublished products.
final class FakeWooCatalogProduct
{
    public function __construct(private string $status) {}
    public function get_status():string{return $this->status;}
    public function get_id():int{return 1;}
    public function get_name():string{return 'Producto de prueba';}
    public function get_price():string{return '10000';}
    public function get_permalink():string{return 'https://shop.example.co/producto/prueba';}
    public function get_stock_quantity():int{return 2;}
    public function get_sku():string{return 'TEST-1';}
    public function is_in_stock():bool{return true;}
    public function get_type():string{return 'simple';}
}
if(!function_exists('wc_get_product')){
    function wc_get_product($id){return new FakeWooCatalogProduct($GLOBALS['bcc_test_status']);}
    function wc_get_products($args){return [new FakeWooCatalogProduct($GLOBALS['bcc_test_status'])];}
    foreach(['draft','private','pending','trash'] as $status){
        $GLOBALS['bcc_test_status']=$status;
        co($woo->product(1)===null&&$woo->search('producto')===[],'unpublished product rejected: '.$status);
    }
    $GLOBALS['bcc_test_status']='publish';
    co($woo->product(1)!==null&&count($woo->search('producto'))===1,'published product remains accessible');
    unset($GLOBALS['bcc_test_status']);
}

// Commerce agent: FAQ first, verified catalog for product intents, rules otherwise.
$faq=new FaqResponder([['id'=>'envio','keywords'=>['envío'],'answer'=>'Llega en 3 días']]);
$agent=new CommerceAgent(new IntentEngine(),$verified,$faq,new RuleBasedAgent());
co(($agent->answer([], '¿Cuánto tarda el envío?', [])['faq_id']??'')==='envio','FAQ wins over catalog');
$answer=$agent->answer([], '¿Cuánto cuesta la camisa?', []);
co(($answer['tool']??'')==='price'&&str_contains($answer['text'],'Camisa lino'),'verified catalog answers a price intent');
co(($answer['grounded']??false)===true,'catalog answer is marked grounded');
$noCatalog=new CommerceAgent(new IntentEngine(),$responder,$faq,new RuleBasedAgent());
$answer=$noCatalog->answer([], 'precio de algo', []);
co(($answer['tool']??'')==='price'&&($answer['grounded']??true)===false&&str_contains($answer['text'],'No encontré'),'no catalog match is explicit, never invented');
$answer=$agent->answer([], 'hola', []);
co(($answer['tool']??null)===null&&!isset($answer['faq_id']),'unrelated input falls back to rules');
$answer=$agent->answer([], 'tengo un reclamo por demora', []);
co(($answer['tool']??null)===null,'a complaint is not answered from the catalog');

// Intelligence bridge: observed facts only, never implicit authorization.
$intClock=new FixedClock(1700000000);
$intRows=['rows'=>[
    ['sku'=>'I-1','title'=>'Camisa observada','display_price_minor'=>5000000,'stock_reported'=>3,'currency'=>null,'commercial_authorized'=>false],
    ['sku'=>'I-2','title'=>'Autorizada por la fuente','display_price_minor'=>5000000,'stock_reported'=>3,'commercial_authorized'=>true],
    ['sku'=>'I-3','title'=>'Sin stock','display_price_minor'=>5000000,'stock_reported'=>0],
    ['sku'=>'I-4','title'=>'Stock desconocido','display_price_minor'=>5000000,'stock_reported'=>null],
    ['sku'=>'I-5','title'=>'Sin precio','display_price_minor'=>0,'stock_reported'=>5],
]];
$intSource=new IntelligenceCatalogSource(
    static fn(string $q,int $now,int $limit):array=>$intRows,
    static fn(int $now,array $candidates,?array $policy):array=>['state'=>'awaiting-authorization-criterion','policy_ref'=>null,'reason'=>'sin criterio','commercial_authorized'=>false,'rows'=>[['product_ref'=>'I-1']]],
    $intClock
);
$observedRows=$intSource->search('camisa');
co(count($observedRows)===1&&$observedRows[0]['sku']==='I-1'&&$observedRows[0]['source']==='intelligence'&&$observedRows[0]['observed']===true,'only confirmed observed facts survive');
co($observedRows[0]['commercial_authorized']===false&&$observedRows[0]['url']==='','observed facts carry no authorization or link');
$state=$intSource->recommendationsState();
co($state['available']===true&&$state['state']==='awaiting-authorization-criterion'&&$state['authorized']===0,'unauthorized recommendations are not surfaced');
$authorizedSource=new IntelligenceCatalogSource(null,
    static fn(int $now,array $c,?array $p):array=>['state'=>'authorized-for-read','policy_ref'=>'ref-1','commercial_authorized'=>true,'rows'=>[['product_ref'=>'I-1'],['product_ref'=>'I-2']]],
    $intClock);
$state=$authorizedSource->recommendationsState();
co($state['authorized']===2&&$state['policy_ref']==='ref-1','authorized count is exposed without product data');
$brokenSource=new IntelligenceCatalogSource(static fn()=>throw new RuntimeException('x'),static fn()=>throw new RuntimeException('x'),$intClock);
co($brokenSource->search('x')===[]&&$brokenSource->recommendationsState()['available']===false,'intelligence failures fail closed');

// Composite: Woo is authoritative; observed facts only fill an empty result and are labelled.
$primary=new FakeCatalog([['id'=>7,'sku'=>'W-1','name'=>'Woo','price_minor'=>1000,'in_stock'=>true,'url'=>'']]);
$composite=new CompositeCatalogGateway($primary,$intSource);
co(count($composite->search('x'))===1&&$composite->search('x')[0]['sku']==='W-1','primary catalog wins');
$emptyPrimary=new FakeCatalog([]);
co((new CompositeCatalogGateway($emptyPrimary,$intSource))->search('x')[0]['sku']==='I-1','observed catalog is a fallback');
co((new CompositeCatalogGateway($emptyPrimary,$intSource))->product(1)===null,'product detail is never synthesized from observed facts');
$observedResponder=new CatalogResponder(new CompositeCatalogGateway($emptyPrimary,$intSource),new GroundedRecommender($config));
co(str_contains($observedResponder->search('x')['text'],'observado'),'observed source is labelled in the answer');
co(str_contains($verified->search('ropa')['text'],'verificados'),'Woo source keeps the verified wording');

// Checkout requires a verified, published catalog match, not observed supplier facts.
foreach([[$verified,true],[$responder,false],[$unverified,false],[$observedResponder,false]] as [$source,$allowed]){
    $readyAgent=new CommerceAgent(new IntentEngine(),$source,new FaqResponder([]),new RuleBasedAgent(),null,new SalesContext(),$links);
    $ready=$readyAgent->answer([],'busco una camisa, lo quiero',[]);
    co(($ready['stage']??'')==='ready','purchase stage recognized');
    co(str_contains($ready['text'],'https://shop.example.co/checkout')===$allowed,'checkout eligibility follows verified catalog evidence');
}
$budgetAgent=new CommerceAgent(new IntentEngine(),$verified,new FaqResponder([]),new RuleBasedAgent(),null,new SalesContext(),$links);
co(!str_contains($budgetAgent->answer([],'busco una camisa, lo quiero, hasta $10.000',[])['text'],'https://shop.example.co/checkout'),'no checkout on budget mismatch');

echo "BCC catalog: OK\n";
