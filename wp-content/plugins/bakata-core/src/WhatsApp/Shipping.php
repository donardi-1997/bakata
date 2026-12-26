<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Shipping of an order: its guide, carrier and stage, kept in the order itself.
 *
 * Dropify (4.7.3 and 5.54 were read) creates the order in Dropi and never brings its guide or state back. So they are
 * written in the box "Envío" of the order, or by any tool through the WooCommerce API. Each change starts the
 * automations "El envío avanza" and is what the assistant tells the customer.
 */
final class Shipping
{
    /** The field that Dropify shows in the list of orders. */
    public const GUIDE='shipping_guide';
    public const CARRIER='_bakata_carrier';
    public const STAGE='_bakata_shipping_stage';
    /** Where other tools write the number. */
    private const OTHER='_tracking_number';
    /** The team says that it has not left, whatever else is written. */
    private const NONE='none';
    /** The last change that customers were told, and how many there have been: "3|problem". */
    private const TOLD='_bakata_shipping_told';
    public const STAGES=['guide'=>'Tiene guía','transit'=>'Va en camino','office'=>'Está en una oficina para recogerlo','problem'=>'Tiene una novedad','delivered'=>'Fue entregado','returned'=>'Se devolvió'];
    private const CARRIERS=['Interrapidísimo','Servientrega','Coordinadora','Envía','TCC','Domina','Veloces','99 Minutos'];
    private const FINISHED=['completed','cancelled','refunded','failed'];

    public static function register(): void
    {
        add_action('add_meta_boxes',[self::class,'box']);
        add_action('woocommerce_process_shop_order_meta',[self::class,'save'],45);
    }

    /** "dispatched" is true with any guide, also a link to a document; "guide" is only a number that can be told. @return array{guide:string,carrier:string,stage:string,dispatched:bool} */
    public static function of(object $order): array
    {
        $read=static function(string $key) use($order):string{$value=$order->get_meta($key,true);return is_scalar($value)?trim(strip_tags((string)$value)):'';};
        $written=array_filter([$read(self::GUIDE),$read(self::OTHER)],static fn(string $x):bool=>$x!=='');$guide=(string)(array_values(preg_grep('/\A[A-Za-z0-9][A-Za-z0-9 ._-]{3,59}\z/',$written))[0]??'');$stage=$read(self::STAGE);
        return ['guide'=>$guide,'carrier'=>mb_substr($read(self::CARRIER),0,60),'stage'=>isset(self::STAGES[$stage])?$stage:($stage===self::NONE||$guide===''?'':'guide'),'dispatched'=>$stage!==self::NONE&&$written!==[]];
    }

    /**
     * What changed since customers were told the last time, or null. Another number is news too: the first one may have
     * been wrong. "tell" is false when there is nothing to say about the change, but it has to be remembered.
     * @return ?array{guide:string,carrier:string,stage:string,turn:int,tell:bool}
     */
    public static function news(object $order): ?array
    {
        $ship=self::of($order);[$turn,$last]=explode('|',(string)$order->get_meta(self::TOLD,true).'|',3);if(self::mark($ship)===$last)return null;
        $late=in_array($ship['stage'],['guide','transit','office'],true)&&in_array($order->get_status(),self::FINISHED,true);
        return ['guide'=>$ship['guide'],'carrier'=>$ship['carrier'],'stage'=>$ship['stage'],'turn'=>(int)$turn+1,'tell'=>$ship['stage']!==''&&!$late&&!($ship['stage']==='guide'&&$ship['guide']==='')];
    }

    /** Written only after telling it: if that fails, the next time that the order is saved it is still news. */
    public static function told(object $order,array $news): void
    { $order->update_meta_data(self::TOLD,$news['turn'].'|'.self::mark($news));$order->save_meta_data(); }

    private static function mark(array $ship): string { return $ship['stage'].($ship['stage']==='guide'?' '.$ship['guide']:''); }

    // ---------------------------------------------------------------- The box of the order

    public static function box(): void
    {
        foreach(array_unique(array_filter(['shop_order',function_exists('wc_get_page_screen_id')?(string)wc_get_page_screen_id('shop-order'):''])) as $screen)add_meta_box('bakata-shipping','Envío',[self::class,'fields'],$screen,'side','high');
    }

