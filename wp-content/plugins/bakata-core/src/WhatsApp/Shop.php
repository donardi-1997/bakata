<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

use Bakata\Core\Payments\{PrepaidPrice,PrepaidPriceCart};

/** What the assistant may know about the shop: only what is published and for sale. Money in minor units. */
interface Shop
{
    /** Everything for sale, newest first, to be found by its words. Price and stock here may be some minutes old: product() has the ones to tell. @return list<array{id:int,name:string,group:string,text:string,min:int,sale:bool,in_stock:bool}> */
    public function index(): array;
    /** @return ?array{id:int,name:string,group:string,url:string,min:int,max:int,before:int,prepaid?:int,cod?:bool,in_stock:bool,stock:?int,text:string,variants:list<array{id:int,options:array<string,string>,price:int,in_stock:bool,stock:?int}>} */
    public function product(int $id): ?array;
    /** @return array{name:string,url:string,payments:list<string>,on_delivery:bool} */
    public function about(): array;
    /** A link that opens the checkout with exactly these units inside, also when it is opened twice, or ''. @param array<int,int> $units product or variation => quantity */
    public function buyLink(array $units): string;
    /** @return list<int> orders bought with this number, newest first */
    public function ordersOf(string $phone): array;
}

/** The WooCommerce shop as the assistant may tell it: only published, visible products with a price. It never writes. */
final class WooShop implements Shop
{
    private const CACHE='bakata_bcc_shop_index_2';
    private ?array $index=null;

    /** The words to find products are kept ten minutes; prices and stock are always read at the moment. */
    public static function forget(): void { delete_transient(self::CACHE); }

    public function index(): array
    {
        if($this->index!==null)return $this->index;
        $kept=get_transient(self::CACHE);if(is_array($kept))return $this->index=$kept;
        $out=[];$n=1;
        do{$list=wc_get_products(['status'=>'publish','catalog_visibility'=>'visible','limit'=>200,'page'=>$n++,'orderby'=>['date'=>'DESC','ID'=>'DESC']]);foreach($list as $p)if($this->sold($p))$out[]=['id'=>(int)$p->get_id(),'name'=>self::text($p->get_name()),'group'=>$this->group((int)$p->get_id()),'text'=>$this->page($p),'min'=>$this->offer($p)['price'],'sale'=>(bool)$p->is_on_sale(),'in_stock'=>(bool)$p->is_in_stock()];}while($list!==[]);
        // An empty shop, or half of one, is more likely a query that failed: it is not kept.
        if($out!==[]&&(string)($GLOBALS['wpdb']->last_error??'')==='')set_transient(self::CACHE,$out,600);return $this->index=$out;
    }

    public function product(int $id): ?array
    {
        $p=wc_get_product($id);if(!is_object($p)||!$this->sold($p))return null;
        $variants=[];if($p->is_type('variable'))foreach($p->get_children() as $child){$v=wc_get_product($child);if(is_object($v)&&$v->get_status()==='publish'&&(string)$v->get_price()!=='')foreach($this->choices($p,$v) as $options){$key=$options;ksort($key);$variants[serialize($key)]??=['id'=>(int)$v->get_id(),'options'=>$options]+$this->offer($v);}}
        if(count($variants)>5000)return null; // too many to tell the right one: its page does
        // When two fit the same choice, the shop takes the first one that has a price. A free one is not told: it is more likely a mistake.
        $variants=array_values(array_filter($variants,static fn(array $v):bool=>$v['price']>0));
        $own=$this->offer($p);$prices=$variants===[]?[$own['price']]:array_column($variants,'price');$cheapest=$variants===[]?$own:$variants[array_search(min($prices),$prices,true)];$url=(string)$p->get_permalink();
        return ['id'=>$id,'name'=>self::text($p->get_name()),'group'=>$this->group($id),'url'=>str_starts_with($url,'https://')?$url:'','min'=>min($prices),'max'=>max($prices),
            'before'=>$cheapest['before'],...$this->prepaid($p),
            'in_stock'=>$variants===[]?$own['in_stock']:in_array(true,array_column($variants,'in_stock'),true),'stock'=>$variants===[]?$own['stock']:null,'text'=>$this->page($p,4000),'variants'=>$variants];
    }

