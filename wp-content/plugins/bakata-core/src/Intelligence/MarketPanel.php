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

    private const STATUS_TONES=['evaluable'=>'success','needs_costs'=>'warning','weak_evidence'=>'accent',
        'no_price'=>'muted','no_evidence'=>'muted','negative_margin'=>'error'];
    private const COMPETITION_TONES=['alta'=>'error','media'=>'warning','baja'=>'success','sin_evidencia'=>'muted'];

    /** Bounded display filters; never change publication totals or candidate ranking. */
    public static function filters(array $input): array
    {
        $query=$input['bk_q']??'';
        $query=is_string($query)&&strlen($query)<=480&&preg_match('//u',$query)===1&&preg_match('/[\\x00-\\x1f\\x7f]/',$query)===0?trim($query):'';
        $out=['bk_q'=>$query];
        foreach (['bk_market_status'=>MarketSnapshot::STATUS,'bk_competition'=>MarketSnapshot::COMPETITION,'bk_availability'=>['positive'=>'','zero'=>'','unknown'=>'']] as $key=>$allowed) {
            $value=$input[$key]??'';
            $out[$key]=is_string($value)&&isset($allowed[$value])?$value:'';
        }
        return $out;
    }
    public static function filterCandidates(array $candidates,array $input): array
    {
        $f=self::filters($input);
        return array_values(array_filter($candidates,static function(array $c) use ($f): bool {
            $stock=$c['dropi_status']==='fresh'?$c['dropi_stock']:null;
            $availability=$stock===null?'unknown':($stock===0?'zero':'positive');
            return ($f['bk_q']===''||mb_stripos($c['id'].' '.$c['name'].' '.($c['dropi_sku']??''),$f['bk_q'],0,'UTF-8')!==false)
                && ($f['bk_market_status']===''||$f['bk_market_status']===$c['status'])
                && ($f['bk_competition']===''||$f['bk_competition']===$c['competition'])
                && ($f['bk_availability']===''||$f['bk_availability']===$availability);
        }));
    }
    private static function filterForm(array $f): void
    {
        echo '<form class="bk-card bk-market-filters" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters">';
        echo '<label for="bk-market-query">Producto, ID o SKU<input id="bk-market-query" name="bk_q" maxlength="120" value="'.esc_attr($f['bk_q']).'"></label>';
        foreach (['bk_market_status'=>['Estado de evaluación',MarketSnapshot::STATUS],'bk_competition'=>['Competencia',MarketSnapshot::COMPETITION],'bk_availability'=>['Stock Dropi de captura vigente',['positive'=>'Positivo','zero'=>'Cero','unknown'=>'Desconocido o sin captura vigente']]] as $key=>[$label,$choices]) {
            echo '<label for="'.esc_attr($key).'">'.esc_html($label).'<select id="'.esc_attr($key).'" name="'.esc_attr($key).'"><option value="">Todos</option>';
            foreach ($choices as $value=>$text) echo '<option value="'.esc_attr($value).'"'.selected($f[$key],$value,false).'>'.esc_html($text).'</option>';
            echo '</select></label>';
        }
        echo '<div class="bk-product__actions">';
        submit_button('Filtrar candidatos','primary','bk_market_filter',false);
        echo ' <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Limpiar filtros</a></div></div></form>';
    }
    private static function searchLink(string $sku,string $page,string $label): string
    {
        if ($sku==='' || strlen($sku)>120) return '';
        return '<a href="'.esc_url(add_query_arg(['page'=>$page,'bk_q'=>$sku],admin_url('admin.php'))).'">'.esc_html($label).'</a>';
    }

    /** KPIs, distributions and price ranges for one published run. */
    private static function charts(array $d): void
    {
        $c=$d['candidates'];
        $priced=array_values(array_filter($c,static fn($x)=>$x['market']!==null));
        $withCosts=count(array_filter($c,static fn($x)=>$x['missing_inputs']===[]));
        $probable=array_sum(array_map(static fn($x)=>$x['matched']-$x['confirmed'],$c));
        $confirmed=array_sum(array_column($c,'confirmed'));
        echo AdminCharts::kpis([
            ['label'=>'Candidatos','value'=>(string)count($c),'hint'=>'Ejecución '.$d['run_id'],'tone'=>'primary'],
            ['label'=>'Con precio de mercado','value'=>(string)count($priced),'hint'=>'de '.count($c).' candidatos','tone'=>'success'],
            ['label'=>'Fuentes consultadas','value'=>(string)count($d['sources']),'hint'=>count($d['blocked']).' no utilizadas','tone'=>'accent'],
            ['label'=>'Coincidencias','value'=>(string)($probable+$confirmed),'hint'=>$confirmed.' confirmadas · '.$probable.' probables','tone'=>'warning'],
            ['label'=>'Con costos revisados','value'=>(string)$withCosts,'hint'=>$withCosts===0?'Margen y CPA desconocidos':'Margen calculable','tone'=>$withCosts===0?'error':'success'],
        ]);
        $status=[];
        foreach (MarketSnapshot::STATUS as $key=>$label) {
            $n=count(array_filter($c,static fn($x)=>$x['status']===$key));
            if ($n>0) { $status[]=['label'=>$label,'value'=>$n,'tone'=>self::STATUS_TONES[$key]]; }
        }
        $competition=[];
        foreach (MarketSnapshot::COMPETITION as $key=>$label) {
            $competition[]=['label'=>$label,'value'=>count(array_filter($c,static fn($x)=>$x['competition']===$key)),'tone'=>self::COMPETITION_TONES[$key]];
        }
        echo '<div class="bk-grid"><section class="bk-card">'.AdminCharts::bars('Estado de decisión por candidato',$status).'</section>'
            .'<section class="bk-card">'.AdminCharts::donut('Nivel de competencia observado',$competition,(string)count($c)).'</section></div>';
        usort($priced,static fn($a,$b)=>$b['matched']<=>$a['matched'] ?: strcmp($a['id'],$b['id']));
        echo '<section class="bk-card">'.AdminCharts::ranges('Rango de precios de mercado (candidatos con evidencia)',
            array_map(static fn($x)=>['label'=>$x['name'],'min'=>$x['market']['min'],'median'=>$x['market']['median'],'max'=>$x['market']['max']],
                array_slice($priced,0,15))).'</section>';
    }

    private static function acquisitionCharts(array $a): void
    {
        echo '<details class="bk-card bk-collapsible"><summary>Adquisición determinista · telemetría de fuentes</summary>'
            .'<p>Solo mercado estructurado y enriquecimiento JSON-LD. No incluye Dropi ni AgentCore. '
            .'Cobertura no verificada; costos y tokens del proveedor no medidos.</p>';
        echo AdminCharts::kpis([
            ['label'=>'Productos observados','value'=>(string)$a['unique_observed'],'hint'=>'Identidades únicas por fuente','tone'=>'primary'],
            ['label'=>'Primera observación','value'=>(string)$a['first_observed'],'hint'=>'No implica producto nuevo del proveedor','tone'=>'accent'],
            ['label'=>'Modificados','value'=>(string)$a['changed'],'hint'=>'Sin cambios: '.$a['unchanged'],'tone'=>'warning'],
            ['label'=>'Operaciones correctas','value'=>$a['ok'].' / '.$a['operations'],'hint'=>'Bloqueos: '.$a['blocked'].' · errores de estructura: '.$a['unparseable'],'tone'=>'success'],
            ['label'=>'Solicitudes lógicas','value'=>(string)$a['logical_gets'],'hint'=>'Intentos del transporte: '.($a['budgeted_opener_attempts']===null?'Desconocido':(string)$a['budgeted_opener_attempts']),'tone'=>'accent'],
            ['label'=>'Duración medida','value'=>number_format($a['elapsed_ms']/1000,2,',','.').' s','hint'=>'Invocaciones al modelo en este flujo: 0','tone'=>'muted'],
        ]);
        echo '</details>';
    }

    public static function render(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) { wp_die('Acceso no autorizado.','',['response'=>403]); }
        $lead='Precios públicos observados en fuentes permitidas. Las coincidencias probables no son equivalencias confirmadas; '
            .'margen, CPA y ROAS solo aparecen con costos revisados. No autoriza compras, publicación ni gasto.';
        echo '<div class="wrap bk-intel">';
        if (!MarketPublishedView::enabled()) {
            echo AdminCharts::header('Competencia y precios',$lead,AdminCharts::badge('Automático no habilitado','muted'));
            echo AdminCharts::emptyState('Publicación privada no habilitada','La publicación de mercado no está habilitada en esta instalación. No se muestran comparables simulados.');
            echo '<p>Para consultar candidatos reales, abre el <a href="'.esc_url(admin_url('admin.php?page=bakata-funnel')).'">embudo de inteligencia</a>.</p></div>'; return;
        }
        $p=MarketPublishedView::read();
        $labels=['fresh'=>'Publicación disponible','missing'=>'Sin publicación','stale'=>'Publicación vencida (más de 8 días)','invalid'=>'Publicación inválida'];
        $tones=['fresh'=>'success','missing'=>'muted','stale'=>'warning','invalid'=>'error'];
        echo AdminCharts::header('Competencia y precios',$lead,AdminCharts::badge($labels[$p['status']],$tones[$p['status']]));
        echo '<p role="status"><strong>'.esc_html($labels[$p['status']]).'</strong>';
        if ($p['published_at']!==null) { echo ' · Publicado UTC: '.esc_html(gmdate('Y-m-d H:i',$p['published_at'])); }
        echo '</p>';
        $d=$p['data'];
        if ($d===null) { echo AdminCharts::emptyState('Sin datos de mercado publicados','No hay una publicación de mercado disponible para mostrar.').'</div>'; return; }
        echo '<p class="bk-muted">Indicadores de toda la ejecución publicada; los filtros solo modifican la lista de candidatos.</p>';
        self::charts($d);
        $f=self::filters(wp_unslash($_GET));
        $rows=self::filterCandidates($d['candidates'],$f);
        self::filterForm($f);
        echo '<p role="status">Mostrando '.esc_html((string)count($rows)).' de '.esc_html((string)count($d['candidates'])).' candidatos de esta ejecución.</p>';
        echo '<h2>Candidatos</h2><div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Candidatos</caption><thead><tr>';
        foreach (['Candidato','Estado','Precio de mercado (mín · mediana · máx)','Competencia','Dropi (precio base reportado · stock · múltiplo de mercado)','Precio mínimo viable','Margen a mediana','CPA máx.','ROAS equilibrio','Evidencia'] as $h) {
            echo '<th scope="col">'.esc_html($h).'</th>';
        }
        echo '</tr></thead><tbody>';
        $evidence=array_values(array_filter($rows,static fn($x)=>$x['matched']>0));
        $without=array_values(array_filter($rows,static fn($x)=>$x['matched']===0));
        if ($evidence===[]) { echo '<tr><td colspan="10">Ningún candidato con coincidencias para estos filtros.</td></tr>'; }
        foreach ($evidence as $c) {
            $m=$c['market'];
            echo '<tr><th scope="row">'.esc_html($c['id'].' · '.$c['name']).'</th>';
            echo '<td>'.AdminCharts::badge(MarketSnapshot::STATUS[$c['status']],self::STATUS_TONES[$c['status']]).'</td>';
            echo self::cell($m===null?'Desconocido':MarketSnapshot::money($m['min']).' · '.MarketSnapshot::money($m['median']).' · '.MarketSnapshot::money($m['max']).' (n='.$m['n'].')');
            echo '<td>'.AdminCharts::badge(MarketSnapshot::COMPETITION[$c['competition']],self::COMPETITION_TONES[$c['competition']])
                .'<br>'.esc_html($c['matched'].' listados · '.$c['sources_with_match'].' fuentes').'</td>';
            $dropiSummary=$c['dropi_status']!=='fresh'?MarketSnapshot::DROPI[$c['dropi_status']]:
                MarketSnapshot::money($c['dropi_base_price_minor']).' · stock '.($c['dropi_stock']===null?'desconocido':(string)$c['dropi_stock'])
                .' · '.($c['market_to_base_ratio']===null?'múltiplo desconocido':str_replace('.',',',$c['market_to_base_ratio']).'x')
                .' (precio base no es costo revisado)';
            echo '<td><strong>'.esc_html($dropiSummary).'</strong>';
            if ($c['dropi_capture_at']!==null) {
                echo '<details><summary>Ver evidencia de captura del proveedor</summary><p>Captura UTC: '
                    .esc_html($c['dropi_capture_at']).' · SKU: '.esc_html($c['dropi_sku']??'desconocido')
                    .' · tipo: '.esc_html($c['dropi_type']??'desconocido')
                    .' · stock reportado: '.esc_html($c['dropi_stock_reported']===null?'desconocido':(string)$c['dropi_stock_reported']).'</p>';
                if ($c['dropi_approval_ref']!==null) {
                    echo '<p>Referencia de aprobación: <code>'.esc_html($c['dropi_approval_ref']).'</code></p>';
                }
                if ($c['dropi_capture_sha256']!==null) {
                    echo '<p>SHA-256 de página: <code>'.esc_html($c['dropi_capture_sha256']).'</code></p>';
                }
                echo '</details>';
            }
            echo '</td>';
            echo self::cell(MarketSnapshot::money($c['min_viable_price_minor']));
            echo self::cell($c['margin_pct']===null?'Desconocido':str_replace('.',',',$c['margin_pct']).'%');
            echo self::cell(MarketSnapshot::money($c['max_cpa_minor']));
            echo self::cell($c['breakeven_roas']===null?'Desconocido':str_replace('.',',',$c['breakeven_roas']).'x');
            echo '<td>';
            $sku=$c['dropi_sku']??'';
            if ($sku!=='') {
                echo '<p class="bk-market-search-links">'.self::searchLink($sku,'bakata-visible-catalog','Buscar en catálogo').' · '.self::searchLink($sku,'bakata-alert-dashboard','Buscar alertas').'</p><p class="bk-muted">Búsqueda por SKU; no acredita identidad ni equivalencia.</p>';
            }
            $inputs=['supplier_cost_minor'=>'costo de proveedor revisado','shipping_minor'=>'costo de envío'];
            if ($c['missing_inputs']!==[]) {
                echo '<p>'.AdminCharts::badge('Falta: '.implode(' y ',array_map(static fn($k)=>$inputs[$k]??$k,$c['missing_inputs'])),'warning').'</p>';
            }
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
        if ($without!==[]) {
            echo '<details class="bk-card bk-collapsible"><summary>Candidatos sin evidencia de mercado ('.esc_html((string)count($without)).')</summary>'
                .'<p class="bk-muted">Ninguna fuente permitida publica un producto equivalente. No fijar precio a ciegas.</p><ul class="bk-columns">';
            foreach ($without as $c) {
                echo '<li><strong>'.esc_html($c['id']).'</strong> · '.esc_html($c['name']).' '
                    .AdminCharts::badge(MarketSnapshot::DROPI[$c['dropi_status']],$c['dropi_status']==='fresh'?'success':'muted').'</li>';
            }
            echo '</ul></details>';
        }
        echo '<details class="bk-card bk-collapsible"><summary>Procedencia de la publicación</summary><p>Ejecución '.esc_html((string)$d['run_id']).' · '.esc_html($d['generated_at']).' · Fuentes: '.esc_html(implode(', ',$d['sources'])).'</p></details>';
        if (isset($d['acquisition'])) self::acquisitionCharts($d['acquisition']);
        if ($d['blocked']!==[]) {
            echo '<details class="bk-card bk-collapsible"><summary>Fuentes no utilizadas ('.esc_html((string)count($d['blocked'])).')</summary><ul class="bk-sources">';
            foreach ($d['blocked'] as $b) {
                echo '<li>'.AdminCharts::badge($b['source'],'error').' <span>'.esc_html($b['reason']).'</span></li>';
            }
            echo '</ul></details>';
        }
        echo '</div>';
    }
}
