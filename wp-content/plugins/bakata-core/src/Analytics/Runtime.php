<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

require_once __DIR__ . '/MetaPixel.php';

final class Runtime
{
    public static function register(): void
    {
        add_action('wp_footer', [self::class, 'render'], 99);
        add_action('bakata_analytics_commerce_event', [self::class, 'commerce'], 10, 1);
        WooTracker::register();
        MetaPixel::register();
    }

    public static function activate(): void
    {
        global $wpdb;
        if (is_object($wpdb) && isset($wpdb->prefix)) (new AnalyticsStore($wpdb, (string)$wpdb->prefix))->migrate();
        if (function_exists('wp_next_scheduled') && function_exists('wp_schedule_event') && !wp_next_scheduled(AnalyticsPrivacy::CRON)) wp_schedule_event(time() + 86400, 'daily', AnalyticsPrivacy::CRON);
    }

    public static function deactivate(): void
    {
        if (function_exists('wp_clear_scheduled_hook')) wp_clear_scheduled_hook(AnalyticsPrivacy::CRON);
    }

    public static function ensureSchedule(): void
    {
        if (function_exists('wp_next_scheduled') && function_exists('wp_schedule_event') && !wp_next_scheduled(AnalyticsPrivacy::CRON)) wp_schedule_event(time() + 86400, 'daily', AnalyticsPrivacy::CRON);
    }

    public static function retention(): void
    {
        global $wpdb;
        if (is_object($wpdb) && isset($wpdb->prefix)) AnalyticsPrivacy::purge($wpdb, (string)$wpdb->prefix, time());
    }

    public static function consent(): array
    {
        $raw = isset($_COOKIE['bakata_consent']) && is_string($_COOKIE['bakata_consent']) ? wp_unslash($_COOKIE['bakata_consent']) : '';
        $decoded = $raw !== '' ? json_decode($raw, true) : null;
        return ConsentManager::normalize($decoded);
    }

    private static function hasChoice(): bool
    {
        if (!isset($_COOKIE['bakata_consent']) || !is_string($_COOKIE['bakata_consent'])) return false;
        $value = json_decode(wp_unslash($_COOKIE['bakata_consent']), true);
        return is_array($value) && array_intersect(array_keys($value), ConsentManager::PURPOSES) !== [];
    }

    private static function excluded(): bool
    {
        $admin = function_exists('current_user_can') && current_user_can('manage_options');
        $test = defined('WP_ENVIRONMENT_TYPE') && in_array(WP_ENVIRONMENT_TYPE, ['local', 'development', 'staging'], true)
            && defined('BAKATA_ANALYTICS_INCLUDE_TESTS') && BAKATA_ANALYTICS_INCLUDE_TESTS !== true;
        return ConsentManager::excluded($admin, $test, true);
    }

    private static function sensitivePage(): bool
    {
        $path = strtolower((string)parse_url((string)($_SERVER['REQUEST_URI'] ?? ''), PHP_URL_PATH));
        return str_contains($path, '/checkout') || str_contains($path, '/cart') || str_contains($path, '/my-account')
            || str_contains($path, '/account') || str_contains($path, 'order-received') || str_contains($path, 'payment');
    }

    private static function pixelIdOf(string $value): string
    {
        return preg_match('/\A[A-Za-z0-9_-]{1,80}\z/', $value) === 1 ? $value : '';
    }

    /** The pixel ID when it is configured and switched on, whatever the visitor chose: only for things that carry no data. */
    public static function metaPixelConfigured(): string
    {
        $config = AnalyticsConfig::get();
        return AnalyticsConfig::active('meta_pixel_id') ? self::pixelIdOf($config['meta_pixel_id']) : '';
    }

    /** The pixel ID only when consent, configuration and exclusions all allow sending to Meta. */
    public static function metaPixelId(): string
    {
        $id = self::metaPixelConfigured();
        return $id !== '' && ProviderGate::allowed('meta_pixel_id', self::consent(), self::excluded()) ? $id : '';
    }

