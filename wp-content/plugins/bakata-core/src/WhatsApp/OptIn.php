<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Permission to send offers by WhatsApp, asked at the checkout, in the registration form and in the account.
 * The box is never marked beforehand, and at the checkout an unmarked one changes nothing (Ley 1581 de 2012: previous,
 * express and informed). Nobody verifies a typed number, so it never links a contact with an account, and whoever asked
 * by WhatsApp to stop is not signed up again from here.
 */
final class OptIn
{
    public const FIELD='bakata/whatsapp-offers';
    /** Where WooCommerce keeps the answer in the order. */
    public const META='_wc_other/'.self::FIELD;
    private const BOX='bakata_whatsapp_offers';
    private const PHONE='bakata_phone';

    public static function register(): void
    {
        add_action('woocommerce_init',[self::class,'checkoutField']);
        add_action('woocommerce_store_api_checkout_order_processed',static fn($order)=>self::safely(static fn()=>self::fromOrder($order)));
        add_action('woocommerce_register_form',[self::class,'registerForm']);
        add_filter('woocommerce_process_registration_errors',[self::class,'phoneErrors']);
        add_action('woocommerce_created_customer',static fn($user)=>self::safely(static fn()=>self::fromForm((int)$user,'registration')));
        add_action('woocommerce_edit_account_form_fields',[self::class,'accountForm']);
        add_action('woocommerce_save_account_details_errors',[self::class,'phoneErrors']);
        add_action('woocommerce_save_account_details',static fn($user)=>self::safely(static fn()=>self::fromForm((int)$user,'account')));
        add_action('admin_init',static function():void{if(function_exists('wp_add_privacy_policy_content'))wp_add_privacy_policy_content('Bakatá · WhatsApp','<p>'.esc_html(self::POLICY).'</p>');});
    }

    /** Suggested paragraph for the privacy policy, shown by WordPress in its own guide. */
    private const POLICY='Si marcas la casilla de ofertas al comprar, al registrarte o en tu cuenta, guardamos tu nombre y tu número de celular para enviarte promociones por WhatsApp. Es opcional y no afecta tu compra. Puedes dejar de recibirlas cuando quieras respondiendo BAJA, y pedirnos que borremos tus datos.';

    /** A purchase or a registration never fails because of this. */
    private static function safely(callable $do): void
    { try{$do();}catch(\Throwable $e){error_log('Bakata WhatsApp opt-in: '.get_class($e));} }

    /** Why customers are not being asked, or '' when they are: turned off, no own key to seal the number (a later one would leave the numbers and the opt-outs unreadable), no published privacy policy. */
    public static function missing(): string
    {
        $config=Config::fromWordPress();
        if($config->get('ask_permission')!==true)return 'off';
        if(!$config->hasSecret('HASH_KEY'))return 'key';
        return get_privacy_policy_url()===''?'policy':'';
    }

    /** The same, told to the operator. */
    public static function status(): string
    {
        return ['off'=>'Apagada: a los clientes no se les pregunta.',
            'key'=>'Todavía no aparece: falta la clave propia para guardar los números cifrados. La pone quien administra el servidor.',
            'policy'=>'Todavía no aparece: primero publica tu política de privacidad y elígela en Ajustes → Privacidad.'][self::missing()]
            ??'Aparece en la compra, en el registro y en la cuenta del cliente. Solo el cliente puede marcarla.';
    }

    /** What the customer accepts, word by word. It is stored with each permission. */
    public static function text(): string
    { return 'Quiero recibir ofertas y promociones de '.get_bloginfo('name').' por WhatsApp. Puedo dejar de recibirlas cuando quiera respondiendo BAJA.'; }

    /** In the "order" location on purpose: a "contact" field comes back marked in the next purchase, maybe made with somebody else's number. */
    public static function checkoutField(): void
    {
        if(!function_exists('woocommerce_register_additional_checkout_field')||self::missing()!=='')return;
        woocommerce_register_additional_checkout_field(['id'=>self::FIELD,'label'=>self::text(),'optionalLabel'=>self::text(),'location'=>'order','type'=>'checkbox','required'=>false,'show_in_order_confirmation'=>false]);
    }

    public static function fromOrder(object $order,?Store $store=null,?Policy $policy=null): string
    {
        if((string)$order->get_meta(self::META)!=='1')return 'unchanged';
        $phone=(string)$order->get_billing_phone();
        return self::grant($phone!==''?$phone:(string)$order->get_shipping_phone(),trim($order->get_billing_first_name().' '.$order->get_billing_last_name()),'checkout',['order_id'=>(int)$order->get_id()],(int)$order->get_customer_id(),...self::services($store,$policy));
    }

    /** Registration and account share the number and the box. Accounts created at the checkout or by the store do not bring them. */
    public static function fromForm(int $user,string $source,?Store $store=null,?Policy $policy=null): string
    {
        if(!isset($_POST[self::PHONE]))return 'unchanged';
        $typed=self::post(self::PHONE);$phone=self::mobile($typed);if($phone===null)return 'no_phone';
        update_user_meta($user,'billing_phone',str_starts_with($phone,'57')?substr($phone,2):'+'.$phone);
        [$store,$policy]=self::services($store,$policy);
        if(self::post(self::BOX)==='1')return self::grant($typed,'',$source,['user_id'=>$user],$user,$store,$policy);
        if(!self::accepted($user,$typed,$store,$policy))return 'unchanged';
        $policy->consent((int)$store->contactByPhone($phone)['id'],'marketing',false,$source,['user_id'=>$user],self::actor($user));
        return 'withdrawn';
    }

