<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

use Bakata\Core\Intelligence\AdminCharts;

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
    /** Fixed reporting windows; no request-controlled SQL or unbounded reads. */
    public static function days(mixed $value): int
    {
        return is_string($value)&&in_array($value,['7','30','90'],true)?(int)$value:30;
    }
    private static function configuration(array $c,bool $updated): void
    {
        echo '<details class="bk-card bk-collapsible" id="bk-analytics-settings"'.($updated?' open':'').'><summary>Configurar medición e integraciones</summary>';
        if ($updated) echo '<p role="status">Configuración guardada. No acredita conexión ni autorización externa.</p>';
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="bakata_analytics_save">'; wp_nonce_field('bakata_analytics_save');
        foreach ([['enabled','Activar runtime (sigue requiriendo consentimiento)'],['sync_enabled','Permitir jobs de sincronización (requiere credenciales externas)'],['capi_enabled','Permitir Conversions API (requiere autorización)']] as [$key,$label]) echo '<p><label><input type="checkbox" name="'.esc_attr($key).'" '.checked($c[$key],true,false).'> '.esc_html($label).'</label></p>';
        echo '<div class="bk-analytics-fields">';
        foreach ([['ga4_measurement_id','GA4 Measurement ID'],['gtm_container_id','GTM Container ID'],['clarity_project_id','Clarity Project ID'],['meta_pixel_id','Meta Pixel ID']] as [$key,$label]) echo '<p><label>'.esc_html($label).'<br><input class="regular-text" name="'.esc_attr($key).'" value="'.esc_attr($c[$key]).'" maxlength="80"></label></p>';
        echo '</div>'; submit_button('Guardar configuración'); echo '</form></details>';
    }
    public static function render(): void
    {
        if (!current_user_can('manage_options')) wp_die('Acceso no autorizado.', '', ['response'=>403]);
        $c=AnalyticsConfig::get();
        $days=self::days($_GET['bk_days']??null);$until=time();$since=$until-$days*DAY_IN_SECONDS;
        global $wpdb;
        $counts=is_object($wpdb)&&isset($wpdb->prefix)?(new AnalyticsStore($wpdb,(string)$wpdb->prefix))->observedCounts($since,$until):null;
        echo '<div class="wrap bk-intel bk-analytics">'.AdminCharts::header('BAA · Analítica avanzada','Consentimiento denegado por defecto. WooCommerce es la fuente de verdad; las métricas simuladas no se mezclan con observadas.');
        echo '<nav class="bk-detail-nav" aria-label="Secciones de analítica"><a href="#bk-analytics-conversion">Conversión</a><a href="#bk-analytics-attribution">Atribución</a><a href="#bk-analytics-profit">Rentabilidad</a><a href="#bk-analytics-measurement">Medición</a></nav>';
        echo '<section class="bk-card" id="bk-analytics-conversion"><h2>Conversión · eventos observados</h2><form class="bk-filters" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><label for="bk-analytics-days">Periodo<select id="bk-analytics-days" name="bk_days">';
        foreach ([7,30,90] as $option) echo '<option value="'.$option.'"'.selected($days,$option,false).'>Últimos '.$option.' días</option>';
        echo '</select></label>';submit_button('Aplicar periodo','secondary','bk_analytics_period',false);echo '</form>';
        echo '<p class="bk-muted">Ventana UTC: '.esc_html(gmdate('Y-m-d H:i:s',$since).' — '.gmdate('Y-m-d H:i:s',$until)).'. Recuentos de eventos almacenados, no usuarios, sesiones ni un embudo de la misma cohorte.</p>';
        if ($counts===null) {
            echo '<p role="status">'.AdminCharts::badge('Lectura no disponible','warning').' No se pudieron consultar los eventos locales. No se muestran ceros como sustituto de una lectura fallida.</p>';
        } else {
            echo AdminCharts::kpis([
                ['label'=>'Eventos recibidos','value'=>(string)array_sum($counts),'hint'=>'registro local','tone'=>'primary'],
                ['label'=>'Vistas de página','value'=>(string)$counts['page_view'],'hint'=>'eventos locales; cobertura no verificada','tone'=>'accent'],
                ['label'=>'Pedidos colocados','value'=>(string)$counts['order_placed'],'hint'=>'no equivale a cobrado','tone'=>'warning'],
                ['label'=>'Compras verificadas','value'=>(string)$counts['purchase'],'hint'=>'eventos purchase registrados','tone'=>'success'],
                ['label'=>'Reembolsos','value'=>(string)$counts['refund'],'hint'=>'eventos registrados','tone'=>'error'],
            ]);
            if (array_sum($counts)===0) echo '<p role="status">Sin eventos locales en este periodo. No implica ausencia de visitas o ventas.</p>';
            echo '<details class="bk-collapsible"><summary>Desglose de eventos de tienda y pedidos</summary><div class="bk-grid"><section>'.AdminCharts::bars('Eventos de tienda',[
                ['label'=>'Vistas de producto','value'=>$counts['view_item']],
                ['label'=>'Añadidos al carrito','value'=>$counts['add_to_cart']],
                ['label'=>'Inicio de checkout','value'=>$counts['begin_checkout']],
                ['label'=>'Clics en WhatsApp','value'=>$counts['whatsapp_click']],
            ]).'</section><section>'.AdminCharts::bars('Estados de pedido registrados',[
                ['label'=>'Confirmados','value'=>$counts['order_confirmed']],
                ['label'=>'Entregados (evento registrado)','value'=>$counts['order_delivered']],
                ['label'=>'Rechazados','value'=>$counts['order_rejected']],
            ]).'</section></div></details>';
        }
        echo '<p>La captura del navegador no tiene ingesta local completa. No se calcula una tasa de conversión con estos eventos ni se sustituyen los pedidos conciliados de WooCommerce.</p></section>';
        echo '<div class="bk-grid"><section class="bk-card" id="bk-analytics-attribution"><h2>Atribución</h2><p>'.AdminCharts::badge('Sin atribución global conciliada','muted').'</p><p>Las dimensiones UTM no forman una serie de ventas atribuibles en este registro. Consulta los experimentos revisados; sus CPA y ROAS excluyen pedidos no atribuidos a publicidad.</p><p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-marketing-center')).'">Campañas y creatividades</a> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-marketing-portfolio')).'">Portafolio de marketing</a></p></section>';
        echo '<section class="bk-card" id="bk-analytics-profit"><h2>Rentabilidad</h2><p>'.AdminCharts::badge('Sin rentabilidad global conciliada','muted').'</p><p>No se estiman ingresos, costos ni márgenes globales a partir de eventos. Las evaluaciones de producto y experimentos conservan su alcance y fecha propios.</p><p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-catalog-review')).'">Evaluación de productos</a> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-operational-center')).'">Presupuesto y resultados</a></p></section></div>';
        echo '<section class="bk-card" id="bk-analytics-measurement"><h2>Medición y privacidad</h2><p>Estado de configuración local, no prueba de conexión o entrega de eventos.</p><ul class="bk-analytics-status">';
        foreach (['enabled'=>'Runtime','sync_enabled'=>'Sincronización','capi_enabled'=>'Conversions API'] as $key=>$label) echo '<li>'.esc_html($label).' '.AdminCharts::badge($c[$key]?'Configurado · sujeto a controles':'Desactivado',$c[$key]?'warning':'muted').'</li>';
        foreach (['ga4_measurement_id'=>'GA4','gtm_container_id'=>'GTM','clarity_project_id'=>'Clarity','meta_pixel_id'=>'Meta Pixel'] as $key=>$label) echo '<li>'.esc_html($label).' '.AdminCharts::badge($c[$key]!==''?'ID configurado · sin verificar':'Sin ID','muted').'</li>';
        echo '</ul><p>Consentimiento por finalidad · exclusión de administradores · deduplicación por event_id · PII no permitida · datos simulados separados.</p></section>';
        self::configuration($c,isset($_GET['updated'])&&$_GET['updated']==='1');
        echo '</div>';
    }
}
