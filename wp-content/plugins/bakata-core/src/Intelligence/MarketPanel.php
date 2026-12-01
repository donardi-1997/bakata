<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Read-only weekly market intelligence. No upload form, no actions, no approvals. */
final class MarketPanel
{
    public const SLUG='bakata-market';

    public static function register(): void { add_action('admin_menu',[self::class,'menu'],29); }

    public static function menu(): void
    {
        add_submenu_page(AdminPanel::SLUG,'Radar de mercado','Radar de mercado',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }

    private static function cell(string $v): string { return '<td>'.esc_html($v).'</td>'; }

    public static function render(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) { wp_die('Acceso no autorizado.','',['response'=>403]); }
        echo '<div class="wrap"><h1>Radar de mercado</h1><p>Solo lectura. Precios públicos observados en fuentes permitidas; '
            .'las coincidencias probables no son equivalencias confirmadas. Margen, CPA y ROAS solo aparecen con costos revisados. '
            .'No autoriza compras, publicación ni gasto.</p>';
        if (!MarketPublishedView::enabled()) { echo '<p>Publicación privada no habilitada.</p></div>'; return; }
        $p=MarketPublishedView::read();
        $labels=['fresh'=>'Publicación disponible','missing'=>'Sin publicación','stale'=>'Publicación vencida (más de 8 días)','invalid'=>'Publicación inválida'];
        echo '<p role="status"><strong>'.esc_html($labels[$p['status']]).'</strong>';
        if ($p['published_at']!==null) { echo ' · Publicado UTC: '.esc_html(gmdate('Y-m-d H:i',$p['published_at'])); }
        echo '</p>';
        $d=$p['data'];
        if ($d===null) { echo '</div>'; return; }
        $priced=count(array_filter($d['candidates'],static fn($c)=>$c['market']!==null));
        echo '<p>Ejecución '.esc_html((string)$d['run_id']).' · '.esc_html($d['generated_at']).' · Fuentes: '
            .esc_html(implode(', ',$d['sources'])).' · Candidatos: '.esc_html((string)count($d['candidates']))
            .' · Con precio de mercado: '.esc_html((string)$priced).'</p>';
        echo '<div style="overflow-x:auto"><table class="widefat striped"><caption class="screen-reader-text">Candidatos</caption><thead><tr>';
        foreach (['Candidato','Estado','Precio de mercado (mín · mediana · máx)','Competencia','Dropi (precio base reportado · stock · múltiplo de mercado)','Precio mínimo viable','Margen a mediana','CPA máx.','ROAS equilibrio','Evidencia'] as $h) {
            echo '<th scope="col">'.esc_html($h).'</th>';
        }
        echo '</tr></thead><tbody>';
        foreach ($d['candidates'] as $c) {
            $m=$c['market'];
            echo '<tr><th scope="row">'.esc_html($c['id'].' · '.$c['name']).'</th>';
            echo self::cell(MarketSnapshot::STATUS[$c['status']]);
            echo self::cell($m===null?'Desconocido':MarketSnapshot::money($m['min']).' · '.MarketSnapshot::money($m['median']).' · '.MarketSnapshot::money($m['max']).' (n='.$m['n'].')');
            echo self::cell(MarketSnapshot::COMPETITION[$c['competition']].' · '.$c['matched'].' listados · '.$c['sources_with_match'].' fuentes');
            echo self::cell($c['dropi_status']!=='fresh'?MarketSnapshot::DROPI[$c['dropi_status']]:
                MarketSnapshot::money($c['dropi_base_price_minor']).' · stock '.($c['dropi_stock']===null?'desconocido':(string)$c['dropi_stock'])
                .' · '.($c['market_to_base_ratio']===null?'múltiplo desconocido':str_replace('.',',',$c['market_to_base_ratio']).'x')
                .' (precio base no es costo revisado)');
            echo self::cell(MarketSnapshot::money($c['min_viable_price_minor']));
            echo self::cell($c['margin_pct']===null?'Desconocido':str_replace('.',',',$c['margin_pct']).'%');
            echo self::cell(MarketSnapshot::money($c['max_cpa_minor']));
            echo self::cell($c['breakeven_roas']===null?'Desconocido':str_replace('.',',',$c['breakeven_roas']).'x');
            echo '<td>';
            if ($c['missing_inputs']!==[]) { echo '<p>Falta: '.esc_html(implode(', ',$c['missing_inputs'])).'</p>'; }
            if ($c['listings']!==[] || $c['risks']!==[]) {
                echo '<details><summary>Ver listados y riesgos</summary>';
                if ($c['risks']!==[]) { echo '<ul>'; foreach ($c['risks'] as $r) { echo '<li>'.esc_html($r).'</li>'; } echo '</ul>'; }
                echo '<ul>';
                foreach ($c['listings'] as $l) {
                    $change=$l['price_change_pct']===null?'':' ('.$l['price_change_pct'].'%)';
                    $available=$l['available']===null?'disponibilidad desconocida':($l['available']?'disponible':'agotado');
                    echo '<li>'.esc_html($l['source'].' · '.MarketSnapshot::STATES[$l['state']].' · '.MarketSnapshot::money($l['price_minor']).$change.' · '.$available.($l['seller']?' · '.$l['seller']:'')).' — '
                        .'<a href="'.esc_url($l['url']).'" target="_blank" rel="noopener noreferrer nofollow">'.esc_html($l['title']).'</a></li>';
                }
                echo '</ul></details>';
            }
            echo '</td></tr>';
        }
        echo '</tbody></table></div>';
        if ($d['blocked']!==[]) {
            echo '<h2>Fuentes no utilizadas</h2><ul>';
            foreach ($d['blocked'] as $b) { echo '<li><strong>'.esc_html($b['source']).'</strong>: '.esc_html($b['reason']).'</li>'; }
            echo '</ul>';
        }
        echo '</div>';
    }
}
