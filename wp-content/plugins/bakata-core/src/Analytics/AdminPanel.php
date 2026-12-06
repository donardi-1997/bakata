<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final class AdminPanel
{
    public const SLUG = 'bakata-analytics';
    public static function register(): void { add_action('admin_menu', [self::class, 'menu'], 40); add_action('admin_post_bakata_analytics_save', [self::class, 'save']); }
    public static function menu(): void { add_submenu_page('bakata-intelligence', 'Analítica avanzada', 'Analítica avanzada', 'manage_options', self::SLUG, [self::class, 'render']); }
    public static function save(): void
    {
        if (!current_user_can('manage_options')) wp_die('Acceso no autorizado.', '', ['response'=>403]);
        check_admin_referer('bakata_analytics_save'); $old = AnalyticsConfig::get();
        $clean = ['enabled'=>isset($_POST['enabled']), 'capi_enabled'=>isset($_POST['capi_enabled']), 'sync_enabled'=>isset($_POST['sync_enabled'])];
        foreach (['ga4_measurement_id','gtm_container_id','clarity_project_id','meta_pixel_id'] as $key) $clean[$key] = preg_replace('/[^A-Za-z0-9_-]/', '', sanitize_text_field(wp_unslash($_POST[$key] ?? ''))) ?? '';
        update_option(AnalyticsConfig::OPTION, array_merge($old, $clean), false);
        wp_safe_redirect(add_query_arg(['page'=>self::SLUG,'updated'=>1], admin_url('admin.php'))); exit;
    }
    public static function render(): void
    {
        if (!current_user_can('manage_options')) wp_die('Acceso no autorizado.', '', ['response'=>403]); $c = AnalyticsConfig::get();
        echo '<div class="wrap bk-intel">' . \Bakata\Core\Intelligence\AdminCharts::header('BAA · Analítica avanzada','Consentimiento denegado por defecto. WooCommerce es la fuente de verdad; las métricas simuladas no se mezclan con observadas.');
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="bakata_analytics_save">'; wp_nonce_field('bakata_analytics_save');
        foreach ([['enabled','Activar runtime (sigue requiriendo consentimiento)'],['sync_enabled','Permitir jobs de sincronización (requiere credenciales externas)'],['capi_enabled','Permitir Conversions API (requiere autorización)']] as [$key,$label]) echo '<p><label><input type="checkbox" name="'.esc_attr($key).'" '.checked($c[$key],true,false).'> '.esc_html($label).'</label></p>';
        foreach ([['ga4_measurement_id','GA4 Measurement ID'],['gtm_container_id','GTM Container ID'],['clarity_project_id','Clarity Project ID'],['meta_pixel_id','Meta Pixel ID']] as [$key,$label]) echo '<p><label>'.esc_html($label).'<br><input class="regular-text" name="'.esc_attr($key).'" value="'.esc_attr($c[$key]).'" maxlength="80"></label></p>';
        submit_button('Guardar configuración'); echo '</form>';
        global $wpdb; $summary = ['events'=>0,'page_views'=>0,'orders'=>0,'purchases'=>0,'refunds'=>0,'value_minor'=>0];
        if (is_object($wpdb) && isset($wpdb->prefix)) $summary = (new AnalyticsStore($wpdb, (string)$wpdb->prefix))->summary(time() - 30 * DAY_IN_SECONDS);
        echo '<h2>Panel observado · últimos 30 días</h2><p>Los valores son observados desde eventos propios y no sustituyen la conciliación de WooCommerce. Sin datos se muestra cero, no una estimación.</p>';
        echo \Bakata\Core\Intelligence\AdminCharts::kpis([
            ['label'=>'Eventos recibidos','value'=>(string)$summary['events'],'hint'=>'observado','tone'=>'primary'],
            ['label'=>'Vistas de página','value'=>(string)$summary['page_views'],'hint'=>'observado','tone'=>'accent'],
            ['label'=>'Pedidos colocados','value'=>(string)$summary['orders'],'hint'=>'no equivale a cobrado','tone'=>'warning'],
            ['label'=>'Compras verificadas','value'=>(string)$summary['purchases'],'hint'=>'pago/colección verificado','tone'=>'success'],
            ['label'=>'Reembolsos','value'=>(string)$summary['refunds'],'hint'=>'observado','tone'=>'error'],
        ]);
        echo '<section class="bk-card"><h2>Estado</h2><p>'.esc_html($c['enabled']?'Configurado pero bloqueado por consentimiento, exclusión o propósito':'Desactivado por defecto').'</p><p>Integridad: deduplicación por event_id · PII: no permitida · Datos simulados: separados.</p></section></div>';
    }
}
