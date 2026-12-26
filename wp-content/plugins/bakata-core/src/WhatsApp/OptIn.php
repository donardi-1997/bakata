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
    private const STOP='bakata_whatsapp_stop';
    private const PHONE='bakata_phone';

    public static function register(): void
    {
        add_action('woocommerce_init',[self::class,'checkoutField']);
        add_action('woocommerce_store_api_checkout_order_processed',static fn($order)=>self::safely(static fn()=>self::fromOrder($order),'order '.$order->get_id()));
        add_action('woocommerce_register_form',[self::class,'registerForm']);
        add_filter('woocommerce_process_registration_errors',[self::class,'phoneErrors']);
        add_action('woocommerce_created_customer',static fn($user)=>self::safely(static fn()=>self::fromForm((int)$user,'registration'),'user '.(int)$user));
        add_action('woocommerce_edit_account_form_fields',static fn()=>self::safely(static fn()=>self::accountForm())); // WordPress passes '' to a hook without arguments
        add_action('woocommerce_save_account_details_errors',[self::class,'phoneErrors']);
        add_action('woocommerce_save_account_details',static fn($user)=>self::safely(static fn()=>self::fromForm((int)$user,'account'),'user '.(int)$user));
        add_action('admin_init',static function():void{if(function_exists('wp_add_privacy_policy_content'))wp_add_privacy_policy_content('Bakatá · WhatsApp','<p>'.esc_html(self::policy()).'</p>');});
    }

    /** Suggested paragraph for the privacy policy, shown by WordPress in its own guide. */
    private const POLICY='Si marcas la casilla de ofertas al comprar, al registrarte o en tu cuenta, guardamos tu nombre y tu número de celular para enviarte promociones por WhatsApp. Es opcional y no afecta tu compra. Puedes dejar de recibirlas cuando quieras respondiendo BAJA, y pedirnos que borremos tus datos.';

    /** The paragraph, with who is responsible for the data when the operator wrote it in Ajustes (only name, tax number and a contact). */
    public static function policy(?Config $config=null): string
    {
        $config??=Config::fromWordPress();$name=trim((string)$config->get('seller_name'));$nit=trim((string)$config->get('seller_nit'));$contact=trim((string)$config->get('seller_contact'));
        return self::POLICY.($name!==''&&$nit!==''?' Responsable del tratamiento de tus datos: '.$name.', NIT '.$nit.'.'.($contact!==''?' Para ejercer tus derechos escribe a: '.$contact.'.':''):'');
    }

    /** A purchase or a registration never fails because of this; the log names it, so that a lost answer can be found. */
    private static function safely(callable $do,string $where='form'): void
    { try{$do();}catch(\Throwable $e){error_log('Bakata WhatsApp opt-in: '.get_class($e).', '.$where);} }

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
        if((string)$order->get_meta(self::META)!=='1'||self::missing()!=='')return 'unchanged';
        $phone=(string)$order->get_billing_phone();
        return self::grant($phone!==''?$phone:(string)$order->get_shipping_phone(),trim($order->get_billing_first_name().' '.$order->get_billing_last_name()),'checkout',['order_id'=>(int)$order->get_id()],(int)$order->get_customer_id(),...self::services($store,$policy));
    }

    /** Registration and account share the number and the box. Accounts created at the checkout or by the store do not bring them. */
    public static function fromForm(int $user,string $source,?Store $store=null,?Policy $policy=null): string
    {
        if(!isset($_POST[self::PHONE]))return 'unchanged';
        $typed=self::post(self::PHONE);$phone=self::mobile($typed);[$store,$policy]=self::services($store,$policy);
        if($phone!==null)update_user_meta($user,'billing_phone',str_starts_with($phone,'57')?substr($phone,2):'+'.$phone);
        $stopped=[];foreach(self::given($user,$store,$policy) as $contact)if(in_array((string)$contact['id'],self::stops(),true)){
            $policy->consent((int)$contact['id'],'marketing',false,$source,['user_id'=>$user],self::actor($user));$stopped[]=(int)$contact['id'];
        }
        if($phone===null)return $stopped===[]?'no_phone':'withdrawn';
        // Nothing new is accepted while the shop is not asking, and stopping a number wins over accepting it in the same page.
        if(self::post(self::BOX)!=='1'||self::missing()!==''||in_array((int)($store->contactByPhone($phone)['id']??0),$stopped,true))return $stopped===[]?'unchanged':'withdrawn';
        return self::grant($typed,'',$source,['user_id'=>$user],$user,$store,$policy);
    }
    /** @return list<string> the numbers to stop, as the account form names them */
    private static function stops(): array
    { return is_array($_POST[self::STOP]??null)?array_values(array_filter($_POST[self::STOP],static fn(mixed $v):bool=>is_string($v)&&ctype_digit($v))):[]; }

    /** People this account signed up who still receive offers. It says nothing about permissions given by others. @return list<array<string,mixed>> */
    public static function given(int $user,?Store $store=null,?Policy $policy=null): array
    {
        [$store,$policy]=self::services($store,$policy);$out=[];
        foreach($store->db->all('SELECT DISTINCT contact_id FROM '.$store->db->table('consents').' WHERE actor=? AND purpose=? AND granted=1 ORDER BY contact_id',[self::actor($user),'marketing']) as $row){
            $contact=$store->contactById((int)$row['contact_id']);
            if($contact!==null&&$contact['phone_last4']!==null&&$policy->hasConsent((int)$contact['id'],'marketing')&&!$policy->isSuppressed($contact,'marketing'))$out[]=$contact;
        }
        return $out;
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
    { if(self::missing()==='')echo self::phone(self::post(self::PHONE)).self::box(self::BOX,self::text(),''); }

    /**
     * No box comes marked here either, so typing another number never signs it up. Whoever already receives offers can
     * always stop them, also when the shop no longer asks.
     */
    public static function accountForm(?Store $store=null,?Policy $policy=null): void
    {
        [$store,$policy]=self::services($store,$policy);$user=get_current_user_id();$saved=(string)get_user_meta($user,'billing_phone',true);
        $given=self::given($user,$store,$policy);$known=$store->contactByPhone(self::mobile($saved)??'');
        $ask=self::missing()===''&&!in_array($known['id']??null,array_column($given,'id'),true);if(!$ask&&$given===[])return;
        echo self::phone(isset($_POST[self::PHONE])?self::post(self::PHONE):$saved);
        if($ask)echo self::box(self::BOX,self::text(),'Si antes respondiste BAJA, escríbenos SUSCRIBIR por WhatsApp para volver a recibirlas.');
        foreach($given as $contact)echo self::box(self::STOP,'No quiero recibir más ofertas en el número terminado en '.$contact['phone_last4'].'.','',(string)$contact['id']);
    }

    private static function phone(string $phone): string
    {
        return '<p class="woocommerce-form-row woocommerce-form-row--wide form-row form-row-wide"><label for="'.self::PHONE.'">'.esc_html('Celular (opcional)').'</label>'
            .'<input type="tel" class="woocommerce-Input woocommerce-Input--text input-text" name="'.self::PHONE.'" id="'.self::PHONE.'" autocomplete="tel" value="'.esc_attr($phone).'"></p>';
    }
    /** After an error it comes back as it was left. */
    private static function box(string $name,string $text,string $hint,string $number=''): string
    {
        $id=$name.($number!==''?'_'.$number:'');$checked=$number!==''?in_array($number,self::stops(),true):self::post($name)==='1';
        return '<p class="woocommerce-form-row form-row form-row-wide"><label class="woocommerce-form__label woocommerce-form__label-for-checkbox" for="'.$id.'">'
            .'<input type="checkbox" class="woocommerce-form__input woocommerce-form__input-checkbox" name="'.$name.($number!==''?'[]':'').'" id="'.$id.'" value="'.($number!==''?$number:'1').'"'.($checked?' checked':'').'> <span>'.esc_html($text).'</span></label>'
            .($hint!==''?'<br><span>'.esc_html($hint).'</span>':'').($name===self::BOX?' <a href="'.esc_url(get_privacy_policy_url()).'">'.esc_html('Política de privacidad').'</a>':'').'</p>';
    }

    /** For both forms: a marked box needs a mobile, and so does a new number. One already saved never gets in the way of other changes. */
    public static function phoneErrors(mixed $errors): mixed
    {
        if(!isset($_POST[self::PHONE])||!$errors instanceof \WP_Error)return $errors;
        $typed=self::post(self::PHONE);
        if(self::post(self::BOX)!=='1'&&$typed===sanitize_text_field((string)get_user_meta(get_current_user_id(),'billing_phone',true)))return $errors;
        if($typed===''&&self::post(self::BOX)==='1')$errors->add(self::PHONE,'Para recibir ofertas por WhatsApp, escribe tu celular.');
        elseif($typed!==''&&self::mobile($typed)===null)$errors->add(self::PHONE,'Revisa tu celular: son 10 dígitos y empieza por 3. Si es de otro país, escríbelo con + y el indicativo.');
        return $errors;
    }
}
