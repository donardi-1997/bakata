<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class FunnelPanel
{
    public const SLUG='bakata-funnel';
    public static function register(): void { add_action('admin_menu',[self::class,'menu'],28); }
    public static function menu(): void {
        add_submenu_page(AdminPanel::SLUG,'Embudo de inteligencia','Embudo de inteligencia',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }
    private static function money(?int $v): string {
        return $v===null?'Desconocido':'COP '.number_format($v/100,2,',','.');
    }
    public static function render(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) { wp_die('Acceso no autorizado.','',['response'=>403]); return; }
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Embudo de inteligencia','Vista sintética de solo lectura. No autoriza venta, pruebas comerciales ni inversión.');
        if (!FunnelPublishedView::enabled()) { echo '<p>Publicación privada no configurada.</p></div>'; return; }
        $view=FunnelPublishedView::read();
        if ($view['data']===null) {
            $labels=['missing'=>'Sin publicación disponible','stale'=>'Publicación vencida','invalid'=>'Publicación inválida'];
            echo '<p>'.esc_html($labels[$view['status']]).'</p></div>'; return;
        }
        $d=$view['data'];
        echo '<p>Observación UTC: '.esc_html(gmdate('Y-m-d H:i:s',$d['as_of'])).' · Publicación UTC: '.esc_html(gmdate('Y-m-d H:i:s',$d['published_at'])).'</p>';
        echo '<p>Evaluados: '.esc_html((string)$d['scanned']).' · Cupo de investigación: '.esc_html((string)$d['budget']).' · Cobertura global no verificada. '.($d['truncated']?'Lote truncado.':'').'</p>';
        $labels=['blocked'=>'Bloqueados','review'=>'Revisión','excluded'=>'Excluidos','watch'=>'En seguimiento','shortlisted'=>'Preseleccionados'];
        $bars=[]; foreach ($labels as $key=>$label) $bars[]=['label'=>$label,'value'=>$d['counts'][$key],'tone'=>'primary'];
        echo '<section class="bk-card">'.AdminCharts::bars('Estados de filtrado',$bars).'</section>';
        echo '<h2>Candidatos en revisión de evidencia</h2><div style="overflow-x:auto"><table class="widefat striped" id="bk-funnel-products"><thead><tr><th>Producto</th><th>Mercado y scoring</th><th>Escenario mediano (sintético)</th><th>Motivos</th></tr></thead><tbody>';
        foreach ($d['rows'] as $r) {
            $screening=$r['screening']??null;
            $decision=$screening===null?'Retener para revisión':'Evidencia insuficiente · '.esc_html($screening['rubric_version']).' · cobertura '.esc_html((string)$screening['coverage_pct']).'% · no elegible para prueba';
            echo '<tr><td><strong>'.esc_html($r['title']).'</strong><br>'.esc_html($r['product_ref']).'</td><td>'.esc_html($r['market_status']).'<br>'.$decision.'</td><td>Precio: '.esc_html(self::money($r['price_minor'])).'<br>Precio mínimo: '.esc_html(self::money($r['min_price_minor'])).'<br>Contribución: '.esc_html(self::money($r['contribution_minor'])).'<br>CPA equilibrio: '.esc_html(self::money($r['cpa_minor'])).'<br>ROAS equilibrio: '.esc_html($r['roas']??'Desconocido').'</td><td><ul>';
            foreach ($r['blockers'] as $b) echo '<li>'.esc_html($b).'</li>';
            echo '</ul></td></tr>';
        }
        if (!$d['rows']) echo '<tr><td colspan="4">Sin candidatos seleccionados.</td></tr>';
        echo '</tbody></table></div><p>Referencia de ejecución: <code>'.esc_html($d['run_id']).'</code></p></div>';
    }
}
