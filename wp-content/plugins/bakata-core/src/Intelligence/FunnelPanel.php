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
            'notice'=>sanitize_key($get('bk_stage2_notice'))];
    }

    private static function stage2Money(mixed $v): string
    {
        return is_int($v)?'COP '.number_format($v,0,',','.'):($v===null?'Pendiente':'—');
    }

    private static function stage2Score(mixed $v): string
    {
        return is_int($v)||is_float($v)?number_format((float)$v,2,',','.'):($v===null?'—':'—');
    }

    private static function stage2Bps(mixed $v): string
    {
        return is_int($v)?number_format($v/100,2,',','.').'%':'Pendiente';
    }

    private static function renderStage2(): void
    {
        global $wpdb;
        $p=self::stage2Params();
        echo '<section class="bk-card" id="bk-stage2"><details class="bk-dossier-disclosure"'.(($p['layer']!==null||$p['identity']!==''||$p['provider']!==''||$p['notice']!=='')?' open':'').'><summary><h3>Rentabilidad y oportunidad (etapa 2)</h3></summary><p>Rentabilidad esperada y Opportunity Score deterministas sobre los aptos de la etapa 1, con la configuración comercial registrada. No autoriza compras, publicación ni gasto; ningún resultado se presenta como utilidad neta.</p>';
        try {
            if (!class_exists(CommercialStage2Store::class)) {
                echo AdminCharts::emptyState('Etapa 2 no disponible en este release','El motor de rentabilidad aún no está instalado en esta versión.');
            } else {
                $store=new CommercialStage2Store($wpdb);
                if ($p['notice']==='saved') echo AdminCharts::notice('success','Configuración comercial guardada.');
                elseif ($p['notice']==='invalid') echo AdminCharts::notice('error','Configuración inválida: no se guardó ningún cambio.');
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
                if ($p['identity']!=='') self::stage2Detail($store,$p['identity']);
            }
        } catch (\Throwable) { echo '<p role="status">Rentabilidad etapa 2 no disponible.</p>'; }
        echo '</details></section>';
    }

    private static function stage2ConfigForm(CommercialStage2Store $store): void
    {
        if (!current_user_can('manage_options')) return;
        $cfg=method_exists($store,'loadConfig')?$store->loadConfig():null;
        if (!is_array($cfg)) $cfg=method_exists($store,'defaultConfig')?$store->defaultConfig():[];
        $json=json_encode($cfg,JSON_PRETTY_PRINT|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE);
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="action" value="bakata_stage2_save_config">';
        wp_nonce_field('bakata_stage2_save_config');
        echo '<div class="bk-filters"><label for="bk_stage2_config">Configuración comercial (JSON)<textarea id="bk_stage2_config" name="config" class="widefat" rows="10">'.esc_textarea(is_string($json)?$json:'{}').'</textarea></label></div>';
        echo '<p class="bk-muted">Valores null = pendiente de configuración. La validación formal la aplica el motor; si es inválida no se guarda ningún cambio.</p>';
        submit_button('Guardar configuración comercial','secondary','bk_stage2_save',false);
        echo '</form>';
    }

    private static function stage2CostDeclarationForm(CommercialStage2Store $store): void
    {
        if (!current_user_can('manage_options')) return;
        $cfg=CommercialStage2Store::loadConfig()??CommercialStage2Store::defaultConfig();
        $profit=is_array($cfg['profitability']??null)?$cfg['profitability']:CommercialProfitability::defaultConfig();
        $provenance=CommercialStage2Store::loadCostProvenance();
        $input=static function(string $name,string $label,mixed $value,string $unit=''): void {
            echo '<label>'.esc_html($label).' <input type="number" min="0" step="1" name="'.esc_attr($name).'" value="'.esc_attr($value===null?'':(string)$value).'">'.($unit!==''?' <span class="bk-muted">'.esc_html($unit).'</span>':'').'</label> ';
        };
        $provInput=static function(string $name,string $label,mixed $value,string $type='text'): void {
            echo '<label>'.esc_html($label).' <input type="'.esc_attr($type).'" name="'.esc_attr($name).'" maxlength="160" value="'.esc_attr(is_string($value)?$value:'').'"></label> ';
        };
        $provValue=static function(string $key,array $provenance,string $field): string {
            $value=$provenance[$key][$field]??'';
            return is_string($value)?$value:'';
        };
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'" class="bk-card bk-product-filters" id="bk-stage2-cost-declaration">';
        echo '<input type="hidden" name="action" value="'.esc_attr(CommercialStage2Store::COST_ADMIN_POST_ACTION).'">';
        wp_nonce_field(CommercialStage2Store::COST_NONCE_ACTION);
        echo '<h4>Declaración estructurada de costes</h4><p class="bk-muted">Cada valor debe ser declarado por el operador. Las tarifas verificadas requieren referencia y fecha; las estimaciones y supuestos se conservan etiquetados. Un campo vacío permanece pendiente y no se transforma en cero.</p>';
        echo '<fieldset><legend>Adquisición y plataforma</legend><label>Modo <select name="bk_costs[acquisition][mode]"><option value="unknown"'.selected($profit['acquisition']['mode']??'unknown','unknown',false).'>Desconocido</option><option value="sale_price_payable"'.selected($profit['acquisition']['mode']??'unknown','sale_price_payable',false).'>Sale price pagadero</option></select></label> ';
        $input('bk_costs[acquisition][platform_fee_pct_bps]','Fee plataforma',''.($profit['acquisition']['platform_fee_pct_bps']??''),'bps; 250 = 2,50%');
        $input('bk_costs[acquisition][platform_fee_fixed_cop]','Fee plataforma fijo',$profit['acquisition']['platform_fee_fixed_cop']??null,'COP');
        echo '</fieldset>';
        echo '<fieldset><legend>Mensajería por defecto</legend>';
        foreach (['outbound_cop'=>'Flete salida','return_freight_cop'=>'Flete devolución','cod_fixed_cop'=>'Recaudo COD fijo','insurance_cop'=>'Seguro'] as $field=>$label) {
            $input('bk_costs[logistics][default]['.$field.']',$label,$profit['logistics']['default'][$field]??null,'COP');
        }
        $input('bk_costs[logistics][default][cod_pct_bps]','Recaudo COD (%)',$profit['logistics']['default']['cod_pct_bps']??null,'bps; 250 = 2,50%');
        echo '</fieldset>';
        echo '<fieldset><legend>Embalaje, prepago y gateway</legend>';
        $input('bk_costs[handling][packaging_cop]','Embalaje',$profit['handling']['packaging_cop']??null,'COP');
        $input('bk_costs[handling][handling_cop]','Manipulación',$profit['handling']['handling_cop']??null,'COP');
        $input('bk_costs[prepaid_mix_bps]','Mezcla prepago',$profit['prepaid_mix_bps']??null,'bps; 10000 = 100%');
        $gateway=$profit['gateway']??null;
        $input('bk_costs[gateway][pct_bps]','Gateway (%)',is_array($gateway)?($gateway['pct_bps']??null):null,'bps');
        $input('bk_costs[gateway][fixed_cop]','Gateway fijo',is_array($gateway)?($gateway['fixed_cop']??null):null,'COP');
        echo '</fieldset>';
        foreach (['conservative'=>'Conservador','base'=>'Base','favorable'=>'Favorable'] as $scenario=>$label) {
            echo '<fieldset><legend>Escenario '.esc_html($label).' <span class="bk-muted">(supuesto, no medición)</span></legend>';
            $input('bk_costs[scenarios]['.$scenario.'][refusal_bps]','Rechazo r',$profit['scenarios'][$scenario]['refusal_bps']??null,'bps');
            $input('bk_costs[scenarios]['.$scenario.'][return_bps]','Devolución q',$profit['scenarios'][$scenario]['return_bps']??null,'bps');
            $input('bk_costs[scenarios]['.$scenario.'][cac_cop_per_dispatched]','CAC por despachado',$profit['scenarios'][$scenario]['cac_cop_per_dispatched']??null,'COP');
            $input('bk_costs[scenarios]['.$scenario.'][recovery_pct_bps]','Recuperación',$profit['scenarios'][$scenario]['recovery_pct_bps']??null,'bps');
            echo '</fieldset>';
        }
        $warehouses=json_encode($profit['logistics']['by_warehouse']??[],JSON_PRETTY_PRINT|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE|JSON_FORCE_OBJECT);
        $unitCosts=json_encode($profit['acquisition_unit_costs_cop']??[],JSON_PRETTY_PRINT|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE|JSON_FORCE_OBJECT);
        echo '<label>Bodegas con tabla completa (JSON avanzado)<textarea class="widefat" rows="4" name="bk_cost_warehouses_json">'.esc_textarea(is_string($warehouses)?$warehouses:'{}').'</textarea></label>';
        echo '<label>Costes de adquisición por identity/external_id (JSON avanzado)<textarea class="widefat" rows="4" name="bk_cost_unit_costs_json">'.esc_textarea(is_string($unitCosts)?$unitCosts:'{}').'</textarea></label>';
        echo '<h4>Procedencia por grupo</h4><p class="bk-muted">Use <code>Tarifa verificada</code> solo con una referencia privada opaca (documento, carpeta o ticket; sin URL, espacios ni datos personales) y fecha de captura. Esto etiqueta evidencia; no la autentica ni consulta la fuente.</p>';
        foreach (CommercialCostDeclaration::groups() as $group) {
            $key=$group['key'];
            $formKey=str_replace('.','_',$key);
            $currentClass=$provenance[$key]['class']??'';
            echo '<fieldset><legend>'.esc_html($group['label']).'</legend><p class="bk-muted">'.esc_html($group['help']).'</p>';
            echo '<label>Clase <select name="bk_cost_provenance['.esc_attr($formKey).'][class]"><option value="">No declarada</option>';
            foreach (CommercialCostDeclaration::CLASSES as $class) echo '<option value="'.esc_attr($class).'"'.selected($currentClass,$class,false).'>'.esc_html(CommercialCostDeclaration::CLASS_LABELS[$class]).'</option>';
            echo '</select></label> ';
            $provInput('bk_cost_provenance['.$formKey.'][source_ref]','Referencia',$provValue($key,$provenance,'source_ref'));
            $provInput('bk_cost_provenance['.$formKey.'][captured_on]','Fecha captura',$provValue($key,$provenance,'captured_on'),'date');
            $provInput('bk_cost_provenance['.$formKey.'][note]','Nota',$provValue($key,$provenance,'note'));
            echo '</fieldset>';
        }
        $checked=($profit['provisional']??true)===true?' checked':'';
        echo '<input type="hidden" name="bk_cost_provisional" value="0">';
        echo '<label><input type="checkbox" name="bk_cost_provisional" value="1"'.$checked.'> Mantener declaración provisional hasta revisión del operador</label> ';
        submit_button('Validar y guardar declaración','primary','bk_stage2_cost_save',false);
        echo '</form>';
    }

    private static function stage2FilterForm(array $p,array $layers): void
    {
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters">';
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
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Resultados de etapa 2</caption><thead><tr><th scope="col">Producto</th><th scope="col">Capa Pareto</th><th scope="col">Oportunidad</th><th scope="col">Confianza</th><th scope="col">Riesgo</th><th scope="col">Rentabilidad (base)</th><th scope="col">Detalle</th></tr></thead><tbody>';
        foreach ($rows as $row) {
            $record=is_array($row['record_payload']??null)?$row['record_payload']:(is_string($row['record_payload']??null)?json_decode($row['record_payload'],true):[]);
            $record=is_array($record)?$record:[];
            $profit=is_array($row['profitability']??null)?$row['profitability']:(is_string($row['profitability']??null)?json_decode($row['profitability'],true):[]);
            $baseStatus=is_array($profit)&&is_array($profit['base']??null)?(string)($profit['base']['status']??''):'';
            $badge=$baseStatus==='computed'
                ?AdminCharts::badge('Calculada','success')
                :AdminCharts::badge('Datos insuficientes','warning');
            $detailArgs=['page'=>self::SLUG,'bk_stage2_identity'=>(string)($row['identity']??'')];
            if ($p['layer']!==null) $detailArgs['bk_stage2_layer']=$p['layer'];
            if ($p['provider']!=='') $detailArgs['bk_stage2_provider']=$p['provider'];
            $detailUrl=add_query_arg($detailArgs,admin_url('admin.php')).'#bk-stage2';
            echo '<tr><td>'.esc_html((string)($record['sku']??'Sin SKU')).' · '.esc_html((string)($record['store']??'')).'<br><span class="bk-muted">'.esc_html(implode(', ',array_map('strval',is_array($record['categories']??null)?$record['categories']:[]))).'</span></td>'
                .'<td>'.esc_html(($row['pareto_layer']??null)!==null?(string)(int)$row['pareto_layer']:'—').'</td>'
                .'<td>'.esc_html(self::stage2Score($row['opportunity']??null)).'</td>'
                .'<td>'.esc_html(self::stage2Score($row['confidence']??null)).'</td>'
                .'<td>'.esc_html(self::stage2Score($row['risk']??null)).'</td>'
                .'<td>'.$badge.'</td>'
                .'<td><a href="'.esc_url($detailUrl).'">Ver detalle</a></td></tr>';
        }
        echo '</tbody></table></div>';
        if (count($rows)===self::STAGE2_PAGE) {
            try {
                $cursor=CommercialStage2Store::queueCursorForRow($rows[count($rows)-1]);
                $next=['page'=>self::SLUG,'bk_stage2_cursor'=>$cursor];
                if ($p['layer']!==null) $next['bk_stage2_layer']=$p['layer'];
                if ($p['provider']!=='') $next['bk_stage2_provider']=$p['provider'];
                echo '<p><a class="button" href="'.esc_url(add_query_arg($next,admin_url('admin.php')).'#bk-stage2').'">Siguiente página de etapa 2</a></p>';
            } catch (\Throwable) {}
        }
    }

    private static function stage2Detail(CommercialStage2Store $store,string $identity): void
    {
        $record=$store->getResult($identity);
        if ($record===null) { echo '<p class="bk-muted">Sin resultado de etapa 2 almacenado para esta identidad.</p>'; return; }
        $indexes=is_array($record['indexes']??null)?$record['indexes']:[];
        $bos=is_array($record['bos']??null)?$record['bos']:[];
        $gates=is_array($record['gates']??null)?$record['gates']:[];
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Detalle de etapa 2</caption><thead><tr><th scope="col">Campo</th><th scope="col">Valor</th></tr></thead><tbody>';
        echo '<tr><th scope="row">Producto</th><td>'.esc_html((string)($record['sku']??'Sin SKU')).' · '.esc_html((string)($record['store']??'')).' · '.esc_html(implode(', ',array_map('strval',is_array($record['categories']??null)?$record['categories']:[]))).'</td></tr>';
        echo '<tr><th scope="row">Oportunidad (BOS)</th><td>'.esc_html(self::stage2Score($record['opportunity']??$indexes['O']??null)).'</td></tr>';
        echo '<tr><th scope="row">Confianza (BOS)</th><td>'.esc_html(self::stage2Score($record['confidence']??$indexes['C']??null)).'</td></tr>';
        echo '<tr><th scope="row">Riesgo (BOS)</th><td>'.esc_html(self::stage2Score($record['risk']??$indexes['R']??null)).'</td></tr>';
        echo '<tr><th scope="row">Capa Pareto</th><td>'.esc_html(($record['pareto_layer']??null)!==null?(string)(int)$record['pareto_layer']:'—').' · '.esc_html((string)($record['pareto_stratum']??'')).' · '.esc_html((string)($record['pareto_track']??'')).'</td></tr>';
        foreach (['G0','G1','G2'] as $gate) {
            if (array_key_exists($gate,$gates)) {
                $gv=$gates[$gate];
                $gateLabels=['pass'=>'Pasa','fail'=>'No pasa','not_configured'=>'Sin configurar'];
                $text=is_bool($gv)?($gv?'Pasa':'No pasa'):($gateLabels[(string)$gv]??(string)$gv);
                echo '<tr><th scope="row">Compuerta '.$gate.'</th><td>'.esc_html($text).'</td></tr>';
            }
        }
        echo '<tr><th scope="row">Evaluado</th><td>'.esc_html(gmdate('Y-m-d H:i:s',(int)($record['evaluated_at']??0))).' UTC</td></tr>';
        echo '</tbody></table></div>';
        $profitability=is_array($record['profitability']??null)?$record['profitability']:[];
        if ($profitability) {
            echo '<h4>Rentabilidad por escenario</h4><div class="bk-scroll"><table class="widefat striped"><thead><tr><th scope="col">Escenario</th><th scope="col">Estado</th><th scope="col">Margen por entregado</th><th scope="col">Margen esperado</th><th scope="col">CAC máximo</th><th scope="col">Rechazo máx. rentable</th></tr></thead><tbody>';
            foreach (self::STAGE2_SCENARIOS as $key=>$label) {
                $sc=is_array($profitability[$key]??null)?$profitability[$key]:null;
                if ($sc===null) continue;
                $comp=is_array($sc['components']??null)?$sc['components']:[];
                $computed=($sc['status']??'')==='computed';
                echo '<tr><th scope="row">'.esc_html($label).'</th><td>'.esc_html($computed?'Calculada':'Datos insuficientes').'</td>'
                    .'<td>'.esc_html(self::stage2Money($comp['CM_kept_cop']??null)).'</td>'
                    .'<td>'.esc_html(self::stage2Money($sc['E_CM_ship_cop']??$comp['expected_cm_ship_cop']??null)).'</td>'
                    .'<td>'.esc_html(self::stage2Money($sc['CAC_max_cop']??null)).'</td>'
                    .'<td>'.esc_html(self::stage2Bps($sc['r_star_bps']??null)).'</td></tr>';
            }
            echo '</tbody></table></div>';
            $base=is_array($profitability['base']??null)?$profitability['base']:[];
            $comp=is_array($base['components']??null)?$base['components']:[];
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
            echo '<p class="bk-muted">Rentabilidad base: '.esc_html(($base['status']??'')==='computed'?'Calculada':'Datos insuficientes').($missing?' · Faltantes: '.esc_html(implode(', ',array_map('strval',$missing))):' · Sin códigos faltantes.').'</p>';
            $bosDetail=is_array($bos['status_detail']??null)?$bos['status_detail']:[];
            $bosMissing=is_array($bosDetail['missing_components']??null)?$bosDetail['missing_components']:[];
            if (($bosDetail['primary_class']??'')!==''||$bosMissing) {
                echo '<p class="bk-muted">BOS: '.esc_html((string)($bosDetail['primary_class']??'')).' · Componentes faltantes: '.esc_html(implode(', ',array_map('strval',$bosMissing))).'</p>';
            }
        }
        echo '<p class="bk-muted">Referencia de datos: etapa 2 sobre precalificación · Autorización comercial: '.esc_html(($record['commercial_authorized']??false)===true?'sí':'no').'.</p>';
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
