<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Read-only source of verified product facts. Implementations never write. */
interface CatalogGateway
{
    /** @return array<string,mixed>|null */
    public function product(int $productId): ?array;
    /** @return list<array<string,mixed>> */
    public function search(string $query,int $limit=5): array;
}

/**
 * WooCommerce adapter using public CRUD getters only (HPOS-agnostic).
 * Missing price, name or stock facts cause the product to be dropped; the
 * adapter never guesses values and never writes products, stock or orders.
 */
final class WooCatalogGateway implements CatalogGateway
{
    public function __construct(private Config $config) {}

    public function product(int $productId): ?array
    {
        if($productId<=0||!function_exists('wc_get_product'))return null;
        $product=wc_get_product($productId);
        return is_object($product)?$this->facts($product):null;
    }

    public function search(string $query,int $limit=5): array
    {
        if(!function_exists('wc_get_products'))return [];
        $query=mb_substr(trim(strip_tags($query)),0,80);
        if($query==='')return [];
        $products=wc_get_products([
            'status'=>'publish',
            'limit'=>max(1,min(10,$limit)),
            's'=>$query,
            'orderby'=>'relevance',
            'order'=>'DESC',
            'return'=>'objects',
        ]);
        $out=[];
        foreach((array)$products as $product){
            if(!is_object($product))continue;
            $facts=$this->facts($product);
            if($facts!==null)$out[]=$facts;
        }
        return $out;
    }

    /** @return array<string,mixed>|null */
    private function facts(object $product): ?array
    {
        $id=(int)$product->get_id();
        $name=mb_substr(trim(strip_tags((string)$product->get_name())),0,120);
        $price=$product->get_price();
        if($id<=0||$name===''||!is_numeric($price)||(float)$price<=0)return null;
        $url=$this->approvedUrl((string)$product->get_permalink());
        $stock=$product->get_stock_quantity();
        return [
            'id'=>$id,
            'sku'=>mb_substr((string)$product->get_sku(),0,80),
            'name'=>$name,
            'price_minor'=>(int)round((float)$price*100),
            'currency'=>mb_substr(function_exists('get_woocommerce_currency')?(string)get_woocommerce_currency():'',0,8),
            'in_stock'=>(bool)$product->is_in_stock(),
            'stock_quantity'=>$stock===null?null:max(0,(int)$stock),
            'url'=>$url,
            'type'=>mb_substr((string)$product->get_type(),0,20),
        ];
    }

    /** Only https links, and only on the configured catalog host when set. */
    private function approvedUrl(string $url): string
    {
        if(preg_match('#\Ahttps://[^\s]+\z#',$url)!==1)return '';
        $base=(string)$this->config->get('catalog_base_url');
        if($base!==''&&parse_url($url,PHP_URL_HOST)!==parse_url($base,PHP_URL_HOST))return '';
        return $url;
    }
}

/** Formats verified catalog facts; it has no source of its own and cannot invent. */
final class CatalogResponder
{
    public function __construct(private CatalogGateway $catalog,private GroundedRecommender $recommender) {}

    /** @return array{ok:bool,text:string,products:list<array<string,mixed>>} */
    public function search(string $query,array $purchasedSkus=[]): array
    {
        $products=$this->catalog->search($query,5);
        if($products===[])return ['ok'=>false,'text'=>'No encontré productos publicados que coincidan. ¿Quieres que un asesor te ayude?','products'=>[]];
        $recommended=$this->recommender->recommend($products,$purchasedSkus,3);
        if($recommended===[])return ['ok'=>false,'text'=>'Encontré productos, pero no tienen precio y disponibilidad confirmados para recomendarlos.','products'=>[]];
        $lines=[];
        foreach($recommended as $product){
            $lines[]='• '.$product['name'].' · '.self::money((int)$product['price_minor'])
                .($product['url']!==null?' · '.$product['url']:'');
        }
        return ['ok'=>true,'text'=>"Estos productos están publicados y verificados:\n".implode("\n",$lines),'products'=>$recommended];
    }

    /** @return array{ok:bool,text:string,product:?array<string,mixed>} */
    public function product(int $productId): array
    {
        $product=$this->catalog->product($productId);
        if($product===null)return ['ok'=>false,'text'=>'No pude verificar ese producto. ¿Quieres que un asesor te ayude?','product'=>null];
        $recommended=$this->recommender->recommend([$product],[],1);
        if($recommended===[])return ['ok'=>false,'text'=>'El producto no tiene precio y disponibilidad confirmados.','product'=>null];
        $item=$recommended[0];
        return ['ok'=>true,'text'=>$item['name'].' · '.self::money((int)$item['price_minor'])
            .($item['url']!==null?' · '.$item['url']:''),'product'=>$item];
    }

    public static function money(int $minor,string $currency='COP'): string
    {
        $decimals=in_array(strtoupper($currency),['COP','CLP','PYG'],true)?0:2;
        return '$'.number_format($minor/100,$decimals,',','.');
    }
}

/** FAQ first, verified catalog for catalog/price/stock, deterministic rules otherwise. */
final class CommerceAgent implements AgentProvider
{
    public function __construct(private IntentEngine $intents,private CatalogResponder $catalog,
        private FaqResponder $faq,private AgentProvider $fallback) {}

    public function answer(array $context,string $input,array $facts): array
    {
        $faq=$this->faq->answer($input);
        if($faq!==null)return ['text'=>$faq['text'],'tool'=>null,'faq_id'=>$faq['id']];
        $classification=$this->intents->classify($input);
        if(in_array($classification['intent'],['catalog','price','stock'],true)){
            $result=$this->catalog->search($input);
            return ['text'=>$result['text'],'tool'=>$classification['intent'],'grounded'=>$result['ok']];
        }
        return $this->fallback->answer($context,$input,$facts);
    }
}

/** Safe links: only explicitly configured https targets, never guessed URLs. */
final class CheckoutLinks
{
    public function __construct(private Config $config) {}

    public function checkout(): ?string
    {
        $base=trim((string)$this->config->get('checkout_base_url'));
        return $base!==''&&preg_match('#\Ahttps://[^\s?]+\z#',$base)===1?$base:null;
    }

    public function product(?string $url): ?string
    {
        if($url===null||$url==='')return null;
        $base=(string)$this->config->get('catalog_base_url');
        if($base===''||parse_url($url,PHP_URL_HOST)!==parse_url($base,PHP_URL_HOST))return null;
        return preg_match('#\Ahttps://#',$url)===1?$url:null;
    }
}
