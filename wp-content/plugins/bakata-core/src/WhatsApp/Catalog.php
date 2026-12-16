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
        // The direct ID lookup must enforce the same publication boundary as search.
        if($product->get_status()!=='publish')return null;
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
    public function search(string $query,array $purchasedSkus=[],?int $maxPriceMinor=null): array
    {
        $products=$this->catalog->search($query,5);
        if($products===[])return ['ok'=>false,'text'=>'No encontré productos publicados que coincidan. ¿Quieres que un asesor te ayude?','products'=>[]];
        $recommended=$this->recommender->recommend($products,$purchasedSkus,3,$maxPriceMinor);
        if($recommended===[]&&$maxPriceMinor!==null)return ['ok'=>false,'text'=>'No encontré productos publicados dentro de ese presupuesto. ¿Quieres que un asesor te ayude?','products'=>[]];
        if($recommended===[])return ['ok'=>false,'text'=>'Encontré productos, pero no tienen precio y disponibilidad confirmados para recomendarlos.','products'=>[]];
        $lines=[];$observed=false;
        foreach($recommended as $product){
            $isObserved=($product['source']??'')==='intelligence';
            $observed=$observed||$isObserved;
            $lines[]='• '.$product['name'].' · '.self::money((int)$product['price_minor'])
                .($isObserved?' (dato observado)':'')
                .($product['url']!==null?' · '.$product['url']:'');
        }
        $intro=$observed
            ?"Estos productos provienen del catálogo observado; confirma precio y disponibilidad antes de comprar:"
            :"Estos productos están publicados y verificados:";
        return ['ok'=>true,'text'=>$intro."\n".implode("\n",$lines),'products'=>$recommended];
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

/**
 * Order-status lookup that verifies identity first. Denials are deliberately
 * indistinguishable whether or not the order exists, and no order field is
 * returned before `OrderActions::summaryAuthorized` succeeds.
 */
final class SecureOrderLookup
{
    public function __construct(private OrderActions $orders) {}

    /** Extract only claims the customer wrote explicitly; never guess. */
    public static function claims(string $text): array
    {
        $claims=[];
        if(preg_match('/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/u',$text,$m)===1)$claims['email']=mb_strtolower($m[0]);
        if(preg_match('/apellido\s*:?\s*([\p{L}\' -]{2,60})/iu',$text,$m)===1){
            // Stop at the next explicit claim keyword instead of swallowing the rest.
            $value=preg_replace('/\s+(?:c[oó]digo|zip|correo|email)\b.*$/iu','',$m[1])??$m[1];
            $value=trim(strip_tags($value)," \t\n\r\0\x0B.,;");
            if($value!=='')$claims['last_name']=$value;
        }
        if(preg_match('/(?:c[oó]digo postal|zip)\s*:?\s*(\d{4,12})/iu',$text,$m)===1)$claims['postcode']=$m[1];
        return $claims;
    }

    /** @return array{text:string,verified:bool,reason:string} */
    public function answer(int $orderId,array $contact,string $text): array
    {
        $claims=self::claims($text);
        $result=$this->orders->summaryAuthorized($orderId,$contact,$claims);
        if(!$result['ok']){
            $reason=(string)($result['reason']??'denied');
            if($reason==='too_many_attempts'){
                return ['text'=>'Demasiados intentos fallidos. Espera 15 minutos antes de volver a intentarlo o pide hablar con un asesor.','verified'=>false,'reason'=>$reason];
            }
            $request=[];
            if(!isset($claims['email']))$request[]='el correo usado en la compra';
            if(!isset($claims['last_name'])&&!isset($claims['postcode']))$request[]='el apellido del envío o el código postal';
            $text=$request===[]
                ? 'No pude verificar tu identidad con esos datos. Revisa el número de pedido y los datos de la compra, o pide hablar con un asesor.'
                : 'Para proteger tus datos necesito verificar tu identidad. Envía el número de pedido junto con '.implode(' y ',$request).'.';
            return ['text'=>$text,'verified'=>false,'reason'=>$reason];
        }
        $order=$result['order'];
        $lines=['Pedido #'.(int)$order['id'].' · estado del pedido: '.PostSaleStatus::orderLabel($order['status'])];
        if($order['tracking']!==null)$lines[]='Guía registrada: '.$order['tracking'].' (no confirma despacho ni entrega).';
        $lines[]='Total del pedido: '.self::money((int)$order['total_minor'],(string)$order['currency']);
        $lines[]=PostSaleStatus::paymentNotice($order['payment_method']);
        return ['text'=>implode("\n",$lines),'verified'=>true,'reason'=>'verified'];
    }

    private static function money(int $minor,string $currency): string
    {
        $decimals=in_array(strtoupper($currency),['COP','CLP','PYG'],true)?0:2;
        return '$'.number_format($minor/100,$decimals,',','.');
    }
}

/** FAQ first, verified catalog for catalog/price/stock, secure orders, deterministic rules otherwise. */
final class CommerceAgent implements AgentProvider
{
    public function __construct(private IntentEngine $intents,private CatalogResponder $catalog,
        private FaqResponder $faq,private AgentProvider $fallback,private ?SecureOrderLookup $orders=null,
        private ?SalesContext $sales=null,private ?CheckoutLinks $links=null) {}

    private function withCheckout(array $result,array $sales): string
    {
        $text=$result['text'];
        if($sales['stage']!=='ready'||!$result['ok']||$result['products']===[])return $text;
        foreach($result['products'] as $product){
            if(($product['source']??'')!=='catalog'||($product['observed']??false)===true)return $text;
        }
        $link=$this->links?->checkout();
        return $link!==null?$text."\nPuedes finalizar tu compra aquí: ".$link:$text;
    }

    public function answer(array $context,string $input,array $facts): array
    {
        $faq=$this->faq->answer($input);
        if($faq!==null)return ['text'=>$faq['text'],'tool'=>null,'faq_id'=>$faq['id']];
        $classification=$this->intents->classify($input);
        $sales=$this->sales?->analyze($input)??['stage'=>'unknown','budget_minor'=>null,'objections'=>[]];
        if(in_array($classification['intent'],['catalog','price','stock'],true)){
            $result=$this->catalog->search($input,[],$sales['budget_minor']);
            return ['text'=>$this->withCheckout($result,$sales),'tool'=>$classification['intent'],
                'grounded'=>$result['ok'],'stage'=>$sales['stage'],'budget_minor'=>$sales['budget_minor']];
        }
        if($classification['intent']==='order_status'&&$this->orders!==null){
            $orderRef=$classification['order_ref'];
            if($orderRef===null)return ['text'=>'Comparte tu número de pedido con el correo de la compra o el apellido del envío para verificar tu identidad.','tool'=>'order','verified'=>false];
            $contact=$context['contact']??null;
            if(!is_array($contact))return ['text'=>'No puedo verificar tu identidad en este canal. Un asesor puede ayudarte.','tool'=>'order','verified'=>false];
            $result=$this->orders->answer((int)$orderRef,$contact,$input);
            return ['text'=>$result['text'],'tool'=>'order','verified'=>$result['verified']];
        }
        if($sales['stage']==='objection'){
            $result=$this->catalog->search($input);
            return ['text'=>$result['text']."\nSolo puedo darte precios y disponibilidad publicados; no aplico descuentos ni beneficios que no estén publicados. Para condiciones especiales, un asesor puede revisar tu caso.",
                'tool'=>'catalog','grounded'=>$result['ok'],'stage'=>'objection','objections'=>$sales['objections']];
        }
        return $this->fallback->answer($context,$input,$facts);
    }
}

/**
 * Bridge to Agent 2's published Customer Service catalog contract. Facts are
 * observed data, never a commercial authorization; customer-facing
 * recommendations stay unavailable until an operator-approved policy exists.
 */
final class IntelligenceCatalogSource
{
    /** @var callable(string,int,int):array */
    private $lookup;
    /** @var callable(int,array,?array):array */
    private $recommendations;

    public function __construct(?callable $lookup=null,?callable $recommendations=null,private ?Clock $clock=null)
    {
        $this->lookup=$lookup??static function(string $query,int $now,int $limit):array{
            $class='\\Bakata\\Core\\Intelligence\\CustomerServiceCatalogReader';
            return class_exists($class)?$class::lookup($query,$now,$limit):[];
        };
        $this->recommendations=$recommendations??static function(int $now,array $rows,?array $policy):array{
            $class='\\Bakata\\Core\\Intelligence\\CustomerServiceCatalogReader';
            return class_exists($class)?$class::recommendations($now,$rows,$policy):[];
        };
    }

    private function now(): int { return $this->clock?->now()??time(); }

    /** @return list<array<string,mixed>> */
    public function search(string $query,int $limit=5): array
    {
        if(trim($query)==='')return [];
        try{$lookup=($this->lookup)($query,$this->now(),max(1,min(10,$limit)));}
        catch(\Throwable){return [];}
        $out=[];
        foreach((array)($lookup['rows']??[]) as $row){
            $fact=is_array($row)?self::facts($row):null;
            if($fact!==null)$out[]=$fact;
        }
        return $out;
    }

    /**
     * Authorization state only; it never returns unauthorized product rows.
     * The caller joins authorized product references with factual catalog data.
     * @return array{available:bool,state:string,policy_ref:?string,reason:?string,authorized:int}
     */
    public function recommendationsState(array $candidates=[],?array $policy=null): array
    {
        try{$result=($this->recommendations)($this->now(),$candidates,$policy);}
        catch(\Throwable){return ['available'=>false,'state'=>'unavailable','policy_ref'=>null,'reason'=>'intelligence_error','authorized'=>0];}
        if(!is_array($result)||$result===[])return ['available'=>false,'state'=>'unavailable','policy_ref'=>null,'reason'=>'intelligence_unavailable','authorized'=>0];
        $authorized=($result['commercial_authorized']??false)===true;
        return ['available'=>true,'state'=>(string)($result['state']??'unknown'),
            'policy_ref'=>$result['policy_ref']??null,'reason'=>$result['reason']??null,
            'authorized'=>$authorized?count((array)($result['rows']??[])):0];
    }

    /** Conservative mapping: unconfirmed price/stock or an authorization claim is dropped. */
    public static function facts(array $row): ?array
    {
        $sku=mb_substr(trim((string)($row['sku']??'')),0,80);
        $title=mb_substr(trim(strip_tags((string)($row['title']??''))),0,120);
        $price=(int)($row['display_price_minor']??0);
        $stock=$row['stock_reported']??null;
        $store=$row['supplier_store_id']??null;
        if($store!==null&&(!is_string($store)||preg_match('/\A[1-9][0-9]{0,9}\z/',$store)!==1))return null;
        if($sku===''||$title===''||$price<=0||!is_int($stock)||$stock<=0)return null;
        if(($row['commercial_authorized']??false)===true)return null;
        return ['id'=>0,'sku'=>$sku,'external_id'=>mb_substr((string)($row['external_id']??''),0,80),
            'supplier_store_id'=>$store,'name'=>$title,'price_minor'=>$price,
            'currency'=>mb_substr((string)($row['currency']??''),0,8),'in_stock'=>true,
            'stock_quantity'=>$stock,'url'=>'','type'=>'observed','source'=>'intelligence',
            'observed'=>true,'commercial_authorized'=>false];
    }
}

/**
 * Explicit join of an A2-authorized recommendation (`product_ref`) with
 * current catalog facts. It abstains on any missing, stale, expired or
 * ambiguous evidence; it never joins by title and never reuses evidence from
 * another recommendation.
 */
final class AuthorizedRecommendationJoin
{
    /** @var callable(string,array,?string):array A2's joinFact is the single identity validator */
    private $joinFact;
    /** @var callable(array,?array,int):array|null full A2 policy evaluation */
    private $evaluate;

    public function __construct(?callable $joinFact=null,?callable $evaluate=null)
    {
        $this->joinFact=$joinFact??static function(string $productRef,array $fact,?string $sku):array{
            $class='\\Bakata\\Core\\Intelligence\\CustomerServiceCatalogReader';
            return class_exists($class)?$class::joinFact($productRef,$fact,$sku)
                :['exact'=>false,'external_id_match'=>false,'store_match'=>false,'sku_match'=>false,'reason'=>'intelligence-unavailable'];
        };
        $this->evaluate=$evaluate;
    }

    /**
     * @param list<array<string,mixed>> $recommendations authorized rows only
     * @param list<array<string,mixed>> $facts observed catalog facts (external_id, sku, price, stock)
     * @param array<string,mixed>|null $policy approved policy
     * @return array{joined:list<array<string,mixed>>,abstained:list<array{product_ref:string,reason:string}>,policy_state:string}
     */
    public function join(array $recommendations,array $facts,?array $policy,int $now): array
    {
        $joined=[];$abstained=[];
        foreach($recommendations as $row){
            $ref=mb_substr(trim((string)($row['product_ref']??'')),0,160);
            $reason=$this->rejection($row,$policy,$now);
            $fact=null;$assessment=null;
            if($reason===null){
                $expected=mb_substr(trim((string)($row['sku']??'')),0,80);
                $matches=[];$firstReason=null;
                foreach($facts as $candidate){
                    if(!is_array($candidate))continue;
                    $result=($this->joinFact)($ref,$candidate,$expected!==''?$expected:null);
                    if(!is_array($result)){$firstReason??='join-unavailable';continue;}
                    if(($result['external_id_match']??false)===true)$matches[]=['fact'=>$candidate,'assessment'=>$result];
                    elseif($firstReason===null&&is_string($result['reason']??null))$firstReason=$result['reason'];
                }
                if(count($matches)===0)$reason=$firstReason??'no_catalog_match';
                elseif(count($matches)>1)$reason='ambiguous_catalog_match';
                else{$fact=$matches[0]['fact'];$assessment=$matches[0]['assessment'];}
            }
            if($reason===null){
                if(($assessment['exact']??false)!==true)$reason=(string)($assessment['reason']??'not_exact');
                elseif((int)($fact['price_minor']??0)<=0||($fact['in_stock']??false)!==true)$reason='catalog_fact_unavailable';
                else $joined[]=['product_ref'=>$ref,'sku'=>mb_substr(trim((string)($fact['sku']??'')),0,80),
                    'name'=>mb_substr((string)($fact['name']??''),0,120),
                    'price_minor'=>(int)$fact['price_minor'],'url'=>is_string($fact['url']??null)?$fact['url']:null,
                    'action'=>mb_substr((string)($row['action']??''),0,32),
                    'policy_ref'=>is_string($policy['approval_ref']??null)?$policy['approval_ref']:null,
                    'exact'=>true];
            }
            if($reason!==null)$abstained[]=['product_ref'=>$ref,'reason'=>$reason];
        }
        return ['joined'=>$joined,'abstained'=>$abstained,
            'policy_state'=>$policy===null?'policy-missing':(($policy['approved']??false)===true?'policy-approved':'policy-unapproved')];
    }

    /** @return string|null null means the row may be joined */
    private function rejection(array $row,?array $policy,int $now): ?string
    {
        if($policy===null)return 'policy-missing';
        if(($policy['approved']??false)!==true)return 'policy-unapproved';
        if((int)($policy['valid_until']??0)<=$now)return 'policy-expired';
        foreach(['published','commercially_authorized','price_verified','stock_verified','availability_verified'] as $flag){
            if(($row[$flag]??false)!==true)return 'not_authorized_'.$flag;
        }
        if($this->evaluate!==null&&(($this->evaluate)($row,$policy,$now)['authorized']??false)!==true)return 'policy_rejected';
        $evidence=(int)($row['evidence_as_of']??0);
        if($evidence<=0)return 'evidence_missing';
        if($evidence>$now+300)return 'evidence_future';
        $maxAge=(int)($policy['max_age_seconds']??0);
        if($maxAge>0&&$now-$evidence>$maxAge)return 'evidence_stale';
        return null;
    }
}

/** WooCommerce facts are preferred; observed Intelligence facts are a labelled fallback. */
final class CompositeCatalogGateway implements CatalogGateway
{
    public function __construct(private CatalogGateway $primary,private IntelligenceCatalogSource $observed) {}

    public function product(int $productId): ?array { return $this->primary->product($productId); }

    public function search(string $query,int $limit=5): array
    {
        $rows=$this->primary->search($query,$limit);
        return $rows!==[]?$rows:array_slice($this->observed->search($query,$limit),0,max(0,$limit));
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