    /** Whether this account gave a permission for this number that still counts. It says nothing about permissions given by others. */
    public static function accepted(int $user,string $typed,?Store $store=null,?Policy $policy=null): bool
    {
        $phone=self::mobile($typed);if($phone===null)return false;
        [$store,$policy]=self::services($store,$policy);$contact=$store->contactByPhone($phone);
        return $contact!==null&&$policy->hasConsent((int)$contact['id'],'marketing')&&!$policy->isSuppressed($contact,'marketing')&&self::gave($user,(int)$contact['id'],$store);
    }

    private static function grant(string $typed,string $name,string $source,array $proof,int $user,Store $store,Policy $policy): string
    {
        $phone=self::mobile($typed);if($phone===null)return 'no_phone';
        $contact=$store->contactByPhone($phone);
        if($contact!==null&&$policy->isSuppressed($contact,'marketing'))return 'silenced';
        // The name the person uses in WhatsApp is kept: anybody can type another one here.
        if($contact===null||(string)$contact['name']==='')$contact=$store->contact(null,$phone,$name!==''?$name:null);
        $id=(int)$contact['id'];
        if(!$policy->hasConsent($id,'marketing')||($user>0&&!self::gave($user,$id,$store)))
            $policy->consent($id,'marketing',true,$source,['text'=>self::text()]+$proof,self::actor($user));
        return 'granted';
    }

    private static function gave(int $user,int $contactId,Store $store): bool
    { return $store->db->one('SELECT id FROM '.$store->db->table('consents').' WHERE contact_id=? AND purpose=? AND granted=1 AND actor=? LIMIT 1',[$contactId,'marketing',self::actor($user)])!==null; }

    private static function actor(int $user): string { return $user>0?'customer:'.$user:'customer'; }

    /** Colombian mobiles as people type them; numbers from other countries only with their + and prefix, so a typo does not become one. */
    private static function mobile(string $typed): ?string
    {
        $phone=Phone::normalize($typed);if($phone===null)return null;
        return preg_match(str_starts_with($phone,'57')?'/\A573\d{9}\z/':'/\A\d{8,15}\z/',$phone)===1&&(str_starts_with($phone,'57')||str_starts_with(trim($typed),'+'))?$phone:null;
    }

    private static function post(string $key): string
    { return isset($_POST[$key])&&is_string($_POST[$key])?sanitize_text_field(wp_unslash($_POST[$key])):''; }

    /** @return array{Store,Policy} */
    private static function services(?Store $store,?Policy $policy): array
    {
        if($store!==null&&$policy!==null)return [$store,$policy];
        $db=new WpdbDb($GLOBALS['wpdb']);(new Migrator($db))->migrate();$config=Config::fromWordPress();$store=new Store($db,new SystemClock(),$config);
        return [$store,new Policy($store,$config,new SystemClock())];
    }

    public static function registerForm(): void
    { if(self::missing()==='')self::fields(self::post(self::PHONE),self::post(self::BOX)==='1',''); }

    /** The box speaks about the number above it. After an error, both come back as they were typed. */
    public static function accountForm(): void
    {
        if(self::missing()!=='')return;
        $user=get_current_user_id();$typed=isset($_POST[self::PHONE]);$phone=$typed?self::post(self::PHONE):(string)get_user_meta($user,'billing_phone',true);
        self::fields($phone,$typed?self::post(self::BOX)==='1':self::accepted($user,$phone),'Si antes respondiste BAJA, escríbenos SUSCRIBIR por WhatsApp para volver a recibirlas.');
    }

    private static function fields(string $phone,bool $checked,string $hint): void
    {
        echo '<p class="woocommerce-form-row woocommerce-form-row--wide form-row form-row-wide"><label for="'.self::PHONE.'">'.esc_html('Celular (opcional)').'</label>'
            .'<input type="tel" class="woocommerce-Input woocommerce-Input--text input-text" name="'.self::PHONE.'" id="'.self::PHONE.'" autocomplete="tel" value="'.esc_attr($phone).'"></p>'
            .'<p class="woocommerce-form-row form-row form-row-wide"><label class="woocommerce-form__label woocommerce-form__label-for-checkbox" for="'.self::BOX.'">'
            .'<input type="checkbox" class="woocommerce-form__input woocommerce-form__input-checkbox" name="'.self::BOX.'" id="'.self::BOX.'" value="1"'.($checked?' checked':'').'> <span>'.esc_html(self::text()).'</span></label>'
            .($hint!==''?' <span>'.esc_html($hint).'</span>':'').' <a href="'.esc_url(get_privacy_policy_url()).'">'.esc_html('Política de privacidad').'</a></p>';
    }

    /** For both forms: a marked box needs a number, and a typed number has to work. */
    public static function phoneErrors(mixed $errors): mixed
    {
        if(!isset($_POST[self::PHONE])||!$errors instanceof \WP_Error)return $errors;
        $typed=self::post(self::PHONE);
        if($typed===''&&self::post(self::BOX)==='1')$errors->add(self::PHONE,'Para recibir ofertas por WhatsApp, escribe tu celular.');
        elseif($typed!==''&&self::mobile($typed)===null)$errors->add(self::PHONE,'Revisa tu celular: son 10 dígitos y empieza por 3. Si es de otro país, escríbelo con + y el indicativo.');
        return $errors;
    }
}