    /** The price for who pays in advance, by the rule the cart applies and only while that way to pay is on; cod says whether the other one is. @return array{prepaid?:int,cod?:bool} */
    private function prepaid(object $p): array
    {
        if(!class_exists(PrepaidPrice::class)||!$p->is_type('simple'))return [];
        $offer=PrepaidPrice::offer(PrepaidPrice::pesos($p->get_price()),PrepaidPrice::stored($p->get_meta(PrepaidPrice::META,true)));
        if($offer===null||PrepaidPriceCart::gatewayForKind('prepaid')===null)return [];
        return ['prepaid'=>(int)round((float)wc_get_price_to_display($p,['price'=>(float)$offer['prepaid']])*100),'cod'=>PrepaidPriceCart::gatewayForKind('cod')!==null];
    }

    /** The price of its page, and the previous one while it is on sale. A sale on backorder has no number to tell. @return array{price:int,before:int,in_stock:bool,stock:?int} */
    private function offer(object $p): array
    { $n=$p->managing_stock()?$p->get_stock_quantity():null;$minor=static fn(mixed $x):int=>(int)round((float)wc_get_price_to_display($p,['price'=>(float)$x])*100);return ['price'=>$minor($p->get_price()),'before'=>$p->is_on_sale()?$minor($p->get_regular_price()):0,'in_stock'=>(bool)$p->is_in_stock(),'stock'=>$n===null||($n<=0&&$p->is_in_stock())?null:max(0,(int)$n)]; }

    /** Options of a variation by their public names; "any" means every value of the product. @return list<array<string,string>> */
    private function choices(object $p,object $v): array
    {
        $out=[[]];
        foreach($v->get_attributes() as $key=>$value){
            $name=wc_attribute_label($key,$p);$label=static fn(string $x):string=>taxonomy_exists($key)&&($t=get_term_by('slug',$x,$key))?$t->name:$x;
            $values=(string)$value!==''?[$label((string)$value)]:array_map(static fn(mixed $x):string=>is_numeric($x)&&taxonomy_exists($key)?(string)(get_term((int)$x,$key)->name??''):(string)$x,isset($p->get_attributes()[$key])?$p->get_attributes()[$key]->get_options():[]);
            $next=[];foreach($out as $row)foreach(array_filter($values,static fn(string $x):bool=>$x!=='') as $x){$next[]=$row+[self::text($name)=>self::text($x)];if(count($next)>5000)break 2;} // never builds more than the limit
            $out=$next;
        }
        return array_filter($out);
    }

    public function about(): array
    {
        $on=array_filter(WC()->payment_gateways()->payment_gateways(),static fn(object $g):bool=>$g->enabled==='yes');
        return ['name'=>self::text(get_bloginfo('name')),'url'=>(string)wc_get_page_permalink('shop'),'payments'=>array_values(array_unique(array_filter(array_map(static fn(object $g):string=>self::text($g->get_title()),$on)))),'on_delivery'=>isset($on['cod'])];
    }

    /** The checkout link of WooCommerce leaves exactly these units in the cart; "?add-to-cart=" adds more every time it is opened. */
    public function buyLink(array $units): string
    {
        $home=(string)home_url('/checkout-link/');if($units===[]||!str_starts_with($home,'https://')||!class_exists('Automattic\\WooCommerce\\Blocks\\Domain\\Services\\CheckoutLink'))return '';$out=$taken=[];
        foreach($units as $id=>$n){
            // Without a choice, or with a variation that accepts any colour, nothing enters the cart: the customer chooses it in the page.
            $p=wc_get_product((int)$id);$of=is_object($p)&&$p->is_type('variation')?wc_get_product($p->get_parent_id()):$p;
            if(!is_object($of)||!$this->sold($of)||$p->is_type('variable')||!$p->is_purchasable()||!$p->is_in_stock()||!$p->has_enough_stock($taken[$p->get_stock_managed_by_id()]=($taken[$p->get_stock_managed_by_id()]??0)+max(1,(int)$n))||((int)$n>1&&$p->is_sold_individually())||($p!==$of&&in_array('',$p->get_variation_attributes(),true)))return '';
            $out[]=(int)$id.':'.max(1,(int)$n);
        }
        return $home.'?products='.implode(',',$out);
    }