    public static function fields(mixed $post): void
    {
        $order=$post instanceof \WC_Order?$post:wc_get_order(is_object($post)?(int)$post->ID:0);if(!is_object($order))return;$ship=self::of($order);
        $options='<option value="">Sin enviar</option>';foreach(self::STAGES as $key=>$label)$options.='<option value="'.esc_attr($key).'"'.selected($ship['stage'],$key,false).'>'.esc_html($label).'</option>';
        $carriers='';foreach(self::CARRIERS as $name)$carriers.='<option value="'.esc_attr($name).'"></option>';
        echo wp_nonce_field('bakata_shipping','bakata_shipping_nonce',false,false)
            .'<input type="hidden" name="bakata_shipping_shown_guide" value="'.esc_attr($ship['guide']).'"/><input type="hidden" name="bakata_shipping_shown_carrier" value="'.esc_attr($ship['carrier']).'"/><input type="hidden" name="bakata_shipping_shown_stage" value="'.esc_attr($ship['stage']).'"/>'
            .'<p><label for="bakata-shipping-guide"><strong>Número de guía</strong></label><input type="text" class="widefat" id="bakata-shipping-guide" name="bakata_shipping_guide" maxlength="60" autocomplete="off" value="'.esc_attr($ship['guide']).'"/></p>'
            .'<p><label for="bakata-shipping-carrier"><strong>Transportadora</strong></label><input type="text" class="widefat" id="bakata-shipping-carrier" name="bakata_shipping_carrier" maxlength="60" list="bakata-shipping-carriers" value="'.esc_attr($ship['carrier']).'"/><datalist id="bakata-shipping-carriers">'.$carriers.'</datalist></p>'
            .'<p><label for="bakata-shipping-stage"><strong>Cómo va</strong></label><select class="widefat" id="bakata-shipping-stage" name="bakata_shipping_stage">'.$options.'</select></p>'
            .'<p class="description">Dropi no envía estos datos a la tienda: cópialos de tu cuenta y guarda el pedido. Con ellos, el asistente de WhatsApp responde cómo va el envío y salen los avisos de Automatizaciones.</p>';
    }

    public static function save(mixed $orderId): void
    {
        $post=static fn(string $key):string=>isset($_POST[$key])&&is_string($_POST[$key])?sanitize_text_field(wp_unslash($_POST[$key])):'';
        if(!wp_verify_nonce($post('bakata_shipping_nonce'),'bakata_shipping')||!current_user_can('manage_woocommerce'))return;
        $order=wc_get_order((int)$orderId);if(!is_object($order))return;$was=self::of($order);$set=[];
        $guide=mb_substr($post('bakata_shipping_guide'),0,60);$carrier=mb_substr($post('bakata_shipping_carrier'),0,60);$stage=$post('bakata_shipping_stage');$stage=isset(self::STAGES[$stage])?$stage:'';
        // Only what was changed here is written, and only where it was read from: what the box does not show stays as it was.
        // Changed means different from what this form showed, not from what is stored now: another tool may have written meanwhile.
        $shown=static fn(string $key,string $now):string=>isset($_POST['bakata_shipping_shown_'.$key])&&is_string($_POST['bakata_shipping_shown_'.$key])?mb_substr(sanitize_text_field(wp_unslash($_POST['bakata_shipping_shown_'.$key])),0,60):$now;
        if($guide!==$shown('guide',$was['guide'])){$from=array_filter([self::GUIDE,self::OTHER],static fn(string $key):bool=>$was['guide']!==''&&trim((string)$order->get_meta($key,true))===$was['guide']);foreach($from?:[self::GUIDE] as $key)$set[$key]=$guide;}
        if($carrier!==$shown('carrier',$was['carrier']))$set[self::CARRIER]=$carrier;
        if($stage!==$shown('stage',$was['stage']))$set[self::STAGE]=$stage===''?self::NONE:$stage;
        foreach($set as $key=>$value)$order->update_meta_data($key,$value);
        if($set!==[])$order->save();
    }
}
