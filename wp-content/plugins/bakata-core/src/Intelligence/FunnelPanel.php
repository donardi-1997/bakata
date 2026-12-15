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
    /** Local observations are evidence for review, never synthetic fixtures or approval. */
    public static function observedCandidate(array $row,int $now,bool $marketEvidence=false,bool $shippingReviewed=false,bool $acquisitionCostReviewed=false): array
    {
        if (isset($row['digest'])&&!hash_equals($row['digest'],hash('sha256',$row['payload']))) throw new \RuntimeException('Observation digest');
        $v=json_decode($row['payload'],true,12,JSON_THROW_ON_ERROR);
        $at=new \DateTimeImmutable($row['observed_at']);
        $identity=hash('sha256',json_encode([$v['store'],$v['external_id']],JSON_THROW_ON_ERROR));
        if (!hash_equals($identity,$row['identity'])) throw new \RuntimeException('Observation identity');
        $flags=['currency-unverified','variant-unresolved'];
        if (!$acquisitionCostReviewed) $flags[]='acquisition-cost-unknown';
        if (!$marketEvidence) $flags[]='market-evidence-missing';
        if (!$shippingReviewed) $flags[]='shipping-cost-unknown';
        $status='review';
        if ($at->getTimestamp()>$now) { $flags[]='future-observation';$status='blocked'; }
        elseif ($now-$at->getTimestamp()>86400) { $flags[]='stale-observation';$status='blocked'; }
        if ($v['display_stock']===null||$v['display_stock']<0) { $flags[]='stock-unknown';$status='blocked'; }
        elseif ($v['display_stock']===0) { $flags[]='stock-reported-zero';$status='blocked'; }
        if ($v['display_price']===null) { $flags[]='display-price-unknown';$status='blocked'; }
        if ($v['category']==='') $flags[]='category-missing';
        return ['candidate_id'=>'observed:dropify:'.$identity,'identity'=>$identity,'mode'=>'observed-visible',
            'external_id'=>$v['external_id'],'title'=>$v['title'],'sku'=>$v['sku'],'store'=>$v['store'],
            'warehouse'=>$v['warehouse'],'category'=>$v['category'],'observed_at'=>$row['observed_at'],
            'payload_sha256'=>hash('sha256',$row['payload']),'status'=>$status,'flags'=>$flags,
            'display_price'=>$v['display_price'],'suggested_price'=>$v['suggested_price'],'stock'=>$v['display_stock'],
            'currency'=>null,'acquisition_cost_minor'=>null,'commercial_authorized'=>false];
    }
    /** Shared human-readable labels for observed candidate blockers. */
    public static function observedFlagLabels(): array
    {
        return ['currency-unverified'=>'Moneda sin verificar','acquisition-cost-unknown'=>'Costo de adquisición pendiente','variant-unresolved'=>'Variantes sin resolver','market-evidence-missing'=>'Mercado sin evidencia','shipping-cost-unknown'=>'Costo de envío pendiente','future-observation'=>'Fecha futura','stale-observation'=>'Observación mayor a 24 h','stock-unknown'=>'Stock desconocido','stock-reported-zero'=>'Stock reportado cero','display-price-unknown'=>'Precio desconocido','category-missing'=>'Categoría pendiente'];
    }
    public static function observedFilters(): array
    {
        $f=[];
        foreach (['bk_q','bk_category','bk_warehouse','bk_status','bk_stock','bk_sort','bk_reason'] as $k) {
            $v=isset($_GET[$k])&&is_string($_GET[$k])?sanitize_text_field(wp_unslash($_GET[$k])):'';
            $f[$k]=strlen($v)<=480?$v:'';
        }
        if (!in_array($f['bk_status'],['review','blocked'],true)) $f['bk_status']='';
        if (!in_array($f['bk_stock'],['positive','zero','unknown'],true)) $f['bk_stock']='';
        $f['bk_reason']=VisibleCatalogPanel::retentionReason($f['bk_reason']);
        if (!isset(self::OBSERVED_SORTS[$f['bk_sort']])) $f['bk_sort']='recent';
        return $f;
    }
    public static function observedPageNumber(): int
    {
        return isset($_GET['bk_observed_page'])&&is_string($_GET['bk_observed_page'])?max(1,min(5000,(int)$_GET['bk_observed_page'])):1;
    }
    public static function returnUrl(): string
    {
        return add_query_arg(array_merge(self::observedFilters(),['page'=>self::SLUG,'bk_observed_page'=>self::observedPageNumber()]),admin_url('admin.php'));
    }
    public static function researchPresentation(?array $request,?array $attempt,bool $available=true): array
    {
        if (!$available) return ['label'=>'Estado no disponible','tone'=>'muted'];
        if ($request===null) return ['label'=>'Sin solicitud','tone'=>'muted'];
        if ($attempt===null) return ['label'=>'Solicitud registrada · no enviada','tone'=>'primary'];
        return match($attempt['state']) {
            'reserved'=>['label'=>'Intento reservado · sin confirmar','tone'=>'warning'],
            'completed'=>['label'=>'Búsqueda finalizada · por revisar','tone'=>'primary'],
            'uncertain'=>['label'=>'Resultado incierto','tone'=>'error'],
            default=>['label'=>'Estado no disponible','tone'=>'muted'],
        };
    }
    private const OBSERVED_SORTS=['recent'=>'Más recientes','price_low'=>'Precio: menor a mayor','price_high'=>'Precio: mayor a menor','stock'=>'Mayor stock','stock_low'=>'Menor stock','spread'=>'Mayor diferencia de precios','price_change'=>'Mayor cambio de precio','stock_change'=>'Mayor cambio de stock'];
    private const RETENTION_LABELS=['stale'=>'Observación mayor a 24 horas','stock_zero'=>'Stock reportado en cero','stock_unknown'=>'Stock desconocido o inválido','price_missing'=>'Precio visible ausente','future'=>'Observación con fecha futura'];
    private static function observedFilterForm(array $f): void
    {
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters">';
        foreach (['bk_q'=>'Producto, ID o SKU','bk_category'=>'Categoría exacta','bk_warehouse'=>'Bodega exacta'] as $k=>$label) {
            echo '<label for="'.esc_attr($k).'">'.esc_html($label).'<input id="'.esc_attr($k).'" name="'.esc_attr($k).'" maxlength="120" value="'.esc_attr($f[$k]).'"></label>';
        }
        $choices=['bk_status'=>[''=>'Todos','review'=>'Por investigar','blocked'=>'Retener'],'bk_stock'=>[''=>'Todo el stock','positive'=>'Con stock','zero'=>'Sin stock','unknown'=>'Desconocido'],'bk_sort'=>self::OBSERVED_SORTS,'bk_reason'=>[''=>'Todos los motivos']+self::RETENTION_LABELS];
        foreach (['bk_status'=>'Estado','bk_stock'=>'Disponibilidad','bk_sort'=>'Orden','bk_reason'=>'Motivo de retención'] as $k=>$label) {
            echo '<label for="'.esc_attr($k).'">'.esc_html($label).'<select id="'.esc_attr($k).'" name="'.esc_attr($k).'">';
            foreach ($choices[$k] as $value=>$text) echo '<option value="'.esc_attr($value).'"'.selected($f[$k],$value,false).'>'.esc_html($text).'</option>';
            echo '</select></label>';
        }
        echo '<div class="bk-product__actions">';
        submit_button('Aplicar filtros','primary','bk_filter',false);
        echo ' <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Limpiar</a></div></div></form>';
    }
    private static function renderObservedOverview(int $now): void
    {
        $summary=null;$summaryFailed=false;
        try { $summary=VisibleCatalogPanel::observedOverview($now); } catch (\Throwable) { $summaryFailed=true; }
        echo '<section class="bk-card" id="bk-observed-overview"><details class="bk-dossier-disclosure"'.(($summaryFailed||$summary===null)?' open':'').'><summary><h3>Resumen del embudo observado</h3></summary><p>Última observación por identidad · catálogo completo, sin los filtros de esta página.</p>';
        try {
            if ($summaryFailed) { echo '<p role="status">Resumen comercial no disponible.</p>'; return; }
            if ($summary===null) { echo '<p role="status">Resumen comercial sin evidencia.</p>'; return; }
            echo AdminCharts::kpis([
                ['label'=>'Identidades evaluadas','value'=>(string)$summary['products'],'hint'=>'Catálogo local'],
                ['label'=>'Por investigar','value'=>(string)$summary['review'],'hint'=>'Filtro inicial','tone'=>'primary'],
                ['label'=>'Retenidos','value'=>(string)$summary['retained'],'hint'=>'No son descartes definitivos','tone'=>'warning'],
            ]);
            echo '<h4>Motivos de retención</h4><p class="bk-muted">Los motivos se solapan; no se suman como productos distintos. Abrir una cola sustituye los filtros actuales y consulta todo el catálogo local.</p>';
            $queues=[];
            foreach (self::RETENTION_LABELS as $key=>$label) {
                $queues[]=['label'=>$label,'value'=>(string)$summary['reasons'][$key],'hint'=>'Consultar identidades retenidas','tone'=>'warning',
                    'url'=>add_query_arg(['page'=>self::SLUG,'bk_status'=>'blocked','bk_reason'=>$key],admin_url('admin.php'))];
            }
            echo AdminCharts::queueLinks('Colas por motivo de retención',$queues);
            echo '<h4>Investigación de mercado</h4>';
            if ($summary['research']===null) echo '<p role="status">Registro de investigación sin evidencia completa.</p>';
            else {
                echo '<ul>';
                foreach (['requested'=>'Identidades con solicitud registrada','completed'=>'Búsquedas finalizadas · por revisar','reserved'=>'Intentos reservados','uncertain'=>'Resultados inciertos','manual'=>'Identidades con evidencia manual vigente'] as $key=>$label)
                    echo '<li>'.esc_html($label).': <strong>'.esc_html((string)$summary['research'][$key]).'</strong></li>';
                echo '</ul>';
            }
            echo '<p class="bk-muted">Consulta UTC: '.esc_html($summary['captured_at']).'. Los estados de investigación pueden solaparse. No acreditan equivalencia, costos, rentabilidad ni autorización comercial.</p>';
        } catch (\Throwable) { echo '<p role="status">Resumen comercial no disponible.</p>'; }
        finally { echo '</details></section>'; }
    }

    /** Read-only observed ranking publication; never a coverage or sale claim. */
    /** Observed commercial funnel publication; candidates only, never a sale. */
    private static function renderCommercialFunnel(int $now): void
    {
        $enabled=CommercialFunnelPublishedView::enabled();
        $read=['status'=>'invalid'];
        if ($enabled) { try { $read=CommercialFunnelPublishedView::read(); } catch (\Throwable) { $read=['status'=>'invalid']; } }
        $status=$read['status']??'invalid';
        echo '<section class="bk-card" id="bk-commercial-funnel"><details class="bk-dossier-disclosure"'.((!$enabled||$status!=='fresh')?' open':'').'><summary><h3>Embudo comercial observado</h3></summary>';
        if (!$enabled) {
            echo AdminCharts::emptyState('Publicación automática no habilitada','Esta publicación automática no está habilitada en esta instalación. El catálogo observado de esta página sigue disponible.').'</details></section>';
            return;
        }
        if ($status!=='fresh') {
            echo '<p role="status">Sin publicación fresca del embudo ('.esc_html($status).').</p></details></section>';
            return;
        }
        $data=$read['data'];
        echo '<p class="bk-muted">Captura: '.esc_html(gmdate('Y-m-d H:i:s',$data['as_of'])).' UTC · Candidatos comerciales, no productos aprobados.</p>';
        echo AdminCharts::kpis([
            ['label'=>'Identidades','value'=>number_format($data['quality']['identities'],0,',','.'),'hint'=>'Catálogo observado','tone'=>'primary'],
            ['label'=>'Listos para selección','value'=>number_format($data['selection_ready'],0,',','.'),'hint'=>'Bandas prioritarias o de validación','tone'=>'accent'],
            ['label'=>'Bloqueados','value'=>number_format($data['policy']['counts']['states']['blocked'],0,',','.'),'hint'=>'Requisito excluyente','tone'=>'error'],
            ['label'=>'Prioritarios','value'=>number_format($data['policy']['counts']['bands']['priority-candidate'],0,',','.'),'hint'=>'Banda 85-100','tone'=>'success'],
        ]);
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Embudo comercial observado</caption><thead><tr><th scope="col">Producto</th><th scope="col">Estado</th><th scope="col">Banda</th><th scope="col">Total</th><th scope="col">Margen bps</th><th scope="col">CPA máx</th><th scope="col">Equilibrio</th><th scope="col">Bloqueos</th></tr></thead><tbody>';
        foreach ($data['candidates'] as $candidate) {
            echo '<tr><td>'.esc_html($candidate['title']).'<br><span class="bk-muted">'.esc_html($candidate['product_ref']).'</span></td>'
                .'<td>'.esc_html($candidate['policy_state']).'</td>'
                .'<td>'.esc_html($candidate['policy_band']??'Sin clasificar').'</td>'
                .'<td>'.esc_html($candidate['policy_total']===null?'-':(string)$candidate['policy_total']).'</td>'
                .'<td>'.esc_html($candidate['margin_bps']===null?'-':(string)$candidate['margin_bps']).'</td>'
                .'<td>'.esc_html($candidate['max_cpa_minor']===null?'-':self::money($candidate['max_cpa_minor'])).'</td>'
                .'<td>'.esc_html($candidate['break_even_price_minor']===null?'-':self::money($candidate['break_even_price_minor'])).'</td>'
                .'<td>'.esc_html(implode(', ',array_slice($candidate['blockers'],0,3))).'</td></tr>';
        }
        echo '</tbody></table></div></details></section>';
    }

    private static function renderRecommendationPolicy(int $now): void
    {
        $enabled=RecommendationPolicyPublishedView::enabled();
        $read=['status'=>'invalid'];
        if ($enabled) { try { $read=RecommendationPolicyPublishedView::read(); } catch (\Throwable) { $read=['status'=>'invalid']; } }
        $status=$read['status']??'invalid';
        echo '<section class="bk-card" id="bk-recommendation-policy"><details class="bk-dossier-disclosure"'.((!$enabled||$status!=='fresh')?' open':'').'><summary><h3>Política de recomendación comercial</h3></summary>';
        if (!$enabled) {
            echo AdminCharts::emptyState('Publicación automática no habilitada','Esta publicación automática no está habilitada en esta instalación. El catálogo observado de esta página sigue disponible.').'</details></section>';
            return;
        }
        if ($status!=='fresh') {
            echo '<p role="status">Sin informe de candidatos frescos ('.esc_html($status).').</p></details></section>';
            return;
        }
        $data=$read['data'];
        $bands=$data['counts']['bands'];
        $states=$data['counts']['states'];
        echo '<p class="bk-muted">Política '.esc_html($data['policy_version']).' · '.esc_html(substr($data['policy_sha256'],0,12)).' · '.esc_html(gmdate('Y-m-d H:i:s',$data['as_of'])).' UTC · Candidatos comerciales, no recomendaciones autorizadas.</p>';
        echo AdminCharts::kpis([
            ['label'=>'Candidatos','value'=>number_format(count($data['candidates']),0,',','.'),'hint'=>'Máximo 20','tone'=>'primary'],
            ['label'=>'Prioritarios','value'=>number_format($bands['priority-candidate'],0,',','.'),'hint'=>'Banda 85-100','tone'=>'accent'],
            ['label'=>'Para validación','value'=>number_format($bands['validation-candidate'],0,',','.'),'hint'=>'Banda 70-84'],
            ['label'=>'Bloqueados','value'=>number_format($states['blocked'],0,',','.'),'hint'=>'Requisito excluyente','tone'=>'error'],
        ]);
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Política de recomendación comercial</caption><thead><tr><th scope="col">Producto</th><th scope="col">Estado</th><th scope="col">Banda</th><th scope="col">Total</th><th scope="col">Bloqueos</th></tr></thead><tbody>';
        foreach ($data['candidates'] as $candidate) {
            echo '<tr><td>'.esc_html($candidate['product_ref']).'</td><td>'.esc_html($candidate['state']).'</td>'
                .'<td>'.esc_html($candidate['band']??'Sin clasificar').'</td>'
                .'<td>'.esc_html($candidate['total']===null?'-':(string)$candidate['total']).'</td>'
                .'<td>'.esc_html(implode(', ',array_slice($candidate['blockers'],0,3))).'</td></tr>';
        }
        echo '</tbody></table></div></details></section>';
    }

    private static function renderObservedRanking(int $now): void
    {
        $enabled=ObservedFunnelPublishedView::enabled();
        $read=['status'=>'invalid'];
        if ($enabled) { try { $read=ObservedFunnelPublishedView::read(); } catch (\Throwable) { $read=['status'=>'invalid']; } }
        $status=$read['status']??'invalid';
        echo '<section class="bk-card" id="bk-observed-ranking"><details class="bk-dossier-disclosure"'.((!$enabled||$status!=='fresh')?' open':'').'><summary><h3>Ranking observado</h3></summary>';
        if (!$enabled) {
            echo AdminCharts::emptyState('Publicación automática no habilitada','Esta publicación automática no está habilitada en esta instalación. El catálogo observado de esta página sigue disponible.').'</details></section>';
            return;
        }
        if ($status!=='fresh') {
            echo '<p role="status">Sin publicación observada fresca ('.esc_html($status).').</p></details></section>';
            return;
        }
        $data=$read['data'];
        echo '<p class="bk-muted">Captura: '.esc_html(gmdate('Y-m-d H:i:s',$data['as_of'])).' UTC · Cobertura no certificada · Sin autorización comercial.</p>';
        echo AdminCharts::kpis([
            ['label'=>'Evaluados','value'=>number_format($data['evaluated'],0,',','.'),'hint'=>'Máximo 60 por página','tone'=>'primary'],
            ['label'=>'Seleccionados','value'=>number_format(count($data['shortlist']),0,',','.'),'hint'=>'Presupuesto de investigación'],
            ['label'=>'En revisión','value'=>number_format($data['counts']['review'],0,',','.'),'hint'=>'Requieren datos o decisión','tone'=>'warning'],
            ['label'=>'Bloqueados','value'=>number_format($data['counts']['blocked'],0,',','.'),'hint'=>'Evidencia inválida o vencida','tone'=>'error'],
        ]);
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Ranking observado</caption><thead><tr><th scope="col">#</th><th scope="col">Producto</th><th scope="col">Estado</th><th scope="col">Stock reportado</th><th scope="col">Razones</th></tr></thead><tbody>';
        foreach ($data['ranking'] as $row) {
            echo '<tr><td>'.esc_html((string)$row['position']).'</td><td>'.esc_html($row['candidate_id']).'</td>'
                .'<td>'.esc_html($row['state']).'</td><td>'.esc_html($row['stock_reported']===null?'Desconocido':(string)$row['stock_reported']).'</td>'
                .'<td>'.esc_html(implode(', ',$row['reasons'])).'</td></tr>';
        }
        echo '</tbody></table></div></details></section>';
    }

    private static function renderObserved(): void
    {
        global $wpdb;
        $page=self::observedPageNumber();
        echo '<section class="bk-card"><h2>Fase 1 · Candidatos reales observados</h2><p>Entrada del catálogo local, independiente de la publicación sintética. No acredita cobertura global, demanda, costo, moneda, variantes ni autorización comercial.</p><p><a class="button" href="'.esc_url(add_query_arg(array_merge(VisibleCatalogPanel::sharedFilters(self::observedFilters()),['page'=>VisibleCatalogPanel::SLUG]),admin_url('admin.php'))).'">Abrir catálogo y filtros</a></p>';
        $prior=$wpdb->suppress_errors(true);
        try {
            $filters=self::observedFilters();
            $now=time();
            self::renderObservedOverview($now);
            self::renderObservedRanking($now);
            self::renderRecommendationPolicy($now);
            self::renderCommercialFunnel($now);
            $result=VisibleCatalogPanel::observedSearch($filters,$page,$now);
            $page=$result['page'];$pages=$result['pages'];
            $rows=[];
            foreach ($result['rows'] as $r) {
                $market=false;$shipping=false;$acquisition=false;
                try { $market=ObservedMarketEvidence::entries($r['identity'])!==[]; } catch (\Throwable) {}
                try {
                    $cost=ObservedCostReview::current($r['identity'],$now);
                    if ($cost['status']==='recorded') {
                        $shipping=($cost['review']['inputs']['shipping_minor']['value']??null)!==null;
                        $acquisition=($cost['review']['inputs']['supplier_cost_minor']['value']??null)!==null;
                    }
                } catch (\Throwable) {}
                $rows[]=self::observedCandidate($r,$now,$market,$shipping,$acquisition);
            }
            self::observedFilterForm($filters);
            echo '<p><strong>Candidatos encontrados: '.esc_html((string)$result['total']).'</strong> · 20 por página</p>';
            $review=count(array_filter($rows,static fn($r)=>$r['status']==='review'));
            echo AdminCharts::kpis([
                ['label'=>'Coincidencias con filtros','value'=>(string)$result['total'],'hint'=>'Total del resultado local'],
                ['label'=>'Por investigar','value'=>(string)$review,'hint'=>'Solo esta página','tone'=>'primary'],
                ['label'=>'Retener','value'=>(string)(count($rows)-$review),'hint'=>'Solo esta página','tone'=>'warning'],
            ]);
            $requests=[];$attempts=[];$available=true;
            try {
                $requests=ObservedResearchRequest::pageRequests($rows);
                $attempts=ObservedResearchAttempt::pageAttempts(array_column($requests,'request_id'));
            } catch (\Throwable) { $available=false; }
            $presentations=[];$counts=[];
            foreach ($rows as $r) {
                $request=$requests[$r['identity']]??null;
                $state=self::researchPresentation($request,$request===null?null:($attempts[$request['request_id']]??null),$available);
                $presentations[$r['identity']]=$state;
                $counts[$state['label']]=($counts[$state['label']]??0)+1;
            }
            $base=array_merge($filters,['page'=>self::SLUG,'bk_observed_page'=>1]);
            echo '<nav class="bk-detail-nav" aria-label="Colas de candidatos">';
            foreach ([''=>'Todos','review'=>'Por investigar','blocked'=>'Retener'] as $key=>$label) {
                echo '<a'.($filters['bk_status']===$key?' aria-current="page"':'').' href="'.esc_url(add_query_arg(array_merge($base,['bk_status'=>$key,'bk_reason'=>$key==='blocked'?$filters['bk_reason']:'']),admin_url('admin.php'))).'">'.esc_html($label).'</a>';
            }
            echo '</nav><p class="bk-muted">Investigación vinculada a la observación actual · solo esta página. Un intento finalizado no valida mercado ni autoriza ventas.</p>';
            if (!$available) echo '<p role="status">No se pudo confirmar el estado de investigación.</p>';
            elseif ($counts) {
                echo '<div class="bk-funnel-research-summary">';
                foreach ($counts as $label=>$count) echo '<span>'.esc_html($label).': <strong>'.esc_html((string)$count).'</strong></span>';
                echo '</div>';
            }
            ObservedResearchRequest::renderBatchReceipt();
            $selectable=$available?array_filter($rows,static fn($r)=>$r['status']==='review'&&!isset($requests[$r['identity']])):[];
            $batchOpen=$selectable!==[];
            if ($batchOpen) {
                echo '<form id="bk-research-batch" method="post" action="'.esc_url(add_query_arg(array_merge($filters,['bk_observed_page'=>$page]),admin_url('admin-post.php'))).'">';
                echo '<input type="hidden" name="action" value="'.esc_attr(ObservedResearchRequest::BATCH_ACTION).'">';wp_nonce_field(ObservedResearchRequest::BATCH_ACTION);
                echo '<p>Selecciona hasta 20 observaciones elegibles de esta página sin solicitud registrada. El lote solo registra intenciones locales; no ejecuta búsquedas.</p>';
            }
            $labels=self::observedFlagLabels();
            echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Fase 1 · Candidatos reales observados</caption><thead><tr>'.($batchOpen?'<th scope="col">Seleccionar</th>':'').'<th scope="col">Producto / SKU</th><th scope="col">Precio mostrado / sugerido</th><th scope="col">Stock</th><th scope="col">Estado</th><th scope="col">Evidencia pendiente</th><th scope="col">Investigación</th></tr></thead><tbody>';
            foreach ($rows as $r) {
                $number=static fn($n)=>$n===null?'Desconocido':number_format($n,0,',','.');
                echo '<tr>';
                if ($batchOpen) {
                    echo '<td>';
                    if ($r['status']==='review'&&!isset($requests[$r['identity']])) {
                        $token=$r['identity'].'|'.$r['observed_at'].'|'.$r['payload_sha256'];
                        echo '<input type="checkbox" name="bk_selection[]" value="'.esc_attr($token).'" aria-label="'.esc_attr('Seleccionar '.$r['title'].' · '.$r['sku']).'">';
                    } else echo '—';
                    echo '</td>';
                }
                echo '<td><strong>'.esc_html($r['title']).'</strong><br>'.esc_html($r['external_id'].' / '.$r['sku']).'<br>'.esc_html($r['store'].' / '.$r['warehouse']).'</td><td>'.esc_html($number($r['display_price']).' / '.$number($r['suggested_price'])).'</td><td>'.esc_html($number($r['stock'])).'</td><td>'.AdminCharts::badge($r['status']==='review'?'Por investigar':'Retener',$r['status']==='review'?'primary':'warning').'</td><td><details><summary>Ver motivos y observación</summary><ul>';
                foreach ($r['flags'] as $flag) echo '<li>'.esc_html($labels[$flag]).'</li>';
                echo '</ul><p>UTC: '.esc_html($r['observed_at']).'<br>SHA-256: <code>'.esc_html($r['payload_sha256']).'</code></p><a href="'.esc_url(add_query_arg(['page'=>VisibleCatalogPanel::SLUG,'bk_history'=>$r['identity']],admin_url('admin.php'))).'">Historial de origen</a></details></td><td>'.AdminCharts::badge($presentations[$r['identity']]['label'],$presentations[$r['identity']]['tone']).'<p><a class="button" href="'.esc_url(add_query_arg(array_merge($filters,['bk_observed_page'=>$page]),ObservedMarketEvidence::url($r['identity']))).'">Abrir expediente</a></p></td></tr>';
            }
            if (!$rows) echo '<tr><td colspan="6">Sin candidatos observados en esta página.</td></tr>';
            echo '</tbody></table></div>';
            if ($batchOpen) { submit_button('Registrar solicitudes seleccionadas','primary','bk_research_batch_submit',false);echo '</form>'; }
            $total=$result['total'];
            echo '<p class="bk-muted">'.esc_html($total===0?'Mostrando 0 de 0 candidatos':'Mostrando '.number_format(($page-1)*20+1,0,',','.').'–'.number_format(min($total,$page*20),0,',','.').' de '.number_format($total,0,',','.').' candidatos').'</p>';
            echo '<p>';
            foreach (['Primera'=>$page>1?1:null,'Anterior'=>$page>1?$page-1:null,'Siguiente'=>$page<$pages?$page+1:null,'Última'=>$page<$pages?$pages:null] as $label=>$n)
                if ($n!==null) echo '<a class="button" href="'.esc_url(add_query_arg(array_merge($filters,['page'=>self::SLUG,'bk_observed_page'=>$n]),admin_url('admin.php'))).'">'.esc_html($label).'</a> ';
            echo 'Página '.esc_html((string)$page).' de '.esc_html((string)$pages).'</p>';
        } catch (\Throwable) { echo '<p role="status">Catálogo observado no disponible.</p>'; }
        finally { $wpdb->suppress_errors($prior);echo '</section>'; }
    }
    public static function render(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) { wp_die('Acceso no autorizado.','',['response'=>403]); return; }
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Embudo de inteligencia','Candidatos reales e investigación de evidencia. La publicación sintética es independiente. No autoriza venta ni inversión.');
        if (isset($_GET['bk_research'])) { ObservedMarketEvidence::render(); echo '</div>'; return; }
        self::renderObserved();
        echo '<h2>Publicación sintética (independiente)</h2>';
        if (!FunnelPublishedView::enabled()) { echo AdminCharts::emptyState('Publicación sintética no configurada','La publicación privada no está habilitada en esta instalación.').'</div>'; return; }
        $view=FunnelPublishedView::read();
        if ($view['data']===null) {
            $labels=['missing'=>'Sin publicación disponible','stale'=>'Publicación vencida','invalid'=>'Publicación inválida'];
            echo AdminCharts::emptyState($labels[$view['status']] ?? 'Sin publicación disponible','No hay una publicación sintética disponible para mostrar.').'</div>'; return;
        }
        $d=$view['data'];
        echo '<p>Observación UTC: '.esc_html(gmdate('Y-m-d H:i:s',$d['as_of'])).' · Publicación UTC: '.esc_html(gmdate('Y-m-d H:i:s',$d['published_at'])).'</p>';
        echo '<p>Evaluados: '.esc_html((string)$d['scanned']).' · Cupo de investigación: '.esc_html((string)$d['budget']).' · Cobertura global no verificada. '.($d['truncated']?'Lote truncado.':'').'</p>';
        echo '<p>SHA-256 del reporte: <code>'.esc_html($d['report_digest']).'</code>. Los hashes identifican las proyecciones locales; no autentican la fuente ni al revisor.</p>';
        $labels=['blocked'=>'Bloqueados','review'=>'Revisión','excluded'=>'Excluidos','watch'=>'En seguimiento','shortlisted'=>'Preseleccionados'];
        $bars=[]; foreach ($labels as $key=>$label) $bars[]=['label'=>$label,'value'=>$d['counts'][$key],'tone'=>'primary'];
        echo '<section class="bk-card">'.AdminCharts::bars('Estados de filtrado',$bars).'</section>';
        echo '<h2>Candidatos en revisión de evidencia</h2><p>La prioridad de investigación no es un ranking comercial; toda evidencia sigue siendo sintética y no habilita pruebas.</p><div class="bk-scroll"><table class="widefat striped" id="bk-funnel-products"><caption class="screen-reader-text">Candidatos en revisión de evidencia</caption><thead><tr><th scope="col">Producto</th><th scope="col">Evidencia y prioridad</th><th scope="col">Mercado</th><th scope="col">Escenario mediano (sintético)</th><th scope="col">Motivos y bloqueos</th></tr></thead><tbody>';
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
