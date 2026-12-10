<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Catalog.php';
use Bakata\Core\WhatsApp\{CatalogGateway,CatalogResponder,CheckoutLinks,CommerceAgent,Config,FaqResponder,GroundedRecommender,IntentEngine,RuleBasedAgent,WooCatalogGateway};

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

echo "BCC catalog: OK\n";