    public static function commerce(Event $event): void
    {
        if (!self::excluded()) {
            global $wpdb;
            if (is_object($wpdb) && isset($wpdb->prefix)) (new AnalyticsStore($wpdb, (string)$wpdb->prefix))->record($event);
            if (ConsentManager::allows(self::consent(), ConsentManager::ANALYTICS)) do_action('bakata_analytics_event_ready', $event);
        }
    }

    public static function render(): void
    {
        if (self::excluded()) return;
        $consent = self::consent(); $config = AnalyticsConfig::get();
        $ids = ['ga4' => $config['ga4_measurement_id'], 'gtm' => $config['gtm_container_id'], 'clarity' => $config['clarity_project_id'], 'meta' => $config['meta_pixel_id']];
        $hasChoice = self::hasChoice();
        $checked = static fn(string $purpose): string => $consent[$purpose] ? ' checked' : '';
        if ($hasChoice) echo '<button type="button" id="bakata-consent-open">Preferencias de privacidad</button>';
        echo '<section id="bakata-consent" role="dialog" aria-label="Privacidad" data-config="'.esc_attr((string)wp_json_encode($ids)).'"'.($hasChoice ? ' hidden' : '').'><p>Usamos analítica opcional para mejorar la tienda. Puedes aceptar, rechazar o configurar preferencias.</p>';
        echo '<button type="button" data-bakata-consent="all">Aceptar opcionales</button><button type="button" data-bakata-consent="none">Rechazar</button><button type="button" data-bakata-consent="configure">Configurar preferencias</button>';
        echo '<fieldset data-bakata-consent-options hidden><legend>Preferencias por finalidad</legend>';
        echo '<label><input type="checkbox" data-bakata-choice="analytics"'.$checked(ConsentManager::ANALYTICS).'> Analítica</label>';
        echo '<label><input type="checkbox" data-bakata-choice="advertising"'.$checked(ConsentManager::ADVERTISING).'> Publicidad</label>';
        echo '<label><input type="checkbox" data-bakata-choice="clarity"'.$checked(ConsentManager::CLARITY).'> Mapas de interacción</label>';
        echo '<button type="button" data-bakata-consent="save">Guardar preferencias</button></fieldset></section>';
        echo '<script>(function(){const c=document.getElementById("bakata-consent"),f=c&&c.querySelector("[data-bakata-consent-options]"),o=document.getElementById("bakata-consent-open");if(!c||!f)return;const choices=()=>Object.fromEntries(["analytics","advertising","clarity"].map(k=>[k,c.querySelector("[data-bakata-choice="+k+"]").checked]));const save=v=>{document.cookie="bakata_consent="+encodeURIComponent(JSON.stringify(v))+";path=/;max-age=31536000;SameSite=Lax";location.reload()};if(o)o.onclick=()=>{c.hidden=false;f.hidden=false};c.querySelector("[data-bakata-consent=configure]").onclick=()=>{f.hidden=false};c.querySelector("[data-bakata-consent=all]").onclick=()=>save({analytics:true,advertising:true,clarity:true});c.querySelector("[data-bakata-consent=none]").onclick=()=>save({analytics:false,advertising:false,clarity:false});c.querySelector("[data-bakata-consent=save]").onclick=()=>save(choices())})();</script>';
        $consentMode = (string) wp_json_encode([
            'analytics_storage' => $consent[ConsentManager::ANALYTICS] ? 'granted' : 'denied',
            'ad_storage' => $consent[ConsentManager::ADVERTISING] ? 'granted' : 'denied',
            'ad_user_data' => $consent[ConsentManager::ADVERTISING] ? 'granted' : 'denied',
            'ad_personalization' => $consent[ConsentManager::ADVERTISING] ? 'granted' : 'denied',
        ]);
        $id = static fn(string $v): string => preg_match('/\A[A-Za-z0-9_-]{1,80}\z/', $v) ? $v : '';
        $ga = $id($ids['ga4']); $gtm = $id($ids['gtm']); $clarity = $id($ids['clarity']); $meta = $id($ids['meta']);
        if (!self::sensitivePage() && ProviderGate::allowed('ga4_measurement_id', $consent, self::excluded()) && $ga !== '') echo '<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments)}gtag("consent","default",'.$consentMode.');gtag("js",new Date);gtag("config","'.esc_js($ga).'");</script><script async src="https://www.googletagmanager.com/gtag/js?id='.esc_attr($ga).'" data-bakata-provider="ga4"></script>';
        if (!self::sensitivePage() && ProviderGate::allowed('gtm_container_id', $consent, self::excluded()) && $gtm !== '') echo '<script>window.dataLayer=window.dataLayer||[];window.gtag=window.gtag||function(){window.dataLayer.push(arguments)};gtag("consent","default",'.$consentMode.');(function(w,d,s,l,i){w[l]=w[l]||[];w[l].push({"gtm.start":new Date().getTime(),event:"gtm.js"});var f=d.getElementsByTagName(s)[0],j=d.createElement(s),dl=l!=="dataLayer"?"&l="+l:"";j.async=true;j.src="https://www.googletagmanager.com/gtm.js?id="+i+dl;j.dataset.bakataProvider="gtm";f.parentNode.insertBefore(j,f)})(window,document,"script","dataLayer","'.esc_js($gtm).'");</script>';
        if (!self::sensitivePage() && $clarity !== '' && ProviderGate::allowed('clarity_project_id', $consent, self::excluded())) echo '<script>(function(c,l,a,r,i,t,y){c[a]=c[a]||function(){(c[a].q=c[a].q||[]).push(arguments)};t=l.createElement(r);t.async=1;t.src="https://www.clarity.ms/tag/"+i;t.dataset.bakataProvider="clarity";y=l.getElementsByTagName(r)[0];y.parentNode.insertBefore(t,y)})(window,document,"clarity","script","'.esc_js($clarity).'" );</script>';
        if ($meta !== '' && ProviderGate::allowed('meta_pixel_id', $consent, self::excluded())) MetaPixel::render($meta);
        if ($config['enabled'] && $consent[ConsentManager::ANALYTICS]) echo '<script>(function(){if(window.__bakataAnalyticsRuntime)return;window.__bakataAnalyticsRuntime=true;window.dataLayer=window.dataLayer||[];var id=function(){if(window.crypto&&crypto.getRandomValues){var b=new Uint8Array(16);crypto.getRandomValues(b);return Array.from(b,function(x){return x.toString(16).padStart(2,"0")}).join("")}return "00000000000000000000000000000000"};var push=function(name,attrs){var e={event:name,event_id:id(),event_source:"storefront",event_version:1};Object.keys(attrs||{}).forEach(function(k){if(["page_type","product_id","quantity","result_count","item_count"].indexOf(k)>=0)e[k]=attrs[k]});window.dataLayer.push(e)};var body=document.body.className;var page=body.indexOf("woocommerce-shop")>=0?"catalog":(body.indexOf("single-product")>=0?"product":(body.indexOf("woocommerce-cart")>=0?"cart":(body.indexOf("woocommerce-checkout")>=0?"checkout":"other")));push("page_view",{page_type:page});var products=document.querySelectorAll(".products .product");if(products.length)push("view_item_list",{result_count:Math.min(products.length,1000000)});document.addEventListener("click",function(e){var el=e.target.closest&&e.target.closest(".add_to_cart_button");if(!el)return;var p=parseInt(el.getAttribute("data-product_id")||"0",10);if(p>0)push("add_to_cart",{product_id:p,quantity:1})},{passive:true})})();</script>';
    }
}
