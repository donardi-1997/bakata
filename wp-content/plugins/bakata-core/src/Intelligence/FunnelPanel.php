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
    /** Display-only lists stay bounded; an explicit request may expand them. */
    private const OPTION_LIMIT=50;
    private static function showAllOptions(): bool
    {
        return isset($_GET['bk_options_all'])&&is_string($_GET['bk_options_all'])&&$_GET['bk_options_all']==='1';
    }
    /** Bounded HTML list; the source collection and its counts are untouched. */
    private static function optionSlice(array $items): array
    {
        return self::showAllOptions()?$items:array_slice($items,0,self::OPTION_LIMIT,true);
    }
    private static function optionsHint(int $total,array $args): string
    {
        if ($total<=self::OPTION_LIMIT) return '';
        $args=array_filter($args,static fn($v)=>$v!==null&&$v!=='');
        if (self::showAllOptions()) {
            return '<p class="bk-muted">Mostrando las '.esc_html((string)$total).' opciones. <a href="'.esc_url(add_query_arg($args,admin_url('admin.php'))).'">Limitar la lista</a>.</p>';
        }
        $args['bk_options_all']='1';
        return '<p class="bk-muted">Mostrando '.self::OPTION_LIMIT.' de '.esc_html((string)$total).' opciones. <a href="'.esc_url(add_query_arg($args,admin_url('admin.php'))).'">Ver todas</a>.</p>';
    }
    /** Local observations are evidence for review, never synthetic fixtures or approval. */
    public static function observedCandidate(array $row,int $now,bool $marketEvidence=false,bool $shippingReviewed=false,bool $acquisitionCostReviewed=false): array
    {
        $digest=$row['digest']??null;
        $payload=$row['payload']??null;
        if (!is_string($digest)||!is_string($payload)||!hash_equals($digest,hash('sha256',$payload))) throw new \RuntimeException('Observation digest');
        $v=json_decode($payload,true,12,JSON_THROW_ON_ERROR);
        if (!is_array($v)) throw new \RuntimeException('Observation payload');
        $observedAt=$row['observed_at']??null;
        $observedAt=is_string($observedAt)?$observedAt:'';
        $at=new \DateTimeImmutable($observedAt);
        $identity=hash('sha256',json_encode([$v['store']??null,$v['external_id']??null],JSON_THROW_ON_ERROR));
        $rowIdentity=$row['identity']??null;
        if (!is_string($rowIdentity)||!hash_equals($identity,$rowIdentity)) throw new \RuntimeException('Observation identity');
        $text=static fn(mixed $value): string => is_string($value)?$value:(is_int($value)?(string)$value:'');
        $flags=['currency-unverified','variant-unresolved'];
        if (!$acquisitionCostReviewed) $flags[]='acquisition-cost-unknown';
        if (!$marketEvidence) $flags[]='market-evidence-missing';
        if (!$shippingReviewed) $flags[]='shipping-cost-unknown';
        $status='review';
        if ($at->getTimestamp()>$now) { $flags[]='future-observation';$status='blocked'; }
        elseif ($now-$at->getTimestamp()>86400) { $flags[]='stale-observation';$status='blocked'; }
        $stock=is_int($v['display_stock']??null)?$v['display_stock']:null;
        $price=is_int($v['display_price']??null)?$v['display_price']:null;
        $category=$text($v['category']??null);
        if ($stock===null||$stock<0) { $flags[]='stock-unknown';$status='blocked'; }
        elseif ($stock===0) { $flags[]='stock-reported-zero';$status='blocked'; }
        if ($price===null) { $flags[]='display-price-unknown';$status='blocked'; }
        if ($category==='') $flags[]='category-missing';
        return ['candidate_id'=>'observed:dropify:'.$identity,'identity'=>$identity,'mode'=>'observed-visible',
            'external_id'=>$text($v['external_id']??null),'title'=>$text($v['title']??null),'sku'=>$text($v['sku']??null),'store'=>$text($v['store']??null),
            'warehouse'=>$text($v['warehouse']??null),'category'=>$category,'observed_at'=>$observedAt,
            'payload_sha256'=>hash('sha256',$payload),'status'=>$status,'flags'=>$flags,
            'display_price'=>$price,'suggested_price'=>is_int($v['suggested_price']??null)?$v['suggested_price']:null,'stock'=>$stock,
            'currency'=>null,'acquisition_cost_minor'=>null,'commercial_authorized'=>false];
    }
    /** One malformed observed row must not abort the page; keep an honest placeholder. */
    private static function observedRowOrUnavailable(array $row,int $now,bool $market=false,bool $shipping=false,bool $acquisition=false): array
    {
        try { return self::observedCandidate($row,$now,$market,$shipping,$acquisition); }
        catch (\Throwable $e) {
            return ['unavailable'=>true,
                'identity'=>is_string($row['identity']??null)?$row['identity']:'',
                'reason'=>self::observedUnavailableReason($e)];
        }
    }
    /** Fixed, non-PII reason labels; raw payloads and exception text are never shown. */
    private static function observedUnavailableReason(\Throwable $e): string
    {
        if ($e instanceof \JsonException) return 'Payload JSON inválido';
        if ($e instanceof \RuntimeException) {
            return match($e->getMessage()) {
                'Observation digest'=>'Digest de observación no coincide',
                'Observation identity'=>'Identidad de observación no coincide',
                'Observation payload'=>'Payload de observación inválido',
                default=>'Lectura de observación no disponible',
            };
        }
        return 'Datos de observación inválidos';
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
        $args=array_merge(self::observedFilters(),['page'=>self::SLUG,'bk_observed_page'=>self::observedPageNumber()]);
        // Stage-2 context survives a detour through the market dossier or a
        // research batch redirect; only validated values are copied back.
        $stage2=self::stage2Params();
        if ($stage2['layer']!==null) $args['bk_stage2_layer']=$stage2['layer'];
        if ($stage2['provider']!=='') $args['bk_stage2_provider']=$stage2['provider'];
        if ($stage2['cursor']!=='') $args['bk_stage2_cursor']=$stage2['cursor'];
        if ($stage2['identity']!=='') $args['bk_stage2_identity']=$stage2['identity'];
        if ($stage2['compare']) $args['bk_stage2_compare']=$stage2['compare'];
        return add_query_arg($args,admin_url('admin.php'));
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

    private const PREQUAL_LABELS=['apto'=>'Apto','en_observacion'=>'En observación','descartado_temporal'=>'Descartado temporal'];
    private const PREQUAL_TONES=['apto'=>'success','en_observacion'=>'warning','descartado_temporal'=>'error'];
    private const PREQUAL_PAGE=20;

    private static function prequalParams(): array
    {
        $get=static fn(string $k): string => isset($_GET[$k])&&is_string($_GET[$k])?sanitize_key(wp_unslash($_GET[$k])):'';
        $hex=static fn(string $v): string => preg_match('/\A[a-f0-9]{64}\z/D',$v)===1?$v:'';
        $provider=isset($_GET['bk_prequal_provider'])&&is_string($_GET['bk_prequal_provider'])?sanitize_text_field(wp_unslash($_GET['bk_prequal_provider'])):'';
        $status=$get('bk_prequal_status');
        return ['status'=>isset(self::PREQUAL_LABELS[$status])?$status:'',
            'category'=>$hex($get('bk_prequal_category')),'provider'=>strlen($provider)<=64?$provider:'',
            'cursor'=>$hex($get('bk_prequal_cursor')),'identity'=>$hex($get('bk_prequal_identity'))];
    }

    private static function prequalScalar(mixed $v): string
    {
        return is_bool($v)?($v?'sí':'no'):(is_scalar($v)?(string)$v:'—');
    }

    private static function renderPrequalification(): void
    {
        global $wpdb;
        $p=self::prequalParams();
        echo '<section class="bk-card" id="bk-prequal"><details class="bk-dossier-disclosure"'.(($p['status']!==''||$p['identity']!=='')?' open':'').'><summary><h3>Precalificación comercial</h3></summary><p>Evaluación determinista por reglas sobre el catálogo local almacenado; resultados persistidos por identidad. No autoriza compras, publicación ni gasto.</p>';
        try {
            $store=new CommercialPrequalificationStore($wpdb);
            $counts=$store->countsByStatus();
            $total=array_sum($counts);
            $config=CommercialPrequalification::loadConfig()??CommercialPrequalification::defaultConfig();
            $version=is_array($config)?(string)($config['rules_version']??''):'';
            $provisional=is_array($config['provisional']??null)&&array_filter($config['provisional']);
            echo '<p class="bk-muted">Reglas '.esc_html($version).($provisional?' · Umbrales provisionales hasta medir la tasa conjunta.':'').'</p>';
            if ($total===0) {
                echo AdminCharts::emptyState('Sin resultados de precalificación','La primera evaluación aún no produjo resultados almacenados.');
            } else {
                $kpis=[];$queues=[];
                foreach (self::PREQUAL_LABELS as $status=>$label) {
                    $value=number_format($counts[$status]??0,0,',','.');
                    $kpis[]=['label'=>$label,'value'=>$value,'hint'=>'Resultados almacenados','tone'=>self::PREQUAL_TONES[$status]];
                    $args=['page'=>self::SLUG,'bk_prequal_status'=>$status];
                    if ($p['category']!=='') $args['bk_prequal_category']=$p['category'];
                    if ($p['provider']!=='') $args['bk_prequal_provider']=$p['provider'];
                    $queues[]=['label'=>$label,'value'=>$value,'hint'=>'Ver identidades','tone'=>self::PREQUAL_TONES[$status],'url'=>add_query_arg($args,admin_url('admin.php'))];
                }
                echo AdminCharts::kpis($kpis);
                echo AdminCharts::queueLinks('Colas de precalificación',$queues);
                $reasons=$store->countsByPrimaryReason();
                unset($reasons['']);
                if ($reasons) {
                    echo '<h4>Motivos principales</h4><ul>';
                    foreach (array_slice($reasons,0,5,true) as $code=>$n) echo '<li>'.esc_html((string)$code).': <strong>'.esc_html(number_format((int)$n,0,',','.')).'</strong></li>';
                    echo '</ul>';
                }
                self::prequalFilterForm($store,$p);
                if ($p['status']!=='') self::prequalList($store,$p);
            }
            if ($p['identity']!=='') self::prequalDetail($store,$p['identity']);
        } catch (\Throwable) { echo '<p role="status">Precalificación no disponible.</p>'; }
        echo '</details></section>';
    }

    private static function prequalFilterForm(CommercialPrequalificationStore $store,array $p): void
    {
        try { $categories=$store->countsByCategory($p['status']!==''?$p['status']:null); } catch (\Throwable) { $categories=[]; }
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters">';
        echo '<label for="bk_prequal_status">Estado de precalificación<select id="bk_prequal_status" name="bk_prequal_status">';
        foreach ([''=>'Todos']+self::PREQUAL_LABELS as $value=>$label) echo '<option value="'.esc_attr($value).'"'.selected($p['status'],$value,false).'>'.esc_html($label).'</option>';
        echo '</select></label>';
        echo '<label for="bk_prequal_category">Categoría<select id="bk_prequal_category" name="bk_prequal_category"><option value="">Todas</option>';
        $categoryTotal=count($categories);
        $shownCategories=self::optionSlice($categories);
        $selectedShown=false;
        foreach ($shownCategories as $c) if ((string)($c['category_key']??'')===$p['category']) $selectedShown=true;
        if ($p['category']!==''&&!$selectedShown) {
            $selectedLabel='Categoría seleccionada';
            foreach ($categories as $c) if ((string)($c['category_key']??'')===$p['category']) { $selectedLabel=((string)($c['category']??'Sin categoría')).' ('.number_format((int)($c['count']??0),0,',','.').')'; break; }
            echo '<option value="'.esc_attr($p['category']).'" selected="selected">'.esc_html($selectedLabel).'</option>';
        }
        foreach ($shownCategories as $c) {
            $key=(string)($c['category_key']??'');
            if ($key==='') continue;
            echo '<option value="'.esc_attr($key).'"'.selected($p['category'],$key,false).'>'.esc_html(((string)($c['category']??'Sin categoría')).' ('.number_format((int)($c['count']??0),0,',','.').')').'</option>';
        }
        echo '</select></label>';
        echo self::optionsHint($categoryTotal,['page'=>self::SLUG,'bk_prequal_status'=>$p['status'],'bk_prequal_provider'=>$p['provider'],'bk_prequal_category'=>$p['category']]);
        echo '<label for="bk_prequal_provider">Proveedor<input id="bk_prequal_provider" name="bk_prequal_provider" maxlength="64" value="'.esc_attr($p['provider']).'"></label>';
        echo '<div class="bk-product__actions">';
        submit_button('Filtrar precalificación','primary','bk_prequal_filter',false);
        echo ' <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG).'#bk-prequal').'">Limpiar</a></div></div></form>';
    }

    private static function prequalList(CommercialPrequalificationStore $store,array $p): void
    {
        $rows=$store->listByStatus($p['status'],$p['category']!==''?$p['category']:null,$p['provider']!==''?$p['provider']:null,$p['cursor']!==''?$p['cursor']:null,self::PREQUAL_PAGE);
        if (!$rows) { echo '<p role="status">Sin resultados para estos filtros.</p>'; return; }
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Resultados de precalificación</caption><thead><tr><th scope="col">Producto</th><th scope="col">Categoría</th><th scope="col">Motivo primario</th><th scope="col">Estado</th><th scope="col">Evaluado (UTC)</th><th scope="col">Detalle</th></tr></thead><tbody>';
        foreach ($rows as $row) {
            $payload=json_decode((string)($row['record_payload']??''),true);
            $payload=is_array($payload)?$payload:[];
            $primary=(string)($row['primary_reason']??'');
            $primaryLabel=$primary;
            foreach ((array)($payload['reasons']??[]) as $reason) {
                if (is_array($reason)&&($reason['code']??null)===$primary) { $primaryLabel=(string)($reason['label_es']??$primary); break; }
            }
            $args=['page'=>self::SLUG,'bk_prequal_status'=>$p['status'],'bk_prequal_identity'=>(string)$row['identity']];
            if ($p['category']!=='') $args['bk_prequal_category']=$p['category'];
            if ($p['provider']!=='') $args['bk_prequal_provider']=$p['provider'];
            echo '<tr><td><strong>'.esc_html((string)($payload['title']??'Sin título')).'</strong><br>'.esc_html(((string)($payload['sku']??''))!==''?(string)$payload['sku']:'Sin SKU').' · '.esc_html((string)($row['provider_key']??'')).'</td><td>'.esc_html((string)($row['category']??'')).'</td><td>'.esc_html($primary===''?'—':$primaryLabel).'</td><td>'.AdminCharts::badge(self::PREQUAL_LABELS[$p['status']]??$p['status'],self::PREQUAL_TONES[$p['status']]??'muted').'</td><td>'.esc_html(gmdate('Y-m-d H:i',(int)($row['evaluated_at']??0))).'</td><td><a href="'.esc_url(add_query_arg($args,admin_url('admin.php')).'#bk-prequal').'">Ver detalle</a></td></tr>';
        }
        echo '</tbody></table></div>';
        if (count($rows)===self::PREQUAL_PAGE) {
            $next=['page'=>self::SLUG,'bk_prequal_status'=>$p['status'],'bk_prequal_cursor'=>(string)$rows[count($rows)-1]['identity']];
            if ($p['category']!=='') $next['bk_prequal_category']=$p['category'];
            if ($p['provider']!=='') $next['bk_prequal_provider']=$p['provider'];
            echo '<p><a class="button" href="'.esc_url(add_query_arg($next,admin_url('admin.php')).'#bk-prequal').'">Siguiente página de precalificación</a></p>';
        }
    }

    private static function prequalDetail(CommercialPrequalificationStore $store,string $identity): void
    {
        $row=$store->getResult($identity);
        if ($row===null) { echo '<p class="bk-muted">Sin resultado almacenado para esta identidad.</p>'; return; }
        $payload=json_decode((string)($row['record_payload']??''),true);
        $payload=is_array($payload)?$payload:[];
        $status=(string)($row['status']??'');
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Detalle de precalificación</caption><thead><tr><th scope="col">Campo</th><th scope="col">Valor</th></tr></thead><tbody>';
        echo '<tr><th scope="row">Estado</th><td>'.AdminCharts::badge(self::PREQUAL_LABELS[$status]??$status,self::PREQUAL_TONES[$status]??'muted').' '.esc_html((string)($payload['rules_version']??$row['rules_version']??'')).'</td></tr>';
        echo '<tr><th scope="row">Producto</th><td>'.esc_html((string)($payload['title']??'')).' · '.esc_html((string)($payload['sku']??'')).'</td></tr>';
        echo '<tr><th scope="row">Evaluado</th><td>'.esc_html(gmdate('Y-m-d H:i:s',(int)($row['evaluated_at']??0))).' UTC · Observación: '.esc_html((string)($row['observed_at']??'')).'</td></tr>';
        $detail=is_array($payload['status_detail']??null)?$payload['status_detail']:[];
        foreach (['missing_data'=>'Datos faltantes','confirmed_restriction'=>'Restricción confirmada','unverified_risk'=>'Riesgo sin verificar'] as $class=>$label) {
            $codes=is_array($detail[$class]??null)?$detail[$class]:[];
            if ($codes) echo '<tr><th scope="row">'.esc_html($label).'</th><td>'.esc_html(implode(', ',array_map('strval',$codes))).'</td></tr>';
        }
        echo '</tbody></table></div>';
        $reasons=is_array($payload['reasons']??null)?$payload['reasons']:[];
        if ($reasons) {
            echo '<h4>Motivos verificables</h4><ul>';
            foreach ($reasons as $reason) {
                if (!is_array($reason)) continue;
                echo '<li><strong>'.esc_html((string)($reason['label_es']??$reason['code']??'')).'</strong> — '.esc_html((string)($reason['message_es']??'')).' <span class="bk-muted">(observado: '.esc_html(self::prequalScalar($reason['observed_value']??null)).' · umbral: '.esc_html(self::prequalScalar($reason['threshold']??null)).')</span></li>';
            }
            echo '</ul>';
        }
        $reconsider=is_array($payload['reconsider_when']??null)?$payload['reconsider_when']:[];
        if ($reconsider) echo '<p class="bk-muted">Reconsiderar cuando: '.esc_html(implode(', ',array_map('strval',$reconsider))).'.</p>';
        echo '<p class="bk-muted">Referencia de datos: '.esc_html((string)($payload['data_ref']['source']??'')).' · Observación '.esc_html((string)($payload['data_ref']['observed_at']??'')).'.</p>';
    }

    // ------------------------------------------------------------------
    // Stage 2 (profitability + opportunity): presentation only. Every
    // figure comes from CommercialStage2Store records (A4 engines);
    // this panel never recomputes economics. Unknown monetary inputs
    // stay null upstream and render as "Pendiente", never invented.
    // ------------------------------------------------------------------

    private const STAGE2_PAGE=20;
    /**
     * The tuple cursor is base64url(JSON) of layer/O/C/R/store/
     * external_id/identity (CommercialStage2Store::queueCursorForRow()).
     * Visible-catalog fields may be up to 512 characters each, so the
     * encoded tuple can legitimately exceed 1024; 4096 covers that
     * producer range while still bounding the URL.
     */
    private const STAGE2_CURSOR_MAX=4096;
    private const STAGE2_SCENARIOS=['conservative'=>'Conservador','base'=>'Base','favorable'=>'Favorable'];
    private const STAGE2_COMPONENT_LABELS=[
        'display_price_cop'=>'Precio mostrado','acquisition_unit_cop'=>'Costo unitario de adquisición',
        'platform_fee_cop'=>'Tarifa de plataforma','acquisition_cop'=>'Adquisición total',
        'outbound_cop'=>'Transporte de ida','return_freight_cop'=>'Flete de devolución',
        'insurance_cop'=>'Seguro','cod_fee_cop'=>'Recaudo COD','gateway_tariff_cop'=>'Tarifa gateway',
        'gateway_fee_cop'=>'Comisión gateway','cod_fee_expected_cop'=>'Recaudo COD esperado',
        'collection_fee_expected_cop'=>'Recaudo total esperado','packaging_cop'=>'Empaque',
        'handling_cop'=>'Manipulación','recovery_value_cop'=>'Valor recuperado',
        'refund_cop'=>'Reembolso','CM_kept_cop'=>'Margen de contribución por pedido entregado',
        'Loss_RTO_cop'=>'Pérdida por rechazo (RTO)','Loss_postdel_cop'=>'Pérdida postentrega',
        'expected_cm_ship_cop'=>'Margen esperado por envío','expected_cm_at_zero_cac_cop'=>'Margen esperado con CAC cero',
        'cac_per_kept_cop'=>'CAC por pedido entregado','r_star_simplified_bps'=>'Tasa de rechazo rentable (simplificada)',
    ];
    /**
     * Operator-facing meaning per engine code. A code is never translated
     * into an approval or a success claim; thresholds come from the stored
     * record, never from this table.
     */
    private const OPERATOR_CODES=[
        'not_configured'=>'Umbral sin configurar',
        'fail'=>'No cumple',
        'pass'=>'Dentro del umbral',
        'computed'=>'Calculada',
        'insufficient_cost_data'=>'Datos de costo insuficientes',
        'acquisition_cost_unknown'=>'Costo de adquisición desconocido',
        'declared_acquisition_invalid'=>'Costo declarado inválido',
        'display_price_missing_or_invalid'=>'Precio mostrado ausente o inválido',
        'platform_fee_unknown'=>'Tarifa de plataforma desconocida',
        'logistics_outbound_unknown'=>'Transporte de ida desconocido',
        'logistics_return_freight_unknown'=>'Flete de devolución desconocido',
        'logistics_cod_unknown'=>'Recaudo COD desconocido',
        'prepaid_mix_unknown'=>'Mezcla prepago desconocida',
        'gateway_fee_unknown'=>'Comisión gateway desconocida',
        'handling_unknown'=>'Manipulación desconocida',
        'scenario_refusal_unknown'=>'Tasa de rechazo del escenario desconocida',
        'scenario_return_unknown'=>'Tasa de devolución del escenario desconocida',
        'scenario_cac_unknown'=>'CAC del escenario desconocido',
        'scenario_unknown'=>'Escenario desconocido',
        'config_invalid'=>'Configuración inválida',
        'recovery_pct_unknown'=>'Porcentaje de recuperación desconocido',
        'non_informative_all_components'=>'Sin componentes informativos',
        'non_informative'=>'Sin variación informativa',
        'missing'=>'Valor faltante',
        'stage1_ineligible'=>'No elegible en etapa 1',
        'insufficient_evidence'=>'Evidencia insuficiente',
        'high_risk_review'=>'Riesgo alto: requiere revisión',
        'incomplete_components'=>'Componentes incompletos',
        'apto'=>'Apto',
        'en_observacion'=>'En observación',
        'descartado_temporal'=>'Descartado temporal',
        'missing_data'=>'Datos faltantes',
        'confirmed_restriction'=>'Restricción confirmada',
        'unverified_risk'=>'Riesgo sin verificar',
        'stock_known'=>'Stock informado',
        'stock_unknown'=>'Stock desconocido',
        'category_missing'=>'Categoría ausente',
        'suggested_price_missing'=>'Precio sugerido ausente',
        'suggested_not_positive'=>'Precio sugerido no positivo',
        'no_crossing'=>'Sin cruce',
        'above_grid'=>'Siempre positivo en la grilla',
        'below_grid'=>'Siempre negativo en la grilla',
        'exact'=>'Cruce exacto',
        'interpolated'=>'Cruce interpolado',
    ];

    private static function operatorCode(string $code): string
    {
        $code=trim($code);
        if ($code==='') return 'Sin código';
        if (isset(self::OPERATOR_CODES[$code])) return self::OPERATOR_CODES[$code];
        if (str_starts_with($code,'missing_component:')) {
            $component=substr($code,strlen('missing_component:'));
            return 'Componente faltante: '.($component!==''?$component:'sin identificar');
        }
        return 'Código no reconocido ('.$code.'). No se interpreta.';
    }

    /** The raw code is always available next to its translation. */
    private static function technicalCode(?string $code): string
    {
        if ($code===null||$code==='') return '';
        return '<details class="bk-technical"><summary>Código técnico</summary><code class="bk-id">'.esc_html($code).'</code></details>';
    }

    private static function stage2Params(): array
    {
        $get=static fn(string $k): string => isset($_GET[$k])&&is_string($_GET[$k])?sanitize_text_field(wp_unslash($_GET[$k])):'';
        $layerRaw=$get('bk_stage2_layer');
        $layer=preg_match('/\A[0-9]+\z/D',$layerRaw)===1&&(int)$layerRaw>=1?(int)$layerRaw:null;
        $identity=$get('bk_stage2_identity');
        $identity=preg_match('/\A[a-f0-9]{64}\z/D',$identity)===1?$identity:'';
        $provider=$get('bk_stage2_provider');
        $cursor=$get('bk_stage2_cursor');
        return ['layer'=>$layer,'identity'=>$identity,
            'provider'=>strlen($provider)<=64?$provider:'',
            'cursor'=>strlen($cursor)<=self::STAGE2_CURSOR_MAX?$cursor:'',
            'compare'=>self::compareIdentities($_GET['bk_stage2_compare']??null),
            'notice'=>sanitize_key($get('bk_stage2_notice'))];
    }

    /** Validated comparison selection: 64-hex lower-case, deduplicated, max 3. */
    private static function compareIdentities(mixed $raw): array
    {
        if (!is_array($raw)) return [];
        $out=[];
        foreach ($raw as $value) {
            if (!is_string($value)) continue;
            $value=trim($value);
            if (preg_match('/\A[a-f0-9]{64}\z/D',$value)!==1||in_array($value,$out,true)) continue;
            $out[]=$value;
            if (count($out)===3) break;
        }
        return $out;
    }

    /** Stage-2 context carried by detail, dossier, comparison and pagination links. */
    private static function stage2QueryArgs(array $p,bool $identity=true): array
    {
        $args=[];
        if (($p['layer']??null)!==null) $args['bk_stage2_layer']=$p['layer'];
        if (($p['provider']??'')!=='') $args['bk_stage2_provider']=$p['provider'];
        if (($p['cursor']??'')!=='') $args['bk_stage2_cursor']=$p['cursor'];
        if ($identity&&($p['identity']??'')!=='') $args['bk_stage2_identity']=$p['identity'];
        if (($p['compare']??[])!==[]) $args['bk_stage2_compare']=$p['compare'];
        return $args;
    }

    private static function stage2Money(mixed $v): string
    {
        if (is_int($v)) return 'COP '.number_format($v,0,',','.');
        if (is_float($v)&&is_finite($v)) return 'COP '.number_format($v,0,',','.');
        if (is_string($v)&&preg_match('/\A-?[0-9]+\z/D',$v)===1) return 'COP '.number_format((int)$v,0,',','.');
        return $v===null?'Pendiente':'Desconocido';
    }

    private static function stage2Score(mixed $v): string
    {
        if (is_int($v)||is_float($v)) return number_format((float)$v,2,',','.');
        if (is_string($v)&&is_numeric($v)) return number_format((float)$v,2,',','.');
        return 'Pendiente';
    }

    private static function stage2Bps(mixed $v): string
    {
        if (is_int($v)) return number_format($v/100,2,',','.').'%';
        if (is_string($v)&&preg_match('/\A-?[0-9]+\z/D',$v)===1) return number_format((int)$v/100,2,',','.').'%';
        return 'Pendiente';
    }

    /** Raw BOS values stay scalar and labelled; arrays are never dumped. */
    private static function stage2Scalar(mixed $v): string
    {
        if (is_int($v)) return number_format($v,0,',','.');
        if (is_float($v)) return number_format($v,6,',','.');
        if (is_bool($v)) return $v?'Sí':'No';
        if (is_string($v)) return $v===''?'Sin dato':$v;
        if ($v===null) return 'Pendiente';
        return 'Detalle disponible';
    }

    private static function stage2Json(mixed $v): array
    {
        if (is_array($v)) return $v;
        if (is_string($v)&&$v!=='') {
            $decoded=json_decode($v,true,12);
            return is_array($decoded)?$decoded:[];
        }
        return [];
    }

    private static function utcStamp(mixed $v): string
    {
        if (is_int($v)) return gmdate('Y-m-d H:i:s',$v).' UTC';
        if (is_string($v)&&$v!=='') {
            $ts=strtotime($v);
            return $ts===false?$v:gmdate('Y-m-d H:i:s',$ts).' UTC';
        }
        return 'No disponible';
    }

    private static function renderStage2(): void
    {
        global $wpdb;
        $p=self::stage2Params();
        self::stage2Styles();
        echo '<section class="bk-card" id="bk-stage2"><details class="bk-dossier-disclosure"'.(($p['layer']!==null||$p['identity']!==''||$p['provider']!==''||$p['notice']!==''||$p['compare']!==[])?' open':'').'><summary><h3>Rentabilidad y oportunidad (etapa 2)</h3></summary><p>Rentabilidad esperada y Opportunity Score deterministas sobre los aptos de la etapa 1, con la configuración comercial registrada. No autoriza compras, publicación ni gasto; ningún resultado se presenta como utilidad neta.</p>';
        try {
            if (!class_exists(CommercialStage2Store::class)) {
                echo AdminCharts::emptyState('Etapa 2 no disponible en este release','El motor de rentabilidad aún no está instalado en esta versión.');
            } else {
                $store=new CommercialStage2Store($wpdb);
                if ($p['notice']==='saved') echo AdminCharts::notice('success','Configuración comercial guardada.');
                elseif ($p['notice']==='invalid') echo AdminCharts::notice('error','Configuración inválida: no se guardó ningún cambio.');
                elseif ($p['notice']==='simulated') {
                    $simKey='bakata_stage2_sim_'.get_current_user_id();
                    $sim=get_transient($simKey);
                    delete_transient($simKey);
                    self::stage2SimulationSummary(is_array($sim)?$sim:null);
                }
                self::stage2ConfigForm($store);
                self::stage2CostDeclarationForm($store);
                $summary=$store->summarize();
                $total=(int)($summary['total_aptos_evaluated']??0);
                $cfg=method_exists($store,'loadConfig')?$store->loadConfig():null;
                $version=is_array($cfg)&&is_array($cfg['profitability']??null)?(string)($cfg['profitability']['config_version']??''):'';
                $provisional=is_array($cfg)&&is_array($cfg['profitability']??null)&&($cfg['profitability']['provisional']??null)===true;
                echo '<p class="bk-muted">Configuración: '.esc_html($version!==''?$version:'sin configurar').($provisional?' · Provisional hasta declarar costes reales.':'').'</p>';
                if ($total===0) {
                    echo AdminCharts::emptyState('Sin resultados de etapa 2','La primera evaluación de rentabilidad aún no produjo resultados almacenados.');
                } else {
                    $avail=is_array($summary['profitability_availability']??null)?$summary['profitability_availability']:[];
                    echo AdminCharts::kpis([
                        ['label'=>'Aptos evaluados','value'=>number_format($total,0,',','.'),'hint'=>'Resultados almacenados','tone'=>'primary'],
                        ['label'=>'Rentabilidad calculada','value'=>number_format((int)($avail['computed']??0),0,',','.'),'hint'=>'Escenario base','tone'=>'success'],
                        ['label'=>'Datos insuficientes','value'=>number_format((int)($avail['insufficient_cost_data']??0),0,',','.'),'hint'=>'Costes pendientes','tone'=>'warning'],
                    ]);
                    $layers=is_array($summary['layers']??null)?$summary['layers']:[];
                    $ranked=array_sum(array_map('intval',array_values($layers)));
                    echo '<p class="bk-muted">Sin capa Pareto (no rankeables): '.esc_html(number_format(max(0,$total-$ranked),0,',','.')).'</p>';
                    $queues=[];
                    foreach (self::optionSlice($layers) as $layer=>$n) {
                        $queues[]=['label'=>'Capa Pareto '.(int)$layer,'value'=>number_format((int)$n,0,',','.'),'hint'=>'Ver identidades','tone'=>(int)$layer===1?'success':'primary',
                            'url'=>add_query_arg(['page'=>self::SLUG,'bk_stage2_layer'=>(int)$layer],admin_url('admin.php')).'#bk-stage2'];
                    }
                    if ($queues) echo AdminCharts::queueLinks('Capas Pareto de etapa 2',$queues);
                    echo self::optionsHint(count($layers),['page'=>self::SLUG,'bk_stage2_layer'=>$p['layer'],'bk_stage2_provider'=>$p['provider']]);
                    self::stage2FilterForm($p,$layers);
                    self::stage2List($store,$p);
                }
                self::stage2Compare($store,$p);
                if ($p['identity']!=='') self::stage2Detail($store,$p);
            }
        } catch (\Throwable) { echo '<p role="status">Rentabilidad etapa 2 no disponible.</p>'; }
        echo '</details></section>';
    }

    private static function stage2ConfigForm(CommercialStage2Store $store): void
    {
        if (!current_user_can('manage_options')) return;
        $cfg=method_exists($store,'loadConfig')?$store->loadConfig():null;
        if (!is_array($cfg)) $cfg=method_exists($store,'defaultConfig')?$store->defaultConfig():[];
        $proposal=isset($_GET['bk_stage2_proposal'])&&$_GET['bk_stage2_proposal']==='1';
        if ($proposal) {
            $cfg['profitability']=CommercialCostDeclaration::initialProposal();
            echo AdminCharts::notice('warning','Propuesta inicial cargada SIN guardar: mezcla tarifas verificadas (Interrapidísimo 5% COD; Mercado Pago 329 bps + 800 COP) con HIPÓTESIS de escenario. Simula y revisa; no la guardes como coste confirmado sin aprobación.');
        }
        $json=json_encode($cfg,JSON_PRETTY_PRINT|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE);
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="action" value="bakata_stage2_save_config">';
        wp_nonce_field('bakata_stage2_save_config');
        echo '<div class="bk-filters"><label for="bk_stage2_config">Configuración comercial (JSON)<textarea id="bk_stage2_config" name="config" class="widefat" rows="10">'.esc_textarea(is_string($json)?$json:'{}').'</textarea></label></div>';
        echo '<p class="bk-muted">Valores null = pendiente de configuración. La validación formal la aplica el motor; si es inválida no se guarda ningún cambio.</p>';
        submit_button('Guardar configuración comercial','secondary','bk_stage2_save',false);
        submit_button('Simular escenarios (no guarda)','secondary','bk_stage2_simulate',false);
        if (!$proposal) echo ' <a class="button" href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_stage2_proposal'=>'1'],admin_url('admin.php')).'#bk-stage2').'">Cargar propuesta inicial (hipótesis)</a>';
        echo '</form>';
    }

    /** Read-only summary of a simulated candidate config (nothing was written). */
    private static function stage2SimulationSummary(?array $sim): void
    {
        if ($sim===null||($sim['valid']??null)!==true) {
            echo AdminCharts::notice('error','Configuración inválida: la simulación no se ejecutó y no se guardó nada.');
            return;
        }
        $avail=is_array($sim['profitability_availability']??null)?$sim['profitability_availability']:[];
        echo '<div class="bk-card" id="bk-stage2-simulation"><h4>Simulación de escenarios (sin guardar)</h4>';
        echo AdminCharts::kpis([
            ['label'=>'Población','value'=>number_format((int)($sim['population']??0),0,',','.'),'hint'=>'Observaciones vigentes','tone'=>'primary'],
            ['label'=>'Aptos','value'=>number_format((int)($sim['apto_count']??0),0,',','.'),'hint'=>'Etapa 1','tone'=>'success'],
            ['label'=>'Rentabilidad calculada','value'=>number_format((int)($avail['computed']??0),0,',','.'),'hint'=>'Escenario base','tone'=>'success'],
            ['label'=>'Datos insuficientes','value'=>number_format((int)($avail['insufficient_cost_data']??0),0,',','.'),'hint'=>'Costes pendientes','tone'=>'warning'],
        ]);
        $layers=is_array($sim['counts_by_layer']??null)?$sim['counts_by_layer']:[];
        $queues=[];
        foreach ($layers as $layer=>$n) $queues[]=['label'=>'Capa '.(int)$layer,'value'=>number_format((int)$n,0,',','.'),'hint'=>'Simulada','tone'=>(int)$layer===1?'success':'primary'];
        if ($queues) echo AdminCharts::queueLinks('Capas simuladas',$queues);
        echo '<p class="bk-muted">Config SHA: '.esc_html((string)($sim['stage2_config_sha256']??'')).' · población SHA: '.esc_html((string)($sim['population_sha256']??'')).' · sin filas escritas ni checkpoint.</p></div>';
    }

    /**
     * Read-only version/status header for the structured cost form.
     * Presentation only: version, SHA-256 values, BOS version, gate
     * floors and per-group counters all come from the already loaded
     * config/provenance and the existing engine getters. Nothing here
     * edits config_version or any persisted value; non-integer floors
     * and non-string versions are never echoed raw.
     */
    private static function stage2CostStatusHeader(array $cfg,array $provenance=[]): string
    {
        $profit=is_array($cfg['profitability']??null)?$cfg['profitability']:[];
        $bos=is_array($cfg['bos']??null)?$cfg['bos']:[];
        $version=is_string($profit['config_version']??null)&&(string)$profit['config_version']!==''?(string)$profit['config_version']:'sin configurar';
        $bosVersion=is_string($bos['version']??null)&&(string)$bos['version']!==''?(string)$bos['version']:'sin configurar';
        $floorLabel=static fn(mixed $value): string => is_int($value)?(string)$value:'sin configurar';
        $profitSha=$profit!==[]&&class_exists(CommercialProfitability::class)?CommercialProfitability::configSha256($profit):'';
        $stage2Sha=$cfg!==[]&&class_exists(CommercialStage2Store::class)?CommercialStage2Store::configSha256($cfg):'';
        $provisional=($profit['provisional']??true)===true;
        $html='<div class="bk-stage2-cost-status" id="bk-stage2-cost-status"><p><strong>Versión y estado de la configuración (solo lectura)</strong></p><ul>';
        $html.='<li>config_version: <code class="bk-id">'.esc_html($version).'</code></li>';
        $html.='<li>SHA-256 de rentabilidad: <code class="bk-id">'.esc_html($profitSha!==''?$profitSha:'sin configurar').'</code></li>';
        $html.='<li>SHA-256 de etapa 2: <code class="bk-id">'.esc_html($stage2Sha!==''?$stage2Sha:'sin configurar').'</code></li>';
        $html.='<li>BOS: '.esc_html($bosVersion).' · Confianza mínima G1: '.esc_html($floorLabel($bos['floor_confidence']??null)).' · Riesgo máximo G2: '.esc_html($floorLabel($bos['ceiling_risk']??null)).'</li>';
        $html.='<li>Estado: '.(class_exists(AdminCharts::class)?AdminCharts::badge($provisional?'Provisional':'No provisional',$provisional?'warning':'muted'):'<span>'.esc_html($provisional?'Provisional':'No provisional').'</span>').'</li>';
        $html.='</ul>';
        $hasShape=array_key_exists('gateway',$profit)&&array_key_exists('acquisition',$profit)&&array_key_exists('logistics',$profit)&&array_key_exists('handling',$profit)&&array_key_exists('scenarios',$profit)&&array_key_exists('prepaid_mix_bps',$profit);
        if ($hasShape&&class_exists(CommercialCostDeclaration::class)&&method_exists(CommercialCostDeclaration::class,'summarize')) {
            try {
                $summary=CommercialCostDeclaration::summarize($profit,$provenance);
                $labels=[];
                foreach (CommercialCostDeclaration::groups() as $group) $labels[(string)($group['key']??'')]=(string)($group['label']??($group['key']??''));
                $html.='<p>Declarados por grupo: '.esc_html((string)($summary['groups_complete']??0)).'/'.esc_html((string)($summary['groups_total']??0)).' grupos completos</p><ul>';
                foreach ((array)($summary['groups']??[]) as $key=>$group) {
                    $html.='<li>'.esc_html($labels[(string)$key]??(string)$key).': '.esc_html((string)($group['declared']??0)).'/'.esc_html((string)($group['total']??0)).' declarados</li>';
                }
                $html.='</ul>';
            } catch (\Throwable) {
                // Coverage is presentation only; omit it rather than break the form.
            }
        }
        $html.='<p class="bk-muted">Encabezado de solo lectura: no modifica config_version ni la configuración guardada.</p></div>';
        return $html;
    }

    private static function stage2CostDeclarationForm(CommercialStage2Store $store): void
    {
        if (!current_user_can('manage_options')) return;
        $cfg=CommercialStage2Store::loadConfig()??CommercialStage2Store::defaultConfig();
        $profit=is_array($cfg['profitability']??null)?$cfg['profitability']:CommercialProfitability::defaultConfig();
        $provenance=CommercialStage2Store::loadCostProvenance();
        $draftProvenance=[];
        $draft=false;
        if (isset($_GET['bk_stage2_notice'])&&$_GET['bk_stage2_notice']==='invalid'&&function_exists('get_transient')) {
            $draft=get_transient('bakata_stage2_cost_draft_'.get_current_user_id());
            if (is_array($draft)) {
                delete_transient('bakata_stage2_cost_draft_'.get_current_user_id());
                if (is_array($draft['values']??null)) $profit=array_replace_recursive($profit,$draft['values']);
                $draftProvenance=is_array($draft['provenance']??null)?$draft['provenance']:[];
                echo AdminCharts::notice('warning','No se guardó la declaración: se repoblaron los valores enviados. Corrige lo indicado y vuelve a validar.');
            }
        }
        $status=CommercialStage2Store::costProvenanceStatus();
        if ($status==='stale') echo AdminCharts::notice('warning','La procedencia almacenada no corresponde a la configuración vigente (cambió por la vía JSON). Se conserva como histórica, no se aplica.');
        // Uniform presentation hints only. Ceilings mirror the engine
        // ranges: bps 0..10000 (CommercialProfitability::optBps(), which
        // exports no bps constant) and money 0..MAX_MONEY_COP (the
        // exported engine constant). Server validation is unchanged.
        $input=static function(string $name,string $label,mixed $value,string $kind=''): void {
            $isBps=$kind==='bps';
            $max=$isBps?'10000':(string)CommercialProfitability::MAX_MONEY_COP;
            $hint=$isBps?'bps; 250 bps = 2,50 %; vacío = pendiente (no cero)':'COP; vacío = pendiente (no cero)';
            echo '<label>'.esc_html($label).' <input type="number" min="0" max="'.esc_attr($max).'" step="1" name="'.esc_attr($name).'" value="'.esc_attr($value===null?'':(string)$value).'"> <span class="bk-muted">'.esc_html($hint).'</span></label> ';
        };
        $provInput=static function(string $name,string $label,mixed $value,string $type='text'): void {
            echo '<label>'.esc_html($label).' <input type="'.esc_attr($type).'" name="'.esc_attr($name).'" maxlength="160" value="'.esc_attr(is_string($value)?$value:'').'"></label> ';
        };
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'" class="bk-card bk-product-filters" id="bk-stage2-cost-declaration">';
        echo '<input type="hidden" name="action" value="'.esc_attr(CommercialStage2Store::COST_ADMIN_POST_ACTION).'">';
        wp_nonce_field(CommercialStage2Store::COST_NONCE_ACTION);
        echo '<h4>Declaración estructurada de costes</h4><p class="bk-muted">Cada valor debe ser declarado por el operador. Las tarifas verificadas requieren referencia y fecha; las estimaciones y supuestos se conservan etiquetados. Todo campo numérico vacío = pendiente (no cero) y no se transforma en cero.</p>';
        echo self::stage2CostStatusHeader($cfg,$provenance);
        echo '<fieldset><legend>Adquisición y plataforma</legend><label>Modo <select name="bk_costs[acquisition][mode]"><option value="unknown"'.selected($profit['acquisition']['mode']??'unknown','unknown',false).'>Desconocido</option><option value="sale_price_payable"'.selected($profit['acquisition']['mode']??'unknown','sale_price_payable',false).'>Sale price pagadero</option></select></label> ';
        $input('bk_costs[acquisition][platform_fee_pct_bps]','Fee plataforma',''.($profit['acquisition']['platform_fee_pct_bps']??''),'bps');
        $input('bk_costs[acquisition][platform_fee_fixed_cop]','Fee plataforma fijo',$profit['acquisition']['platform_fee_fixed_cop']??null,'money');
        echo '</fieldset>';
        echo '<fieldset><legend>Mensajería por defecto</legend>';
        foreach (['outbound_cop'=>'Flete salida','return_freight_cop'=>'Flete devolución','cod_fixed_cop'=>'Recaudo COD fijo','insurance_cop'=>'Seguro'] as $field=>$label) {
            $input('bk_costs[logistics][default]['.$field.']',$label,$profit['logistics']['default'][$field]??null,'money');
        }
        $input('bk_costs[logistics][default][cod_pct_bps]','Recaudo COD (%)',$profit['logistics']['default']['cod_pct_bps']??null,'bps');
        echo '</fieldset>';
        echo '<fieldset><legend>Embalaje, prepago y gateway</legend>';
        $input('bk_costs[handling][packaging_cop]','Embalaje',$profit['handling']['packaging_cop']??null,'money');
        $input('bk_costs[handling][handling_cop]','Manipulación',$profit['handling']['handling_cop']??null,'money');
        $input('bk_costs[prepaid_mix_bps]','Mezcla prepago',$profit['prepaid_mix_bps']??null,'bps');
        $gateway=$profit['gateway']??null;
        $input('bk_costs[gateway][pct_bps]','Gateway (%)',is_array($gateway)?($gateway['pct_bps']??null):null,'bps');
        $input('bk_costs[gateway][fixed_cop]','Gateway fijo',is_array($gateway)?($gateway['fixed_cop']??null):null,'money');
        echo '</fieldset>';
        foreach (['conservative'=>'Conservador','base'=>'Base','favorable'=>'Favorable'] as $scenario=>$label) {
            echo '<fieldset><legend>Escenario '.esc_html($label).' <span class="bk-muted">(supuesto, no medición)</span></legend>';
            $input('bk_costs[scenarios]['.$scenario.'][refusal_bps]','Rechazo r',$profit['scenarios'][$scenario]['refusal_bps']??null,'bps');
            $input('bk_costs[scenarios]['.$scenario.'][return_bps]','Devolución q',$profit['scenarios'][$scenario]['return_bps']??null,'bps');
            $input('bk_costs[scenarios]['.$scenario.'][cac_cop_per_dispatched]','CAC por despachado',$profit['scenarios'][$scenario]['cac_cop_per_dispatched']??null,'money');
            $input('bk_costs[scenarios]['.$scenario.'][recovery_pct_bps]','Recuperación',$profit['scenarios'][$scenario]['recovery_pct_bps']??null,'bps');
            echo '</fieldset>';
        }
        $warehouses=is_array($draft)&&is_string($draft['warehouses']??null)?$draft['warehouses']:json_encode($profit['logistics']['by_warehouse']??[],JSON_PRETTY_PRINT|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE|JSON_FORCE_OBJECT);
        $unitCosts=is_array($draft)&&is_string($draft['unit_costs']??null)?$draft['unit_costs']:json_encode($profit['acquisition_unit_costs_cop']??[],JSON_PRETTY_PRINT|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE|JSON_FORCE_OBJECT);
        echo '<label>Bodegas con tabla completa (JSON avanzado)<textarea class="widefat" rows="4" name="bk_cost_warehouses_json">'.esc_textarea(is_string($warehouses)?$warehouses:'{}').'</textarea></label>';
        echo '<label>Costes de adquisición por identity/external_id (JSON avanzado)<textarea class="widefat" rows="4" name="bk_cost_unit_costs_json">'.esc_textarea(is_string($unitCosts)?$unitCosts:'{}').'</textarea></label>';
        echo '<h4>Procedencia por grupo</h4><p class="bk-muted">Use <code>Tarifa verificada</code> solo con una referencia privada opaca (documento, carpeta o ticket; sin URL, espacios ni datos personales) y fecha de captura. Esto etiqueta evidencia; no la autentica ni consulta la fuente.</p>';
        foreach (CommercialCostDeclaration::groups() as $group) {
            $key=$group['key'];
            $formKey=str_replace('.','_',$key);
            $entry=$draftProvenance[$formKey]??$provenance[$key]??[];
            $entryValue=static fn(string $field): string => is_array($entry)&&is_string($entry[$field]??null)?$entry[$field]:'';
            $currentClass=$entryValue('class');
            echo '<fieldset><legend>'.esc_html($group['label']).'</legend><p class="bk-muted">'.esc_html($group['help']).'</p>';
            echo '<label>Clase <select name="bk_cost_provenance['.esc_attr($formKey).'][class]"><option value="">No declarada</option>';
            foreach (CommercialCostDeclaration::CLASSES as $class) echo '<option value="'.esc_attr($class).'"'.selected($currentClass,$class,false).'>'.esc_html(CommercialCostDeclaration::CLASS_LABELS[$class]).'</option>';
            echo '</select></label> ';
            $provInput('bk_cost_provenance['.$formKey.'][source_ref]','Referencia',$entryValue('source_ref'));
            $provInput('bk_cost_provenance['.$formKey.'][captured_on]','Fecha captura',$entryValue('captured_on'),'date');
            $provInput('bk_cost_provenance['.$formKey.'][note]','Nota',$entryValue('note'));
            echo '</fieldset>';
        }
        $checked=($draft['provisional']??$profit['provisional']??true)===true?' checked':'';
        echo '<input type="hidden" name="bk_cost_provisional" value="0">';
        echo '<label><input type="checkbox" name="bk_cost_provisional" value="1"'.$checked.'> Mantener declaración provisional hasta revisión del operador</label> ';
        submit_button('Validar y guardar declaración','primary','bk_stage2_cost_save',false);
        echo '</form>';
    }

    private static function stage2FilterForm(array $p,array $layers): void
    {
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'">';
        foreach ($p['compare'] as $identity) echo '<input type="hidden" name="bk_stage2_compare[]" value="'.esc_attr($identity).'">';
        echo '<div class="bk-filters">';
        echo '<label for="bk_stage2_layer">Capa Pareto<select id="bk_stage2_layer" name="bk_stage2_layer"><option value="">Todas</option>';
        $layerTotal=count($layers);
        $shownLayers=self::optionSlice($layers);
        $selectedShown=$p['layer']!==null&&array_key_exists($p['layer'],$shownLayers);
        if ($p['layer']!==null&&!$selectedShown) {
            $selectedCount=null;
            foreach ($layers as $layer=>$n) if ((int)$layer===$p['layer']) { $selectedCount=(int)$n; break; }
            echo '<option value="'.(int)$p['layer'].'" selected="selected">Capa Pareto '.(int)$p['layer'].($selectedCount!==null?' ('.number_format($selectedCount,0,',','.').')':'').'</option>';
        }
        foreach ($shownLayers as $layer=>$n) echo '<option value="'.(int)$layer.'"'.selected($p['layer'],(int)$layer,false).'>Capa Pareto '.(int)$layer.'</option>';
        echo '</select></label>';
        echo '<label for="bk_stage2_provider">Proveedor (exacto)<input id="bk_stage2_provider" name="bk_stage2_provider" maxlength="64" value="'.esc_attr($p['provider']).'"></label>';
        echo '</div><button type="submit" name="bk_stage2_filter" value="1" class="button">Filtrar etapa 2</button> <a href="'.esc_url(admin_url('admin.php').'?page='.self::SLUG).'#bk-stage2">Limpiar</a></form>';
        echo self::optionsHint($layerTotal,['page'=>self::SLUG,'bk_stage2_layer'=>$p['layer'],'bk_stage2_provider'=>$p['provider']]);
    }

    private static function stage2List(CommercialStage2Store $store,array $p): void
    {
        if ($p['layer']===null&&$p['provider']==='') return;
        try {
            $rows=$store->listQueue($p['layer'],null,$p['provider']!==''?$p['provider']:null,$p['cursor']!==''?$p['cursor']:null,self::STAGE2_PAGE);
        } catch (\Throwable) { echo '<p role="status">Sin resultados para estos filtros.</p>'; return; }
        if (!$rows) { echo '<p role="status">Sin resultados para estos filtros.</p>'; return; }
        $selected=count($p['compare']);
        $images=self::stage2ListImages($rows);
        echo '<p class="bk-muted">Orden de revisión, no ranking comercial. La cola se ordena por capa Pareto, oportunidad, confianza y riesgo; no es una recomendación de compra.</p>';
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" id="bk-stage2-compare-form">';
        echo '<input type="hidden" name="page" value="'.esc_attr(self::SLUG).'">';
        if ($p['layer']!==null) echo '<input type="hidden" name="bk_stage2_layer" value="'.esc_attr((string)$p['layer']).'">';
        if ($p['provider']!=='') echo '<input type="hidden" name="bk_stage2_provider" value="'.esc_attr($p['provider']).'">';
        if ($p['cursor']!=='') echo '<input type="hidden" name="bk_stage2_cursor" value="'.esc_attr($p['cursor']).'">';
        echo '<fieldset class="bk-compare-field"><legend>Comparar productos (máximo 3)</legend><p class="bk-muted">Marca 2 o 3 identidades. La comparación consulta solo las identidades marcadas, nunca cada fila de la página.</p><div class="bk-product-cards">';
        foreach ($rows as $row) echo self::stage2Card($row,$p,$selected,$images);
        echo '</div><div class="bk-product-actions"><button type="submit" class="button button-primary" name="bk_stage2_compare_submit" value="1">Comparar seleccionados</button>';
        if ($selected) {
            $clear=['page'=>self::SLUG];
            if ($p['layer']!==null) $clear['bk_stage2_layer']=$p['layer'];
            if ($p['provider']!=='') $clear['bk_stage2_provider']=$p['provider'];
            if ($p['cursor']!=='') $clear['bk_stage2_cursor']=$p['cursor'];
            echo ' <a class="button" href="'.esc_url(add_query_arg($clear,admin_url('admin.php')).'#bk-stage2').'">Limpiar comparación</a>';
        }
        echo '</div></fieldset></form>';
        if (count($rows)===self::STAGE2_PAGE) {
            try {
                $cursor=CommercialStage2Store::queueCursorForRow($rows[count($rows)-1]);
                $next=['page'=>self::SLUG,'bk_stage2_cursor'=>$cursor];
                if ($p['layer']!==null) $next['bk_stage2_layer']=$p['layer'];
                if ($p['provider']!=='') $next['bk_stage2_provider']=$p['provider'];
                if ($p['compare']) $next['bk_stage2_compare']=$p['compare'];
                echo '<p><a class="button" href="'.esc_url(add_query_arg($next,admin_url('admin.php')).'#bk-stage2').'">Siguiente página de etapa 2</a></p>';
            } catch (\Throwable) {}
        }
    }

    /** One resolver call for the whole visible page (never per row). */
    private static function stage2ListImages(array $rows): array
    {
        $identities=[];
        foreach ($rows as $row) {
            $identity=is_string($row['identity']??null)?$row['identity']:'';
            if ($identity!=='') $identities[]=$identity;
        }
        return self::productImages($identities);
    }

    /** One queue card. Only fields already present on payload-free queue rows are read. */
    private static function stage2Card(array $row,array $p,int $selected,array $images=[]): string
    {
        $identity=is_string($row['identity']??null)?$row['identity']:'';
        $external=is_string($row['external_id']??null)?$row['external_id']:'';
        $store=is_string($row['store']??null)?$row['store']:'';
        $sku=is_string($row['sku']??null)?$row['sku']:'';
        $provider=is_string($row['provider_key']??null)?$row['provider_key']:'';
        $category=is_string($row['category_key']??null)?$row['category_key']:'';
        $name=$external!==''?'Producto '.$external:'Producto sin identificar';
        $layer=is_int($row['pareto_layer']??null)?$row['pareto_layer']:null;
        $profit=self::stage2Json($row['profitability']??null);
        $base=is_array($profit['base']??null)?$profit['base']:[];
        $baseStatus=is_string($base['status']??null)?$base['status']:'';
        $gates=self::stage2Json($row['gates']??null);
        $gateText=[];
        foreach (['G0','G1','G2'] as $gate) {
            if (array_key_exists($gate,$gates)) $gateText[]=$gate.': '.self::gateShort($gates[$gate]);
        }
        $checked=in_array($identity,$p['compare']??[],true);
        $disabled=!$checked&&$selected>=3;
        $anchor='bk-p-'.substr(hash('sha256',$identity),0,12);
        $detailArgs=['page'=>self::SLUG,'bk_stage2_identity'=>$identity]+self::stage2QueryArgs($p,false);
        $detailUrl=add_query_arg($detailArgs,admin_url('admin.php')).'#bk-stage2';
        $marketArgs=self::stage2QueryArgs(array_merge($p,['identity'=>$identity]));
        $marketUrl=add_query_arg($marketArgs,ObservedMarketEvidence::url($identity));
        $html='<article class="bk-product-card" aria-labelledby="'.$anchor.'">';
        $html.='<div class="bk-product-card__top"><label class="bk-compare-toggle"><input type="checkbox" name="bk_stage2_compare[]" value="'.esc_attr($identity).'"'.($checked?' checked="checked"':'').($disabled?' disabled="disabled"':'').'> <span>'.esc_html($checked?'Seleccionado para comparar':'Comparar').'</span></label>';
        $html.=AdminCharts::badge($layer===null?'Sin capa Pareto':'Capa Pareto '.$layer,$layer===1?'success':'primary');
        $html.='</div>';
        $html.=self::productIdentity([
            'name'=>$name,'seed'=>$identity,'heading_id'=>$anchor,'media_size'=>'list','images'=>$images,
            'chips'=>[
                ['SKU',$sku,'SKU pendiente'],
                ['ID Dropi',$external,'sin dato'],
                ['Proveedor',$provider,'sin dato'],
                ['Tienda',$store,'sin dato'],
                ['Categoría',$category!==''?'Clave '.substr($category,0,12).'…':'','sin dato'],
            ],
            'metrics'=>[
                ['Oportunidad BOS',self::stage2Score($row['opportunity']??null),'Pendiente'],
                ['Confianza BOS',self::stage2Score($row['confidence']??null),'Pendiente'],
                ['Riesgo BOS',self::stage2Score($row['risk']??null),'Pendiente'],
                ['Rentabilidad base',$baseStatus!==''?self::operatorCode($baseStatus):null,'Pendiente'],
                ['Compuertas',$gateText?implode(' · ',$gateText):null,'Pendiente'],
                ['Identidad',$identity!==''?substr($identity,0,12).'…':null,'No disponible'],
            ],
        ]);
        $html.='<p class="bk-muted bk-card-note">Costo declarado, precio sugerido, stock y edad de observación: pendientes del contrato de cola. El nombre publicado tampoco viaja en esta proyección.</p>';
        $html.='<div class="bk-product-actions"><a class="button" href="'.esc_url($detailUrl).'" aria-label="'.esc_attr('Ver detalle de '.$name).'">Ver detalle</a>';
        $html.='<a class="button" href="'.esc_url($marketUrl).'" aria-label="'.esc_attr('Ficha completa de '.$name).'">Ficha completa</a></div></article>';
        return $html;
    }

    private static function gateShort(mixed $value): string
    {
        if (is_bool($value)) return $value?'Elegible en etapa 1':'No elegible en etapa 1';
        if (is_string($value)&&$value!=='') return self::operatorCode($value);
        return 'Pendiente';
    }

    /** Side-by-side view of the 2-3 selected identities; one getResult each. */
    private static function stage2Compare(CommercialStage2Store $store,array $p): void
    {
        $identities=is_array($p['compare']??null)?$p['compare']:[];
        if (!$identities) return;
        echo '<section class="bk-compare" aria-labelledby="bk-compare-title">';
        echo '<h4 id="bk-compare-title">Comparación de productos</h4>';
        $clear=['page'=>self::SLUG];
        if (($p['layer']??null)!==null) $clear['bk_stage2_layer']=$p['layer'];
        if (($p['provider']??'')!=='') $clear['bk_stage2_provider']=$p['provider'];
        if (($p['cursor']??'')!=='') $clear['bk_stage2_cursor']=$p['cursor'];
        echo '<p><a class="button" href="'.esc_url(add_query_arg($clear,admin_url('admin.php')).'#bk-stage2').'">Limpiar comparación</a></p>';
        if (count($identities)===1) { echo '<p role="status">Selecciona al menos 2 productos para comparar.</p></section>'; return; }
        $records=[];
        foreach ($identities as $identity) {
            try { $records[$identity]=$store->getResult($identity); }
            catch (\Throwable) { $records[$identity]=null; }
        }
        echo '<p class="bk-muted">Solo se consultaron las '.esc_html((string)count($identities)).' identidades seleccionadas. La comparación es informativa y no autoriza compras.</p>';
        echo '<div class="bk-scroll" role="region" tabindex="0" aria-label="Comparación de productos de etapa 2"><table class="widefat striped bk-compare-table"><caption class="screen-reader-text">Comparación lado a lado de las identidades seleccionadas</caption><thead><tr><th scope="col">Campo</th>';
        foreach ($identities as $position=>$identity) {
            echo '<th scope="col">'.esc_html('Producto '.($position+1)).'<br><code class="bk-id">'.esc_html(substr($identity,0,12)).'…</code></th>';
        }
        echo '</tr></thead><tbody>';
        $fields=[
            'Identidad'=>static fn(array $r): string => '<code class="bk-id">'.esc_html((string)($r['identity']??'')).'</code>',
            'Producto'=>static fn(array $r): string => esc_html(self::stage2ProductLabel($r)),
            'Precalificación'=>fn(array $r): string => self::stage2ComparePrequal($r,$p),
            'Pareto'=>static fn(array $r): string => self::paretoSummary($r),
            'BOS O'=>static fn(array $r): string => esc_html(self::stage2Score($r['indexes']['O']??$r['opportunity']??null)),
            'BOS C'=>static fn(array $r): string => esc_html(self::stage2Score($r['indexes']['C']??$r['confidence']??null)),
            'BOS R'=>static fn(array $r): string => esc_html(self::stage2Score($r['indexes']['R']??$r['risk']??null)),
            'Compuertas'=>static fn(array $r): string => self::stage2CompareGates($r),
            'Rentabilidad base'=>static fn(array $r): string => self::stage2CompareProfitability($r),
            'Faltantes principales'=>static fn(array $r): string => self::stage2CompareMissing($r),
            'Edad'=>static fn(array $r): string => esc_html('Edad: '.self::observationAge(is_array($r['bos']['raw']??null)?$r['bos']['raw']:[]).' · Observado: '.self::utcStamp($r['bos']['raw']['observed_ts']??null)),
            'Enlaces'=>fn(array $r): string => self::stage2CompareLinks($r,$p),
        ];
        foreach ($fields as $label=>$render) {
            echo '<tr><th scope="row">'.esc_html($label).'</th>';
            foreach ($identities as $identity) {
                $record=$records[$identity];
                echo '<td>'.($record===null?'No encontrado en etapa 2':$render($record)).'</td>';
            }
            echo '</tr>';
        }
        echo '</tbody></table></div></section>';
    }

    private static function stage2ProductLabel(array $record): string
    {
        $bos=is_array($record['bos']??null)?$record['bos']:[];
        $raw=is_array($bos['raw']??null)?$bos['raw']:[];
        $title=is_string($raw['title']??null)?trim($raw['title']):'';
        $sku=is_string($record['sku']??null)&&$record['sku']!==''?$record['sku']:(is_string($bos['sku']??null)?$bos['sku']:'');
        $external=is_string($record['external_id']??null)&&$record['external_id']!==''?$record['external_id']:(is_string($bos['external_id']??null)?$bos['external_id']:'');
        $parts=[];
        if ($title!=='') $parts[]=$title;
        if ($sku!=='') $parts[]='SKU '.$sku;
        if ($external!=='') $parts[]='ID Dropi '.$external;
        return $parts?implode(' · ',$parts):'Producto sin nombre publicado';
    }

    private static function stage2ComparePrequal(array $record,array $p): string
    {
        $status=is_string($record['stage1_status']??null)?$record['stage1_status']:'';
        $evaluation=is_string($record['prequal_evaluation_id']??null)?$record['prequal_evaluation_id']:'';
        $identity=is_string($record['identity']??null)?$record['identity']:'';
        $linkArgs=array_merge(['page'=>self::SLUG,'bk_prequal_identity'=>$identity],self::stage2QueryArgs($p,false));
        $html=AdminCharts::badge($status!==''?self::operatorCode($status):'Pendiente',self::PREQUAL_TONES[$status]??'muted');
        $html.='<br><span class="bk-muted">Evaluación '.esc_html($evaluation!==''?substr($evaluation,0,12).'…':'no disponible').'</span>';
        $html.='<br><a href="'.esc_url(add_query_arg($linkArgs,admin_url('admin.php')).'#bk-prequal').'">Ver precalificación</a>';
        return $html;
    }

    private static function stage2CompareGates(array $record): string
    {
        $gates=is_array($record['gates']??null)?$record['gates']:[];
        $manifest=is_array($record['bos_manifest']??null)?$record['bos_manifest']:[];
        $indexes=is_array($record['indexes']??null)?$record['indexes']:[];
        $parts=[];
        foreach (['G0','G1','G2'] as $gate) {
            if (!array_key_exists($gate,$gates)) { $parts[]=$gate.': Pendiente'; continue; }
            $pres=self::gatePresentation($gate,$gates[$gate],$manifest,$indexes);
            $parts[]=$gate.': '.$pres['label'];
        }
        return esc_html(implode(' · ',$parts));
    }

    private static function stage2CompareProfitability(array $record): string
    {
        $profitability=is_array($record['profitability']??null)?$record['profitability']:[];
        $base=is_array($profitability['base']??null)?$profitability['base']:[];
        $comp=is_array($base['components']??null)?$base['components']:[];
        $status=is_string($base['status']??null)?$base['status']:'';
        $parts=['Estado: '.($status!==''?self::operatorCode($status):'Pendiente')];
        $parts[]='CM_kept: '.self::stage2Money($comp['CM_kept_cop']??null);
        $parts[]='E_CM_ship: '.self::stage2Money($base['E_CM_ship_cop']??$comp['expected_cm_ship_cop']??null);
        $parts[]='CAC_max: '.self::stage2Money($base['CAC_max_cop']??null);
        if (is_int($base['r_star_bps']??null)) $parts[]='r_star: '.self::stage2Bps($base['r_star_bps']);
        return esc_html(implode(' · ',$parts));
    }

    private static function stage2CompareMissing(array $record): string
    {
        $profitability=is_array($record['profitability']??null)?$record['profitability']:[];
        $base=is_array($profitability['base']??null)?$profitability['base']:[];
        $missing=is_array($base['missing_codes']??null)?$base['missing_codes']:[];
        if (!$missing) return 'Sin códigos faltantes.';
        $html='';
        foreach (array_slice($missing,0,3) as $code) {
            $code=(string)$code;
            $html.='<div>'.esc_html(self::operatorCode($code)).self::technicalCode($code).'</div>';
        }
        if (count($missing)>3) $html.='<p class="bk-muted">'.esc_html((string)(count($missing)-3)).' códigos más.</p>';
        return $html;
    }

    private static function stage2CompareLinks(array $record,array $p): string
    {
        $identity=is_string($record['identity']??null)?$record['identity']:'';
        $name=self::stage2ProductLabel($record);
        $detailArgs=['page'=>self::SLUG,'bk_stage2_identity'=>$identity]+self::stage2QueryArgs($p,false);
        $marketArgs=self::stage2QueryArgs(array_merge($p,['identity'=>$identity]));
        $marketUrl=add_query_arg($marketArgs,ObservedMarketEvidence::url($identity));
        return '<a href="'.esc_url(add_query_arg($detailArgs,admin_url('admin.php')).'#bk-stage2').'" aria-label="'.esc_attr('Ver detalle de '.$name).'">Ver detalle</a><br>'
            .'<a href="'.esc_url($marketUrl).'" aria-label="'.esc_attr('Ficha completa de '.$name).'">Ficha completa</a>';
    }

    /**
     * Scoped, self-contained styles: cards stack at 390px, metrics keep a
     * two-column grid, touch targets are 44px and long IDs wrap anywhere.
     */
    private static function stage2Styles(): void
    {
        static $printed=false;
        if ($printed) return;
        $printed=true;
        echo '<style>
#bk-stage2 .bk-product-cards{display:grid;gap:1rem;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));margin:1rem 0}
#bk-stage2 .bk-product-card{display:flex;flex-direction:column;gap:.75rem;min-width:0;padding:1rem;border:1px solid var(--bk-border);border-radius:var(--bk-radius);background:var(--bk-surface)}
#bk-stage2 .bk-product-card__top{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center;justify-content:space-between}
#bk-stage2 .bk-product-head{display:flex;flex-wrap:wrap;gap:.75rem;align-items:flex-start;min-width:0}
#bk-stage2 .bk-product-media{flex:0 0 44px;display:grid;place-items:center;width:44px;height:44px;border-radius:.75rem;background:var(--bk-primary);color:#fff;font-weight:800;letter-spacing:.04em}
#bk-stage2 .bk-product-media.bk-tone-accent{background:var(--bk-accent)}
#bk-stage2 .bk-product-media.bk-tone-success{background:var(--bk-success)}
#bk-stage2 .bk-product-media.bk-tone-warning{background:var(--bk-warning)}
#bk-stage2 .bk-product-media.bk-tone-error{background:var(--bk-error)}
#bk-stage2 .bk-product-media.bk-tone-muted{background:var(--bk-muted)}
#bk-stage2 .bk-product-heading{flex:1;min-width:0}
#bk-stage2 .bk-product-name{margin:0 0 .35rem;font-size:1rem;line-height:1.3;overflow-wrap:anywhere}
#bk-stage2 .bk-chips{display:flex;flex-wrap:wrap;gap:.35rem}
#bk-stage2 .bk-chip{display:inline-flex;gap:.3rem;align-items:baseline;max-width:100%;padding:.15rem .5rem;border:1px solid var(--bk-border);border-radius:999px;background:var(--bk-muted-soft);font-size:.78rem;overflow-wrap:anywhere}
#bk-stage2 .bk-chip__label{font-weight:700;color:var(--bk-primary)}
#bk-stage2 .bk-chip__value{min-width:0;overflow-wrap:anywhere}
#bk-stage2 .bk-chip--missing .bk-chip__value{color:var(--bk-muted);font-style:italic}
#bk-stage2 .bk-metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.5rem .75rem;margin:0}
#bk-stage2 .bk-metric{min-width:0;margin:0}
#bk-stage2 .bk-metric dt{font-size:.72rem;letter-spacing:.05em;text-transform:uppercase;color:var(--bk-muted)}
#bk-stage2 .bk-metric dd{margin:0;font-weight:600;overflow-wrap:anywhere}
#bk-stage2 .bk-product-actions{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}
#bk-stage2 .bk-product-actions .button,#bk-stage2 .bk-product-card .button{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:0 .9rem}
#bk-stage2 .bk-compare-toggle{display:inline-flex;align-items:center;gap:.4rem;min-height:44px;font-weight:600}
#bk-stage2 .bk-compare-toggle input{width:20px;height:20px}
#bk-stage2 .bk-compare-field{border:1px solid var(--bk-border);border-radius:var(--bk-radius);padding:1rem;margin:0 0 1rem}
#bk-stage2 .bk-compare-field legend{padding:0 .35rem;font-weight:700}
#bk-stage2 .bk-scroll[role="region"]:focus-visible{outline:3px solid var(--bk-accent);outline-offset:2px}
#bk-stage2 .bk-id{overflow-wrap:anywhere;word-break:break-word}
#bk-stage2 .bk-technical{margin:.25rem 0;font-size:.8rem}
#bk-stage2 .bk-technical summary{cursor:pointer;color:var(--bk-muted);font-weight:600}
#bk-stage2 .bk-why{border:1px solid var(--bk-border);border-radius:var(--bk-radius);padding:.6rem .8rem;margin:.5rem 0}
#bk-stage2 .bk-why>summary{font-weight:700}
#bk-stage2 .bk-provenance{display:grid;grid-template-columns:max-content 1fr;gap:.25rem .75rem}
#bk-stage2 .bk-provenance dt{font-weight:700}
#bk-stage2 .bk-provenance dd{margin:0;overflow-wrap:anywhere}
#bk-stage2 .bk-stage2-cost-status{border:1px solid var(--bk-border);border-radius:var(--bk-radius);padding:.75rem 1rem;margin:.75rem 0}
#bk-stage2 .bk-stage2-cost-status ul{margin:.35rem 0 .35rem 1.1rem}
#bk-stage2 .bk-stage2-cost-status li{overflow-wrap:anywhere}
#bk-stage2 .bk-stage2-cost-status code{overflow-wrap:anywhere;word-break:break-word}
#bk-stage2 .bk-compare-table th,#bk-stage2 .bk-compare-table td{overflow-wrap:anywhere}
#bk-stage2 .bk-product-figure{display:grid;gap:.4rem;min-width:0;max-width:100%;margin:0}
#bk-stage2 .bk-product-figure img{display:block;max-width:100%;border-radius:.6rem;background:var(--bk-muted-soft);object-fit:cover}
#bk-stage2 .bk-product-figure--list .bk-product-image{width:64px;height:64px}
#bk-stage2 .bk-product-figure--detail{flex:0 0 240px}
#bk-stage2 .bk-product-figure--detail .bk-product-image{width:240px;max-width:100%;height:auto;aspect-ratio:1;object-fit:contain}
#bk-stage2 .bk-product-gallery{display:flex;flex-wrap:wrap;gap:.35rem;margin:0;padding:0;list-style:none}
#bk-stage2 .bk-product-gallery img{width:96px;height:96px}
#bk-stage2 .bk-product-zoom summary{display:flex;align-items:center;min-height:44px;cursor:pointer;color:var(--bk-primary);font-weight:600}
#bk-stage2 .bk-product-zoom img{width:100%;max-width:480px;height:auto}
#bk-stage2 .bk-media-state{margin:.4rem 0 0;font-size:.85rem}
#bk-stage2 .bk-media-state strong{color:var(--bk-warning)}
@media (max-width:640px){
 #bk-stage2 .bk-product-cards{grid-template-columns:1fr}
 #bk-stage2 .bk-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
 #bk-stage2 .bk-product-actions .button{flex:1 1 100%}
 #bk-stage2 .bk-provenance{grid-template-columns:1fr}
}
</style>';
    }

    private static function stage2Detail(CommercialStage2Store $store,array $p): void
    {
        $identity=$p['identity'];
        $record=$store->getResult($identity);
        if ($record===null) { echo '<p class="bk-muted">Sin resultado de etapa 2 almacenado para esta identidad.</p>'; return; }
        $indexes=is_array($record['indexes']??null)?$record['indexes']:[];
        $bos=is_array($record['bos']??null)?$record['bos']:[];
        $raw=is_array($bos['raw']??null)?$bos['raw']:[];
        $manifest=is_array($record['bos_manifest']??null)?$record['bos_manifest']:[];
        $gates=is_array($record['gates']??null)?$record['gates']:[];
        $profitability=is_array($record['profitability']??null)?$record['profitability']:[];
        $base=is_array($profitability['base']??null)?$profitability['base']:[];
        $baseComp=is_array($base['components']??null)?$base['components']:[];
        $baseStatus=is_string($base['status']??null)?$base['status']:'';
        $title=is_string($raw['title']??null)?trim($raw['title']):'';
        $sku=is_string($record['sku']??null)&&$record['sku']!==''?$record['sku']:(is_string($bos['sku']??null)?$bos['sku']:'');
        $external=is_string($record['external_id']??null)&&$record['external_id']!==''?$record['external_id']:(is_string($bos['external_id']??null)?$bos['external_id']:'');
        $storeName=is_string($record['store']??null)&&$record['store']!==''?$record['store']:(is_string($bos['store']??null)?$bos['store']:'');
        $provider=is_string($record['provider_key']??null)?$record['provider_key']:'';
        $categories=is_array($record['categories']??null)?array_values(array_filter(array_map('strval',$record['categories']),static fn(string $c): bool=>$c!=='')):[];
        $warehouse=is_string($raw['warehouse']??null)?$raw['warehouse']:'';
        $name=$title!==''?$title:($sku!==''?$sku:($external!==''?'Producto '.$external:'Producto sin nombre publicado'));
        $acquisition=$baseComp['acquisition_unit_cop']??null;
        $images=self::productImages([$identity]);
        echo self::productIdentity([
            'name'=>$name,'seed'=>$identity,'heading_id'=>'bk-stage2-detail','media_size'=>'detail','images'=>$images,
            'chips'=>[
                ['SKU',$sku,'SKU sin dato'],
                ['ID Dropi',$external,'sin dato'],
                ['Proveedor',$provider,'sin dato'],
                ['Tienda',$storeName,'sin dato'],
                ['Categoría',implode(', ',$categories),'sin dato'],
                ['Bodega',$warehouse,'sin dato'],
            ],
            'metrics'=>[
                ['Costo declarado (no verificado)',is_int($acquisition)?self::stage2Money($acquisition):null,'Pendiente'],
                ['Precio mostrado',is_int($raw['display_price']??null)?self::stage2Money($raw['display_price']):null,'Pendiente'],
                ['Precio sugerido',is_int($raw['suggested_price']??null)?self::stage2Money($raw['suggested_price']):null,'Pendiente'],
                ['Stock reportado',is_int($raw['display_stock']??null)?(string)$raw['display_stock']:null,'Desconocido'],
                ['Edad de observación',self::observationAge($raw),'Desconocido'],
            ],
        ]);
        echo '<div class="bk-scroll" role="region" tabindex="0" aria-label="Resumen de etapa 2"><table class="widefat striped"><caption class="screen-reader-text">Resumen de etapa 2</caption><thead><tr><th scope="col">Campo</th><th scope="col">Valor</th></tr></thead><tbody>';
        echo '<tr><th scope="row">Oportunidad (BOS)</th><td>'.esc_html(self::stage2Score($record['opportunity']??$indexes['O']??null)).'</td></tr>';
        echo '<tr><th scope="row">Confianza (BOS)</th><td>'.esc_html(self::stage2Score($record['confidence']??$indexes['C']??null)).'</td></tr>';
        echo '<tr><th scope="row">Riesgo (BOS)</th><td>'.esc_html(self::stage2Score($record['risk']??$indexes['R']??null)).'</td></tr>';
        echo '<tr><th scope="row">Capa Pareto</th><td>'.self::paretoSummary($record).'</td></tr>';
        echo '<tr><th scope="row">Compuertas</th><td>'.self::gateSummary($gates,$manifest,$indexes).'</td></tr>';
        echo '<tr><th scope="row">Evaluado</th><td>'.esc_html(self::utcStamp($record['evaluated_at']??null)).'</td></tr>';
        echo '</tbody></table></div>';
        self::stage2Why($record,$p);
        if ($profitability) {
            echo '<h4>Rentabilidad por escenario</h4><div class="bk-scroll" role="region" tabindex="0" aria-label="Rentabilidad por escenario"><table class="widefat striped"><caption class="screen-reader-text">Rentabilidad por escenario</caption><thead><tr><th scope="col">Escenario</th><th scope="col">Estado</th><th scope="col">Margen por entregado</th><th scope="col">Margen esperado</th><th scope="col">CAC máximo</th><th scope="col">Rechazo máx. rentable</th></tr></thead><tbody>';
            foreach (self::STAGE2_SCENARIOS as $key=>$label) {
                $sc=is_array($profitability[$key]??null)?$profitability[$key]:null;
                if ($sc===null) continue;
                $comp=is_array($sc['components']??null)?$sc['components']:[];
                $status=is_string($sc['status']??null)?$sc['status']:'';
                echo '<tr><th scope="row">'.esc_html($label).'</th><td>'.esc_html($status!==''?self::operatorCode($status):'Pendiente').self::technicalCode($status!==''?$status:null).'</td>'
                    .'<td>'.esc_html(self::stage2Money($comp['CM_kept_cop']??null)).'</td>'
                    .'<td>'.esc_html(self::stage2Money($sc['E_CM_ship_cop']??$comp['expected_cm_ship_cop']??null)).'</td>'
                    .'<td>'.esc_html(self::stage2Money($sc['CAC_max_cop']??null)).'</td>'
                    .'<td>'.esc_html(self::stage2Bps($sc['r_star_bps']??null)).'</td></tr>';
            }
            echo '</tbody></table></div>';
            $comp=$baseComp;
            if ($comp) {
                echo '<h4>Desglose de costes (escenario base)</h4><ul>';
                foreach (self::STAGE2_COMPONENT_LABELS as $key=>$label) {
                    if (!array_key_exists($key,$comp)) continue;
                    $value=$comp[$key];
                    $text=str_ends_with($key,'_bps')?self::stage2Bps(is_int($value)?$value:null):self::stage2Money(is_int($value)?$value:null);
                    echo '<li>'.esc_html($label).': '.esc_html($text).'</li>';
                }
                echo '</ul>';
            }
            $missing=is_array($base['missing_codes']??null)?$base['missing_codes']:[];
            echo '<h4>Calidad de datos</h4>';
            echo '<p class="bk-muted">Rentabilidad base: '.esc_html($baseStatus!==''?self::operatorCode($baseStatus):'Pendiente').'.</p>';
            if ($missing) {
                echo '<ul>';
                foreach ($missing as $code) { $code=(string)$code; echo '<li>'.esc_html(self::operatorCode($code)).self::technicalCode($code).'</li>'; }
                echo '</ul>';
            } else echo '<p class="bk-muted">Sin códigos faltantes registrados.</p>';
            $bosDetail=is_array($bos['status_detail']??null)?$bos['status_detail']:[];
            $bosMissing=is_array($bosDetail['missing_components']??null)?$bosDetail['missing_components']:[];
            $primary=is_string($bosDetail['primary_class']??null)?$bosDetail['primary_class']:'';
            if ($primary!==''||$bosMissing) {
                echo '<p class="bk-muted">Clasificación BOS: '.esc_html($primary!==''?self::operatorCode($primary):'Pendiente')
                    .($bosMissing?' · Componentes faltantes: '.esc_html(implode(', ',array_map('strval',$bosMissing))):'').'</p>';
            }
        }
        self::stage3Detail($identity);
    }

    // ------------------------------------------------------------------
    // Stage 3 (market evidence): presentation of an operator-completed
    // worksheet. The worksheet arrives through a request-scoped filter;
    // this panel never reads files, queries the network or scores. Every
    // value is escaped and only the contract's human external CTA may
    // render a link.
    // ------------------------------------------------------------------

    private static bool $stage3WorksheetResolved=false;
    /** @var array<string,mixed>|null */
    private static ?array $stage3WorksheetMemo=null;
    private static bool $stage3ReadResolved=false;
    /** @var array{manifests:array<string,array>,pending:list<string>,rejected:list<string>}|null */
    private static ?array $stage3ReadMemo=null;

    /**
     * Request-scoped seam: the completed worksheet is resolved once and
     * reused. No file, option, transient or network access happens here;
     * without an injected worksheet the section stays honestly pending.
     */
    private static function stage3Worksheet(): ?array
    {
        if (self::$stage3WorksheetResolved) return self::$stage3WorksheetMemo;
        self::$stage3WorksheetResolved=true;
        try { $worksheet=function_exists('apply_filters')?apply_filters('bakata_funnel_stage3_worksheet',null):null; }
        catch (\Throwable) { $worksheet=null; }
        self::$stage3WorksheetMemo=is_array($worksheet)?$worksheet:null;
        return self::$stage3WorksheetMemo;
    }

    /**
     * One parse per request: the read contract is memoized, never called
     * per row. An invalid worksheet fails closed (null), not as pending.
     *
     * @return array{manifests:array<string,array>,pending:list<string>,rejected:list<string>}|null
     */
    private static function stage3Read(): ?array
    {
        if (self::$stage3ReadResolved) return self::$stage3ReadMemo;
        self::$stage3ReadResolved=true;
        $worksheet=self::stage3Worksheet();
        if ($worksheet===null) return null;
        // The read contract's reference date is today (UTC): a worksheet
        // dated after it fails closed instead of blessing future evidence.
        try { self::$stage3ReadMemo=Stage3MarketEvidenceContract::manifestsFromWorksheet($worksheet,gmdate('Y-m-d')); }
        catch (\Throwable) { self::$stage3ReadMemo=null; }
        return self::$stage3ReadMemo;
    }

    private static function stage3Detail(string $identity): void
    {
        echo '<h4 id="bk-stage3">Inteligencia de mercado (etapa 3)</h4>';
        $worksheet=self::stage3Worksheet();
        if ($worksheet===null) {
            echo '<p class="bk-muted">'.esc_html('Manifiesto de etapa 3: pendiente').' · '.esc_html('Pendiente · sin manifiesto revisado').'</p>';
            return;
        }
        $read=self::stage3Read();
        if ($read===null) {
            echo '<p role="status">Manifiesto de etapa 3: no disponible · la hoja de evidencia no valida.</p>';
            return;
        }
        if (isset($read['manifests'][$identity])) {
            try { $projection=Stage3MarketEvidenceContract::project($read['manifests'][$identity]); }
            catch (\Throwable) { echo '<p role="status">Evidencia rechazada: el manifiesto no valida</p>'; return; }
            echo self::stage3ManifestHtml($projection);
            return;
        }
        if (in_array($identity,$read['rejected'],true)) {
            echo '<p role="status">Evidencia rechazada: el manifiesto no valida</p>';
            return;
        }
        if (in_array($identity,$read['pending'],true)) {
            echo '<p class="bk-muted">El operador aún no completó la evidencia de este manifiesto.</p><ul class="bk-checklist">';
            $pendingLabel=Stage3MarketEvidenceContract::UI_STATES['not_started']['label'];
            foreach (Stage3MarketEvidenceContract::DIMENSION_LABELS as $label) {
                echo '<li><strong>'.esc_html($label).'</strong>: '.esc_html($pendingLabel).'</li>';
            }
            echo '</ul>';
            return;
        }
        echo '<p class="bk-muted">Pendiente · sin manifiesto revisado</p>';
    }

    private static function stage3PriorityText(mixed $band,?int $layer): string
    {
        $layerText=$layer===null?'Capa Pareto no disponible':'Capa Pareto '.$layer;
        return match ($band) {
            'pareto_1_first'=>$layerText.' · primera prioridad: se investiga primero',
            'remaining_candidate'=>$layerText.' · candidato restante: sigue en la cola, no excluido',
            default=>$layerText.' · prioridad no disponible',
        };
    }

    /** Seven dimensions with their honest state; CTA only for an authorized https human source. */
    private static function stage3DimensionsHtml(mixed $dimensions): string
    {
        if (!is_array($dimensions)) return '';
        $html='<ul class="bk-checklist">';
        foreach ($dimensions as $dimension) {
            if (!is_array($dimension)) continue;
            $label=is_string($dimension['label_es']??null)&&$dimension['label_es']!==''?$dimension['label_es']:'Dimensión';
            $state=is_string($dimension['state_label']??null)&&$dimension['state_label']!==''?$dimension['state_label']:'Pendiente';
            $html.='<li><strong>'.esc_html($label).'</strong>: '.esc_html($state);
            $cta=is_array($dimension['cta']??null)?$dimension['cta']:[];
            $url=is_string($cta['url']??null)?$cta['url']:'';
            if (($cta['mecanismo']??null)==='humano'&&str_starts_with($url,'https://')) {
                $html.=' · <a href="'.esc_url($url).'" rel="noopener noreferrer" target="_blank">Abrir fuente</a>';
            }
            $html.='</li>';
        }
        return $html.'</ul>';
    }

    /** Projection-only rendering: no score, no commercial authorization, escaped fields. */
    private static function stage3ManifestHtml(array $projection): string
    {
        $layer=is_int($projection['pareto_layer']??null)?$projection['pareto_layer']:null;
        $sha=is_string($projection['manifest_sha256']??null)?$projection['manifest_sha256']:'';
        $captured=is_string($projection['captured_on']??null)&&$projection['captured_on']!==''?$projection['captured_on']:'No disponible';
        $operator=is_string($projection['operator_ref']??null)&&$projection['operator_ref']!==''?$projection['operator_ref']:'No disponible';
        $html='<p class="bk-muted">Manifiesto manual revisado por el operador; no produce un puntaje.</p>';
        $html.='<dl class="bk-provenance">';
        $html.='<dt>Prioridad</dt><dd>'.esc_html(self::stage3PriorityText($projection['priority_band']??null,$layer)).'</dd>';
        $html.='<dt>Capturado</dt><dd>'.esc_html($captured).'</dd>';
        $html.='<dt>Operador</dt><dd>'.esc_html($operator).'</dd>';
        $html.='</dl>';
        $html.='<details class="bk-technical"><summary>Trazabilidad</summary><code class="bk-id">'.esc_html($sha!==''?substr($sha,0,12).'…':'No disponible').'</code></details>';
        $html.=self::stage3DimensionsHtml($projection['dimensions']??null);
        $html.='<p class="bk-muted">La autorización comercial siempre es No.</p>';
        return $html;
    }

    // ---- Shared product identity (list + detail) ----------------------

    private const PRODUCT_TONES=['primary','accent','success','warning','error','muted'];

    /**
     * Monogram instead of media. The capture contract carries no image,
     * and (store+external_id) does not resolve to one local attachment
     * reliably: _bakata_dropi_store/_bakata_dropi_source_id can match
     * duplicates, trashed rows or variations, and the store is a display
     * name. No image lookup is made and no Dropi/CDN URL is ever fetched.
     * @return array{0:string,1:string} [letters, tone]
     */
    private static function monogram(?string $name,string $seed): array
    {
        $text=trim((string)$name);
        $letters='';
        if ($text!=='') {
            $ascii=strtr($text,['á'=>'a','à'=>'a','ä'=>'a','â'=>'a','ã'=>'a','å'=>'a','é'=>'e','è'=>'e','ë'=>'e','ê'=>'e','í'=>'i','ì'=>'i','ï'=>'i','î'=>'i','ó'=>'o','ò'=>'o','ö'=>'o','ô'=>'o','õ'=>'o','ú'=>'u','ù'=>'u','ü'=>'u','û'=>'u','ñ'=>'n','ç'=>'c',
                'Á'=>'A','À'=>'A','Ä'=>'A','Â'=>'A','Ã'=>'A','Å'=>'A','É'=>'E','È'=>'E','Ë'=>'E','Ê'=>'E','Í'=>'I','Ì'=>'I','Ï'=>'I','Î'=>'I','Ó'=>'O','Ò'=>'O','Ö'=>'O','Ô'=>'O','Õ'=>'O','Ú'=>'U','Ù'=>'U','Ü'=>'U','Û'=>'U','Ñ'=>'N','Ç'=>'C']);
            $words=preg_split('/[^A-Za-z0-9]+/',$ascii,-1,PREG_SPLIT_NO_EMPTY)?:[];
            foreach ($words as $word) {
                $letters.=strtoupper(substr($word,0,1));
                if (strlen($letters)>=2) break;
            }
            if (strlen($letters)<2&&$words) $letters=strtoupper(substr($words[0],0,2));
        }
        if ($letters==='') $letters='·';
        $hash=(int)hexdec(substr(hash('sha256',$seed),0,7));
        return [$letters,self::PRODUCT_TONES[$hash%count(self::PRODUCT_TONES)]];
    }

    private static function productMedia(?string $name,string $seed): string
    {
        [$letters,$tone]=self::monogram($name,$seed);
        return '<span class="bk-product-media bk-tone-'.$tone.'" aria-hidden="true">'.esc_html($letters).'</span>';
    }

    private const PRODUCT_IMAGE_STATUSES=['available','pending','unavailable'];

    /**
     * Image resolver seam keyed by canonical identity.
     *
     * Shape per identity: ['status'=>'available'|'pending'|'unavailable',
     * 'main'=>?string, 'gallery'=>list<string>, 'alt'=>string]. A ref is
     * either a positive local attachment ID or a site-relative path;
     * absolute, protocol-relative, data: and external URLs are rejected.
     *
     * v3 integration point (A1): when capture contract v3 exposes batched
     * image refs by identity, replace the apply_filters() body with ONE
     * batched read for array_keys($pending) (one query per page, never per
     * row) and keep the same normalized shape. The rendering below already
     * consumes available/pending/unavailable, so nothing else changes.
     *
     * @param list<string> $identities
     * @return array<string,array{status:string,main:?string,gallery:list<string>,alt:string}>
     */
    private static function productImages(array $identities): array
    {
        $pending=[];
        foreach ($identities as $identity) {
            if (!is_string($identity)||preg_match('/\A[a-f0-9]{64}\z/D',$identity)!==1||isset($pending[$identity])) continue;
            $pending[$identity]=['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>''];
        }
        if ($pending===[]) return [];
        // Request-scoped adapter hook: no option, transient or global is written.
        $resolved=function_exists('apply_filters')?apply_filters('bakata_funnel_product_images',[],array_keys($pending)):[];
        return self::normalizeProductImages($pending,$resolved);
    }

    private static function normalizeProductImages(array $pending,mixed $resolved): array
    {
        if (!is_array($resolved)) return $pending;
        foreach ($pending as $identity=>$default) {
            $entry=$resolved[$identity]??null;
            if (!is_array($entry)) continue;
            $status=$entry['status']??null;
            if (!in_array($status,self::PRODUCT_IMAGE_STATUSES,true)) continue;
            $main=self::productImageRef($entry['main']??null);
            $gallery=[];
            foreach (is_array($entry['gallery']??null)?$entry['gallery']:[] as $ref) {
                $url=self::productImageRef($ref);
                if ($url!==null&&$url!==$main&&!in_array($url,$gallery,true)) $gallery[]=$url;
            }
            if ($status==='available'&&$main===null&&$gallery!==[]) $main=array_shift($gallery);
            if ($status==='available'&&$main===null&&$gallery===[]) $status='unavailable';
            $pending[$identity]=[
                'status'=>$status,
                'main'=>$status==='available'?$main:null,
                'gallery'=>$status==='available'?$gallery:[],
                'alt'=>is_string($entry['alt']??null)?trim($entry['alt']):'',
            ];
        }
        return $pending;
    }

    /** Local refs only: positive attachment ID, site-relative path or same-site URL. */
    private static function productImageRef(mixed $ref): ?string
    {
        if (is_int($ref)) $ref=(string)$ref;
        if (!is_string($ref)) return null;
        $ref=trim($ref);
        if ($ref==='') return null;
        if (preg_match('/\A[1-9][0-9]{0,19}\z/D',$ref)===1) {
            if (!function_exists('wp_get_attachment_image_url')) return null;
            try { $url=wp_get_attachment_image_url((int)$ref,'medium'); }
            catch (\Throwable) { return null; }
            return is_string($url)?self::localImageUrl($url):null;
        }
        if (str_starts_with($ref,'/')) return self::localImagePath($ref);
        return self::localImageUrl($ref);
    }

    private static function localImagePath(string $ref): ?string
    {
        if (preg_match('#\A/(?!/)[A-Za-z0-9._~!$&\'()*+,;=:@%/-]*\z#D',$ref)!==1) return null;
        if (preg_match('~(?:^|/)\.\.(?:/|$)~',$ref)===1) return null;
        return $ref;
    }

    /** An absolute URL is accepted only when it points at this site, never a remote host. */
    private static function localImageUrl(string $url): ?string
    {
        $url=trim($url);
        if ($url==='') return null;
        if (str_starts_with($url,'/')) return self::localImagePath($url);
        if (preg_match('#\Ahttps?://#i',$url)!==1) return null;
        if (!function_exists('wp_parse_url')||!function_exists('home_url')) return null;
        $host=strtolower((string)wp_parse_url($url,PHP_URL_HOST));
        $site=strtolower((string)wp_parse_url(home_url('/'),PHP_URL_HOST));
        if ($host===''||$site===''||$host!==$site) return null;
        if (wp_parse_url($url,PHP_URL_USER)!==null||wp_parse_url($url,PHP_URL_PASS)!==null) return null;
        return $url;
    }

    /** @param array{status:string,main:?string,gallery:list<string>,alt:string} $image */
    private static function productImageFor(array $images,string $seed): array
    {
        $image=$images[$seed]??null;
        return is_array($image)?$image:['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>''];
    }

    /** Main slot, gallery and enlarged view; monogram when no image is available. */
    private static function productMediaBlock(array $image,string $name,string $seed,string $size): string
    {
        $status=in_array($image['status']??null,self::PRODUCT_IMAGE_STATUSES,true)?$image['status']:'pending';
        $main=is_string($image['main']??null)?$image['main']:null;
        if ($status!=='available'||$main===null) return self::productMedia($name!==''?$name:'Producto',$seed);
        $alt=trim($name)!==''?trim($name):(is_string($image['alt']??null)?trim($image['alt']):'');
        $dims=$size==='detail'?[240,240]:[64,64];
        $html='<figure class="bk-product-figure bk-product-figure--'.esc_attr($size).'">';
        $html.='<img class="bk-product-image" src="'.esc_url($main).'" alt="'.esc_attr($alt).'" width="'.$dims[0].'" height="'.$dims[1].'" loading="eager" decoding="async">';
        $html.='<details class="bk-product-zoom"><summary>Ampliar imagen</summary><img src="'.esc_url($main).'" alt="'.esc_attr($alt).'" width="480" height="480" loading="lazy" decoding="async"></details>';
        $gallery=is_array($image['gallery']??null)?$image['gallery']:[];
        if ($gallery) {
            $html.='<ul class="bk-product-gallery" aria-label="Imágenes adicionales">';
            foreach ($gallery as $ref) {
                if (!is_string($ref)||$ref==='') continue;
                $html.='<li><img src="'.esc_url($ref).'" alt="'.esc_attr($alt).'" width="96" height="96" loading="lazy" decoding="async"></li>';
            }
            $html.='</ul>';
        }
        return $html.'</figure>';
    }

    /** Honest pending/unavailable line; never a fake placeholder image. */
    private static function productImageState(array $image): string
    {
        $status=$image['status']??null;
        if ($status==='available') return '';
        $unavailable=$status==='unavailable';
        return '<p class="bk-media-state"><strong>'.esc_html($unavailable?'Imagen no disponible':'Imagen pendiente').'</strong> · '
            .esc_html($unavailable?'La captura no entregó una imagen utilizable para este producto.':'El contrato de captura aún no publica imágenes para este producto.').'</p>';
    }

    private static function identityChip(string $label,?string $value,string $missing='sin dato'): string
    {
        $value=is_string($value)?trim($value):'';
        $present=$value!=='';
        return '<span class="bk-chip'.($present?'':' bk-chip--missing').'"><span class="bk-chip__label">'.esc_html($label).'</span> <span class="bk-chip__value">'.esc_html($present?$value:$missing).'</span></span>';
    }

    private static function stage2Metric(string $label,string $value): string
    {
        return '<div class="bk-metric"><dt>'.esc_html($label).'</dt><dd>'.esc_html($value).'</dd></div>';
    }

    /**
     * Shared identity block: monogram or resolved media, wrapped name
     * (never truncated), explicit chips and a two-column metric grid.
     * Unknown values keep their honest placeholder from the caller.
     */
    private static function productIdentity(array $v): string
    {
        $name=is_string($v['name']??null)?trim($v['name']):'';
        $seed=is_string($v['seed']??null)&&$v['seed']!==''?$v['seed']:$name;
        $headingId=is_string($v['heading_id']??null)?$v['heading_id']:'';
        $size=($v['media_size']??null)==='detail'?'detail':'list';
        $image=self::productImageFor(is_array($v['images']??null)?$v['images']:[],$seed);
        $html='<div class="bk-product-head">'.self::productMediaBlock($image,$name,$seed,$size).'<div class="bk-product-heading">';
        $html.='<h4 class="bk-product-name"'.($headingId!==''?' id="'.esc_attr($headingId).'"':'').'>'.esc_html($name!==''?$name:'Producto sin nombre publicado').'</h4>';
        $html.='<div class="bk-chips">';
        foreach ((array)($v['chips']??[]) as $chip) {
            if (!is_array($chip)||count($chip)<2) continue;
            $html.=self::identityChip((string)$chip[0],is_string($chip[1])?$chip[1]:null,(string)($chip[2]??'sin dato'));
        }
        $html.='</div></div></div>';
        $html.=self::productImageState($image);
        $metrics=is_array($v['metrics']??null)?$v['metrics']:[];
        if ($metrics) {
            $html.='<dl class="bk-metrics">';
            foreach ($metrics as $metric) {
                if (!is_array($metric)||count($metric)<2) continue;
                $value=is_string($metric[1])&&$metric[1]!==''?$metric[1]:(string)($metric[2]??'Pendiente');
                $html.=self::stage2Metric((string)$metric[0],$value);
            }
            $html.='</dl>';
        }
        return $html;
    }

    private static function observationAge(array $raw): string
    {
        $age=$raw['age_days']??null;
        if (is_int($age)) return $age.' días';
        $ts=$raw['observed_ts']??null;
        if (is_int($ts)) {
            $days=(int)floor((time()-$ts)/86400);
            return $days<0?'Fecha futura':$days.' días';
        }
        return 'Desconocido';
    }

    // ---- Why is it here? ----------------------------------------------

    private static function stage2Why(array $record,array $p): void
    {
        $bos=is_array($record['bos']??null)?$record['bos']:[];
        $manifest=is_array($record['bos_manifest']??null)?$record['bos_manifest']:[];
        $indexes=is_array($record['indexes']??null)?$record['indexes']:(is_array($bos['indexes']??null)?$bos['indexes']:[]);
        $gates=is_array($record['gates']??null)?$record['gates']:[];
        $identity=is_string($record['identity']??null)?$record['identity']:'';
        echo '<h4>¿Por qué está aquí?</h4>';
        echo '<p class="bk-muted">Trazabilidad de índices BOS, capa Pareto, compuertas y precalificación. Explica el resultado; no es una recomendación comercial.</p>';
        self::stage2WhyBos($bos,$manifest,$indexes);
        self::stage2WhyPareto($record);
        self::stage2WhyGates($gates,$manifest,$indexes);
        self::stage2WhyPrequal($identity,$p);
        self::stage2WhyEvidence($record);
        self::stage2WhyProvenance($record,$manifest);
    }

    private static function stage2WhyBos(array $bos,array $manifest,array $indexes): void
    {
        echo '<h5>Índices BOS y componentes</h5>';
        $groups=['O'=>['Oportunidad',['O1','O2','O3','O4']],'C'=>['Confianza',['C1','C2','C3','C4']],'R'=>['Riesgo',['R2','R3']]];
        foreach ($groups as $key=>[$label,$components]) {
            $reason=$bos['index_reasons'][$key]??null;
            echo '<details class="bk-why"'.($key==='O'?' open':'').'><summary>'.esc_html($label.' '.$key.': '.self::stage2Score($indexes[$key]??null)).'</summary>';
            if (is_string($reason)&&$reason!=='') echo '<p>'.esc_html(self::operatorCode($reason)).' '.self::technicalCode($reason).'</p>';
            echo '<div class="bk-scroll" role="region" tabindex="0" aria-label="'.esc_attr('Componentes del índice '.$key).'"><table class="widefat striped"><caption class="screen-reader-text">'.esc_html('Componentes del índice '.$key).'</caption><thead><tr><th scope="col">Componente</th><th scope="col">Valor</th><th scope="col">Puntaje</th><th scope="col">Base (n)</th><th scope="col">Estado</th></tr></thead><tbody>';
            foreach ($components as $code) {
                $c=is_array($bos['components'][$code]??null)?$bos['components'][$code]:null;
                if ($c===null) {
                    echo '<tr><th scope="row">'.esc_html($code).'</th><td>Pendiente</td><td>Pendiente</td><td>'.esc_html(self::basisN($manifest,$code)).'</td><td>Pendiente del contrato BOS</td></tr>';
                    continue;
                }
                $included=($c['included']??null)===true;
                $reasonCode=is_string($c['reason']??null)?$c['reason']:'';
                $state=$included?($reasonCode==='missing'?'Incluido · valor faltante':'Incluido'):'Excluido';
                if (!$included&&$reasonCode!=='') $state.=': '.self::operatorCode($reasonCode);
                echo '<tr><th scope="row">'.esc_html($code).'</th><td>'.esc_html(self::stage2Scalar($c['raw']??null)).'</td><td>'.esc_html(self::stage2Score($c['score']??null)).'</td><td>'.esc_html(self::basisN($manifest,$code,$c)).'</td><td>'.esc_html($state).($reasonCode!==''?self::technicalCode($reasonCode):'').'</td></tr>';
            }
            echo '</tbody></table></div></details>';
        }
    }

    private static function basisN(array $manifest,string $code,array $component=[]): string
    {
        $n=$component['basis_n']??null;
        if (!is_int($n)) $n=$manifest['basis_n'][$code]??null;
        return is_int($n)?number_format($n,0,',','.'):'No disponible';
    }

    private static function stage2WhyPareto(array $record): void
    {
        echo '<h5>Capa Pareto</h5>';
        $pareto=is_array($record['pareto']??null)?$record['pareto']:[];
        $layer=$record['pareto_layer']??$pareto['layer']??null;
        $stratum=(string)($record['pareto_stratum']??$pareto['stratum']??'');
        $track=(string)($record['pareto_track']??$pareto['track']??'');
        $dominated=($pareto['dominated']??null)===true;
        $reason=is_string($pareto['reason']??null)?$pareto['reason']:'';
        $objectives=is_array($pareto['objectives']??null)?$pareto['objectives']:[];
        $ratio=$objectives['ratio']??null;
        echo '<dl class="bk-metrics">';
        echo self::stage2Metric('Capa Pareto',is_int($layer)?(string)$layer:'Sin capa');
        echo self::stage2Metric('Estrato',$stratum!==''?$stratum:'Sin dato');
        echo self::stage2Metric('Pista',$track!==''?self::operatorCode($track):'Sin dato');
        echo self::stage2Metric('Dominada',$dominated?'Sí':'No');
        echo self::stage2Metric('Monto',self::stage2Money($objectives['amount']??null));
        echo self::stage2Metric('Ratio',is_int($ratio)||is_float($ratio)?number_format($ratio*100,2,',','.').'%':'Pendiente');
        echo self::stage2Metric('Stock',is_int($objectives['stock']??null)?(string)$objectives['stock']:'Desconocido');
        echo '</dl>';
        if ($reason!=='') echo '<p>Motivo sin capa: '.esc_html(self::operatorCode($reason)).' '.self::technicalCode($reason).'</p>';
        echo '<p class="bk-muted">Una capa mayor indica que otra identidad la domina en los objetivos de Pareto; no implica rechazo comercial.</p>';
    }

    private static function stage2WhyGates(array $gates,array $manifest,array $indexes): void
    {
        echo '<h5>Compuertas</h5>';
        foreach (['G0','G1','G2'] as $gate) {
            if (!array_key_exists($gate,$gates)) { echo '<p><strong>'.esc_html($gate).'</strong>: Pendiente</p>'; continue; }
            $pres=self::gatePresentation($gate,$gates[$gate],$manifest,$indexes);
            echo '<p><strong>'.esc_html($gate).'</strong> '.AdminCharts::badge($pres['label'],$pres['tone']).'</p><p class="bk-muted">'.esc_html($pres['detail']).'</p>'.self::technicalCode($pres['code']);
        }
    }

    private static function gatePresentation(string $gate,mixed $value,array $manifest,array $indexes): array
    {
        $gateConfig=is_array($manifest['gate_config']??null)?$manifest['gate_config']:[];
        if ($gate==='G0') {
            if ($value===true) return ['label'=>'Elegible en etapa 1','tone'=>'primary','detail'=>'La identidad cumple la elegibilidad registrada de la etapa 1.','code'=>''];
            if ($value===false) return ['label'=>'No elegible en etapa 1','tone'=>'error','detail'=>'La etapa 1 no la marcó como apta. No se interpreta como recomendación.','code'=>'G0=false'];
            return ['label'=>'Elegibilidad sin dato','tone'=>'warning','detail'=>'La compuerta G0 no trae un valor booleano interpretable.','code'=>''];
        }
        $isConfidence=$gate==='G1';
        $threshold=$gateConfig[$isConfidence?'confidence_floor':'risk_ceiling']??null;
        $thresholdKnown=is_int($threshold)||is_float($threshold);
        $observed=$indexes[$isConfidence?'C':'R']??null;
        $observedText=self::stage2Score($observed);
        $thresholdText=$thresholdKnown?self::stage2Score($threshold):'no configurado';
        $code=is_string($value)?$value:'';
        if ($value==='not_configured'||!$thresholdKnown) {
            return ['label'=>'Umbral sin configurar','tone'=>'warning',
                'detail'=>$gate.' · '.($isConfidence?'confianza':'riesgo').' observado: '.$observedText.' · umbral: '.$thresholdText.'. No se evalúa como aprobado.',
                'code'=>$code];
        }
        if ($value==='fail') {
            if ($observed===null) {
                $detail='No cumple: '.($isConfidence?'confianza':'riesgo').' sin dato · umbral '.$thresholdText.'.';
            } elseif ($isConfidence) {
                $detail='No cumple: confianza '.$observedText.' bajo el mínimo '.$thresholdText.'.';
            } else {
                $detail='No cumple: riesgo '.$observedText.' sobre el techo '.$thresholdText.'.';
            }
            return ['label'=>'No cumple','tone'=>'error','detail'=>$detail,'code'=>$code];
        }
        if ($value==='pass') {
            if ($observed===null) {
                $detail='Dentro del umbral, pero '.($isConfidence?'la confianza':'el riesgo').' no está publicada · umbral '.$thresholdText.'.';
            } elseif ($isConfidence) {
                $detail='Dentro del umbral: confianza '.$observedText.' ≥ mínimo '.$thresholdText.'.';
            } else {
                $detail='Dentro del umbral: riesgo '.$observedText.' ≤ techo '.$thresholdText.'.';
            }
            return ['label'=>'Dentro del umbral','tone'=>'success','detail'=>$detail,'code'=>$code];
        }
        return ['label'=>'Estado no reconocido','tone'=>'warning','detail'=>'El valor de la compuerta no se interpreta.','code'=>$code];
    }

    private static function gateSummary(array $gates,array $manifest,array $indexes): string
    {
        $parts=[];
        foreach (['G0','G1','G2'] as $gate) {
            if (!array_key_exists($gate,$gates)) { $parts[]=$gate.': Pendiente'; continue; }
            $pres=self::gatePresentation($gate,$gates[$gate],$manifest,$indexes);
            $parts[]=$gate.': '.$pres['label'];
        }
        return esc_html(implode(' · ',$parts));
    }

    private static function paretoSummary(array $record): string
    {
        $pareto=is_array($record['pareto']??null)?$record['pareto']:[];
        $layer=$record['pareto_layer']??$pareto['layer']??null;
        $stratum=(string)($record['pareto_stratum']??$pareto['stratum']??'');
        $track=(string)($record['pareto_track']??$pareto['track']??'');
        $dominated=($pareto['dominated']??null)===true;
        $parts=['Capa '.(is_int($layer)?(string)$layer:'sin capa')];
        $parts[]='Estrato '.($stratum!==''?$stratum:'sin dato');
        $parts[]=$track!==''?'Pista: '.self::operatorCode($track):'Pista sin dato';
        $parts[]=$dominated?'Dominada: sí':'Dominada: no';
        return esc_html(implode(' · ',$parts));
    }

    private static function stage2WhyPrequal(string $identity,array $p): void
    {
        echo '<h5>Precalificación</h5>';
        $linkArgs=array_merge(['page'=>self::SLUG,'bk_prequal_identity'=>$identity],self::stage2QueryArgs($p,false));
        $link=add_query_arg($linkArgs,admin_url('admin.php')).'#bk-prequal';
        $row=null;
        try {
            global $wpdb;
            $row=(new CommercialPrequalificationStore($wpdb))->getResult($identity);
        } catch (\Throwable) { $row=null; }
        if ($row===null) {
            echo '<p>Estado de precalificación no disponible para esta identidad.</p>';
        } else {
            $status=(string)($row['status']??'');
            $payload=json_decode((string)($row['record_payload']??''),true);
            $payload=is_array($payload)?$payload:[];
            $primary=(string)($row['primary_reason']??'');
            $primaryLabel=$primary;
            foreach ((array)($payload['reasons']??[]) as $reason) {
                if (is_array($reason)&&($reason['code']??null)===$primary&&is_string($reason['label_es']??null)) { $primaryLabel=$reason['label_es']; break; }
            }
            $rules=(string)($payload['rules_version']??$row['rules_version']??'');
            echo '<p>'.AdminCharts::badge(self::PREQUAL_LABELS[$status]??($status!==''?$status:'Pendiente'),self::PREQUAL_TONES[$status]??'muted')
                .($rules!==''?' '.AdminCharts::badge('Reglas '.$rules,'muted'):'').'</p>';
            echo '<p>Motivo principal: '.esc_html($primary===''?'Sin motivo registrado':$primaryLabel).($primary!==''?self::technicalCode($primary):'').'</p>';
            echo '<p class="bk-muted">Evaluado '.esc_html(self::utcStamp($row['evaluated_at']??null)).' · Observación '.esc_html(self::utcStamp($row['observed_at']??null)).'</p>';
            $detail=is_array($payload['status_detail']??null)?$payload['status_detail']:[];
            foreach (['missing_data'=>'Datos faltantes','confirmed_restriction'=>'Restricción confirmada','unverified_risk'=>'Riesgo sin verificar'] as $class=>$label) {
                $codes=is_array($detail[$class]??null)?$detail[$class]:[];
                if (!$codes) continue;
                echo '<p><strong>'.esc_html($label).'</strong></p><ul>';
                foreach (array_slice($codes,0,5) as $code) {
                    $code=(string)$code;
                    echo '<li>'.esc_html(self::operatorCode($code)).self::technicalCode($code).'</li>';
                }
                if (count($codes)>5) echo '<li class="bk-muted">'.esc_html((string)(count($codes)-5)).' códigos más.</li>';
                echo '</ul>';
            }
        }
        echo '<p><a class="button" href="'.esc_url($link).'">Abrir precalificación de esta identidad</a></p>';
    }

    private static function stage2WhyEvidence(array $record): void
    {
        echo '<h5>Evidencia disponible</h5>';
        $bos=is_array($record['bos']??null)?$record['bos']:[];
        $raw=is_array($bos['raw']??null)?$bos['raw']:[];
        $profitability=is_array($record['profitability']??null)?$record['profitability']:[];
        $base=is_array($profitability['base']??null)?$profitability['base']:[];
        $comp=is_array($base['components']??null)?$base['components']:[];
        $categories=is_array($record['categories']??null)?$record['categories']:[];
        $warehouse=$raw['warehouse']??null;
        $price=$raw['display_price']??null;
        $suggested=$raw['suggested_price']??null;
        $stock=$raw['display_stock']??null;
        $items=[
            ['Precio mostrado',!is_int($price)?'Pendiente':($price>0?'Sí':'No')],
            ['Precio sugerido',!is_int($suggested)?'Pendiente':($suggested>0?'Sí':'No')],
            ['Stock reportado',!is_int($stock)?'Pendiente':($stock>=0?'Sí':'No')],
            ['Categoría',$categories?'Sí':'Pendiente'],
            ['Bodega',is_string($warehouse)&&$warehouse!==''?'Sí':'Pendiente'],
            ['Edad de observación',is_int($raw['age_days']??null)||is_int($raw['observed_ts']??null)?'Sí':'Pendiente'],
            ['Costo de adquisición',is_int($comp['acquisition_unit_cop']??null)?'Sí':'Pendiente'],
            ['Transporte de ida',is_int($comp['outbound_cop']??null)?'Sí':'Pendiente'],
        ];
        echo '<ul class="bk-checklist">';
        foreach ($items as [$label,$state]) {
            echo '<li>'.esc_html($label).': '.AdminCharts::badge($state,$state==='Sí'?'success':($state==='No'?'error':'warning')).'</li>';
        }
        echo '</ul><p class="bk-muted">«Pendiente» significa que el dato no está en el registro; no se interpreta como cero ni como ausencia confirmada.</p>';
    }

    private static function stage2WhyProvenance(array $record,array $manifest): void
    {
        echo '<h5>Procedencia</h5>';
        $bos=is_array($record['bos']??null)?$record['bos']:[];
        $raw=is_array($bos['raw']??null)?$bos['raw']:[];
        $sha=static fn(mixed $v): string => is_string($v)&&$v!==''?substr($v,0,12).'…':'No disponible';
        $items=[
            'Observado'=>self::utcStamp($raw['observed_ts']??null),
            'Evaluado'=>self::utcStamp($record['evaluated_at']??null),
            'Versión BOS'=>is_string($record['bos_version']??null)&&$record['bos_version']!==''?$record['bos_version']:(is_string($manifest['version']??null)?$manifest['version']:'No disponible'),
            'Reglas de precalificación'=>(string)($record['prequal_rules_version']??'No disponible'),
            'Configuración etapa 2'=>$sha($record['stage2_config_sha256']??null),
            'Configuración precalificación'=>$sha($record['prequal_config_sha256']??null),
            'Población'=>$sha($record['population_sha256']??null),
            'Autorización comercial'=>'No',
        ];
        echo '<dl class="bk-provenance">';
        foreach ($items as $label=>$value) echo '<dt>'.esc_html($label).'</dt><dd>'.esc_html($value!==''?$value:'No disponible').'</dd>';
        echo '</dl><p class="bk-muted">Los índices no autorizan compra, publicación ni gasto; la autorización comercial permanece en no.</p>';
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
            self::renderPrequalification();
            self::renderStage2();
            self::renderObservedRanking($now);
            self::renderRecommendationPolicy($now);
            self::renderCommercialFunnel($now);
            $result=VisibleCatalogPanel::observedSearch($filters,$page,$now);
            $page=$result['page'];$pages=$result['pages'];
            $rows=[];$unavailable=[];
            foreach ($result['rows'] as $r) {
                $identity=is_string($r['identity']??null)?$r['identity']:'';
                $market=false;$shipping=false;$acquisition=false;
                try { $market=$identity!==''&&ObservedMarketEvidence::entries($identity)!==[]; } catch (\Throwable) {}
                try {
                    if ($identity!=='') {
                        $cost=ObservedCostReview::current($identity,$now);
                        if ($cost['status']==='recorded') {
                            $shipping=($cost['review']['inputs']['shipping_minor']['value']??null)!==null;
                            $acquisition=($cost['review']['inputs']['supplier_cost_minor']['value']??null)!==null;
                        }
                    }
                } catch (\Throwable) {}
                $candidate=self::observedRowOrUnavailable($r,$now,$market,$shipping,$acquisition);
                if ($candidate['unavailable']??false) $unavailable[]=$candidate;
                else $rows[]=$candidate;
            }
            self::observedFilterForm($filters);
            echo '<p><strong>Candidatos encontrados: '.esc_html((string)$result['total']).'</strong> · 20 por página</p>';
            $review=count(array_filter($rows,static fn($r)=>($r['status']??'')==='review'));
            $pageHint=$unavailable?'Solo esta página · excluye no disponibles':'Solo esta página';
            echo AdminCharts::kpis([
                ['label'=>'Coincidencias con filtros','value'=>(string)$result['total'],'hint'=>'Total del resultado local'],
                ['label'=>'Por investigar','value'=>(string)$review,'hint'=>$pageHint,'tone'=>'primary'],
                ['label'=>'Retener','value'=>(string)(count($rows)-$review),'hint'=>$pageHint,'tone'=>'warning'],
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
            $prequal=[];
            try {
                $prequalStore=new CommercialPrequalificationStore($wpdb);
                foreach ($rows as $r) {
                    $pr=$prequalStore->getResult($r['identity']);
                    if ($pr!==null) $prequal[$r['identity']]=(string)$pr['status'];
                }
            } catch (\Throwable) { $prequal=[]; }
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
                echo '<td><strong>'.esc_html($r['title']).'</strong><br>'.esc_html($r['external_id'].' / '.$r['sku']).'<br>'.esc_html($r['store'].' / '.$r['warehouse']).'</td><td>'.esc_html($number($r['display_price']).' / '.$number($r['suggested_price'])).'</td><td>'.esc_html($number($r['stock'])).'</td><td>'.AdminCharts::badge($r['status']==='review'?'Por investigar':'Retener',$r['status']==='review'?'primary':'warning').(isset($prequal[$r['identity']])?'<br>'.AdminCharts::badge(self::PREQUAL_LABELS[$prequal[$r['identity']]]??$prequal[$r['identity']],self::PREQUAL_TONES[$prequal[$r['identity']]]??'muted'):'').'</td><td><details><summary>Ver motivos y observación</summary><ul>';
                foreach ($r['flags'] as $flag) echo '<li>'.esc_html($labels[$flag]).'</li>';
                echo '</ul><p>UTC: '.esc_html($r['observed_at']).'<br>SHA-256: <code>'.esc_html($r['payload_sha256']).'</code></p><a href="'.esc_url(add_query_arg(['page'=>VisibleCatalogPanel::SLUG,'bk_history'=>$r['identity']],admin_url('admin.php'))).'">Historial de origen</a></details></td><td>'.AdminCharts::badge($presentations[$r['identity']]['label'],$presentations[$r['identity']]['tone']).'<p><a class="button" href="'.esc_url(add_query_arg(array_merge($filters,['bk_observed_page'=>$page]),ObservedMarketEvidence::url($r['identity']))).'">Abrir expediente</a></p></td></tr>';
            }
            foreach ($unavailable as $u) {
                echo '<tr><td colspan="'.($batchOpen?7:6).'"><strong>No disponible</strong> · '.esc_html($u['identity']!==''?'Identidad '.substr($u['identity'],0,12).'…':'Identidad no legible').' · '.esc_html($u['reason']).'</td></tr>';
            }
            if (!$rows&&!$unavailable) echo '<tr><td colspan="6">Sin candidatos observados en esta página.</td></tr>';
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
