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
        echo '<p>SHA-256 del reporte: <code>'.esc_html($d['report_digest']).'</code>. Los hashes identifican las proyecciones locales; no autentican la fuente ni al revisor.</p>';
        $labels=['blocked'=>'Bloqueados','review'=>'Revisión','excluded'=>'Excluidos','watch'=>'En seguimiento','shortlisted'=>'Preseleccionados'];
        $bars=[]; foreach ($labels as $key=>$label) $bars[]=['label'=>$label,'value'=>$d['counts'][$key],'tone'=>'primary'];
        echo '<section class="bk-card">'.AdminCharts::bars('Estados de filtrado',$bars).'</section>';
        echo '<h2>Candidatos en revisión de evidencia</h2><p>La prioridad de investigación no es un ranking comercial; toda evidencia sigue siendo sintética y no habilita pruebas.</p><div style="overflow-x:auto"><table class="widefat striped" id="bk-funnel-products"><thead><tr><th>Producto</th><th>Evidencia y prioridad</th><th>Mercado</th><th>Escenario mediano (sintético)</th><th>Motivos y bloqueos</th></tr></thead><tbody>';
        foreach ($d['rows'] as $r) {
            $screening=$r['screening']??null;
            echo '<tr><td><strong>'.esc_html($r['title']).'</strong><br>'.esc_html($r['product_ref']).'</td><td>';
            if (isset($r['research_rank'])) {
                echo 'Prioridad de investigación #'.esc_html((string)$r['research_rank']).'<br>Stock reportado: '.esc_html((string)$r['stock_reported']).'<br>Observado UTC: '.esc_html(gmdate('Y-m-d H:i:s',$r['observed_at'])).'<br>';
            }
            if ($screening!==null) {
                echo 'Evidencia insuficiente · rúbrica '.esc_html($screening['rubric_version']).' · cobertura '.esc_html((string)$screening['coverage_pct']).'% · score no disponible · no elegible para prueba';
            } else {
                echo 'Retener para revisión; no hay scoring comercial.';
            }
            echo '</td><td>'.esc_html($r['market_status']).'</td>';
            echo '<td>Precio: '.esc_html(self::money($r['price_minor'])).'<br>Precio mínimo: '.esc_html(self::money($r['min_price_minor'])).'<br>Contribución: '.esc_html(self::money($r['contribution_minor'])).'<br>CPA equilibrio: '.esc_html(self::money($r['cpa_minor'])).'<br>ROAS equilibrio: '.esc_html($r['roas']??'Desconocido').'</td><td>';
            if (isset($r['selection_reasons'])||$screening!==null) {
                echo '<details><summary>Ver evidencia y motivos</summary>';
                if (isset($r['selection_reasons'])) {
                    echo '<p>Motivos de selección:</p><ul>';
                    foreach ($r['selection_reasons'] as $reason) echo '<li><code>'.esc_html($reason).'</code></li>';
                    echo '</ul><p>Señales de calidad informadas:</p><ul>';
                    foreach ($r['quality_flags'] as $flag) echo '<li><code>'.esc_html($flag).'</code></li>';
                    if (!$r['quality_flags']) echo '<li>Sin señales adicionales registradas</li>';
                    echo '</ul><p>Referencias SHA-256:</p><ul><li>Censo: <code>'.esc_html($r['source_digest']).'</code></li><li>Página: <code>'.esc_html($r['page_sha256']).'</code></li>';
                    echo '<li>Investigación de mercado: <code>'.esc_html($r['market_fixture_digest']??'Sin dato').'</code></li><li>Costos: <code>'.esc_html($r['cost_digest']??'Sin dato').'</code></li></ul>';
                }
                if ($screening!==null) {
                    echo '<p>Estado de revisión: '.esc_html($screening['status']).'; sin puntuación ni elegibilidad.</p><ul>';
                    foreach ($screening['blockers'] as $blocker) echo '<li><code>'.esc_html($blocker).'</code></li>';
                    echo '</ul>';
                }
                echo '<p>Bloqueos:</p><ul>';
            } else {
                echo '<ul>';
            }
            foreach ($r['blockers'] as $b) echo '<li>'.esc_html($b).'</li>';
            echo '</ul>';
            if (isset($r['selection_reasons'])||$screening!==null) echo '</details>';
            echo '</td></tr>';
        }
        if (!$d['rows']) echo '<tr><td colspan="5">Sin candidatos seleccionados.</td></tr>';
        echo '</tbody></table></div><p>Referencia de ejecución: <code>'.esc_html($d['run_id']).'</code></p></div>';
    }
}