    /** People type their number in many ways. */
    public function ordersOf(string $phone): array
    {
        $n=str_starts_with($phone,'57')?substr($phone,2):$phone;$ids=[];$states=array_values(array_diff(array_keys(wc_get_order_statuses()),['wc-checkout-draft']));
        $forms=[$n,$phone,'+'.$phone,'+57 '.$n,substr($n,0,3).' '.substr($n,3),substr($n,0,3).' '.substr($n,3,3).' '.substr($n,6),'+57 '.substr($n,0,3).' '.substr($n,3,3).' '.substr($n,6)];
        foreach(array_unique($forms) as $form)foreach(wc_get_orders(['billing_phone'=>$form,'type'=>'shop_order','status'=>$states,'limit'=>5,'orderby'=>'date','order'=>'DESC']) as $o)$ids[(int)$o->get_id()]=(int)$o->get_date_created()?->getTimestamp();
        uksort($ids,static fn(int $a,int $b):int=>[$ids[$b],$b]<=>[$ids[$a],$a]);return array_keys($ids);
    }

    private function sold(object $p): bool
    { return $p->get_status()==='publish'&&(string)$p->get_post_password()===''&&in_array($p->get_catalog_visibility(),['visible','catalog','search'],true)&&in_array($p->get_type(),['simple','variable'],true)&&(float)$p->get_price()>0; }
    private function group(int $id): string
    { $names=wp_get_post_terms($id,'product_cat',['fields'=>'names']);$skip=(string)(get_term((int)get_option('default_product_cat'),'product_cat')->name??'');foreach(is_array($names)?$names:[] as $name)if($name!==$skip)return self::text($name);return ''; }
    /** What the page of a product says, one sentence after another: descriptions, weight, size and the attributes shown there. */
    private function page(object $p,int $letters=900): string
    {
        // A list or a new line ends a sentence, also without a full stop: "Peso: 2 kg", "Medidas: 20 x 30 cm".
        // A heading, or a line that is all bold and has no end mark, is marked: it answers nothing.
        $html=(string)preg_replace(['#<h[1-6]\b[^>]*>#i','#<p\b[^>]*>\s*<(strong|b)\b[^>]*>(?=[^<]*[^<.!?:;,…\s]\s*</\1>\s*</p>)#iu'],["\n\x01","\n\x02"],$p->get_short_description()."\n".$p->get_description());
        $lines=preg_split('/\R+/u',self::text((string)preg_replace('#<(?:br|/p|/li|/h[1-6]|/div|/tr|/td|/ul|/ol)\b[^>]*>#i',"\n",$html),true))?:[];
        if($p->has_weight())$lines[]='Peso: '.self::text(wc_format_weight($p->get_weight()));
        if($p->has_dimensions())$lines[]='Dimensiones: '.self::text(wc_format_dimensions($p->get_dimensions(false)));
        foreach($p->get_attributes() as $a)if($a instanceof \WC_Product_Attribute&&$a->get_visible()&&!$a->get_variation())$lines[]=self::text(wc_attribute_label($a->get_name(),$p)).': '.self::text($p->get_attribute($a->get_name()));
        // A new line stays only where the answer to a question of the page ends: "¿Hace ruido?" and what follows it, or a heading.
        // Under a question about the warranty a bold line is its answer, not a heading.
        $out='';$gap='';$heading=false;
        $before='';
        foreach(array_unique(array_filter(array_map('trim',$lines))) as $line){
            $title=$line[0]==="\x01"||($line[0]==="\x02"&&stripos($before,'garant')===false);$line=trim($line,"\x01\x02 ");if($line==='')continue;$before=$line;
            if($title&&$out!=='')$gap="\n";
            $out.=($out===''?'':$gap).$line.(preg_match('/[.!?:;,…]$/u',$line)===1?'':'.');
            $asks=str_ends_with($line,'?');$gap=!$asks&&($heading||str_contains($line,'?'))?"\n":' ';$heading=$asks;
        }
        return trim(mb_substr($out,0,$letters));
    }
    private static function text(mixed $html,bool $lines=false): string { return trim((string)preg_replace($lines?'/[^\S\n]+/u':'/\s+/u',' ',html_entity_decode(wp_strip_all_tags((string)$html,!$lines),ENT_QUOTES,'UTF-8'))); }
}
