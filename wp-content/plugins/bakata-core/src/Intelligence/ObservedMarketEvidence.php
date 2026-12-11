<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Operator-entered market references; no fetching, equivalence approval or commercial actions. */
final class ObservedMarketEvidence
{
    private const ACTION='bakata_observed_market_add';
    private const MAX_TOTAL=100000;
    private const MAX_PER_ID=100;
    public static function register(): void { add_action('admin_post_'.self::ACTION,[self::class,'save']); }
    public static function url(string $id): string {
        return add_query_arg(['page'=>FunnelPanel::SLUG,'bk_research'=>$id],admin_url('admin.php'));
    }
    private static function table(): string {
        global $wpdb;
        $t=$wpdb->prefix.'bakata_observed_market';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$t)) throw new \RuntimeException('Table');
        return $t;
    }
    private static function exists(string $t): bool {
        global $wpdb;
        $exists=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($t)))===$t;
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $exists;
    }
    public static function normalize(array $in): array {
        foreach (['source','title','url','price','availability','notes'] as $k) {
            if (!isset($in[$k]) || !is_string($in[$k])) throw new \InvalidArgumentException('Input');
            if (preg_match('/[\x00-\x1f\x7f]/u',$in[$k])!==0) throw new \InvalidArgumentException('Control');
        }
        $source=trim($in['source']);$title=trim($in['title']);$url=trim($in['url']);$notes=trim($in['notes']);
        if ($source===''||strlen($source)>200||$title===''||strlen($title)>600||strlen($notes)>2000||strlen($url)>1000) throw new \InvalidArgumentException('Length');
        $parts=parse_url($url);
        if (!filter_var($url,FILTER_VALIDATE_URL)||!is_array($parts)||($parts['scheme']??'')!=='https'||isset($parts['user'])||isset($parts['pass'])||isset($parts['query'])||isset($parts['fragment'])||isset($parts['port'])) throw new \InvalidArgumentException('URL');
        $host=strtolower($parts['host']??'');
        if (!preg_match('/\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\z/D',$host)||preg_match('/\.(?:local|internal|localhost|test|invalid|example)\z/D',$host)) throw new \InvalidArgumentException('Host');
        $price=$in['price'];
        if ($price!=='' && (!preg_match('/\A[1-9][0-9]{0,9}\z/D',$price)||(int)$price>1000000000)) throw new \InvalidArgumentException('Price');
        if (!in_array($in['availability'],['unknown','available','unavailable'],true)) throw new \InvalidArgumentException('Availability');
        return ['source'=>$source,'title'=>$title,'url'=>$url,'price_cop'=>$price===''?null:(int)$price,
            'availability'=>$in['availability'],'notes'=>$notes,'equivalence'=>'unreviewed','provenance'=>'operator-entered'];
    }
    public static function record(string $id,string $at,string $digest,array $input,int $actor): string {
        global $wpdb;
        if ($actor<1||!preg_match('/\A[a-f0-9]{64}\z/D',$id)||!preg_match('/\A[a-f0-9]{64}\z/D',$digest)) throw new \InvalidArgumentException('Identity');
        $data=self::normalize($input);
        $t=self::table();$prior=$wpdb->suppress_errors(true);$locked=false;
        $lock='bk_market_'.substr(hash('sha256',DB_NAME.':'.$t),0,48);
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1') throw new \RuntimeException('Busy');
            $locked=true;
            $row=VisibleCatalogPanel::observedLatest($id);
            if (!$row||$row['observed_at']!==$at||!hash_equals($row['digest'],$digest)) throw new \InvalidArgumentException('Observation changed');
            $payload=json_encode($data,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
            $key=hash('sha256',json_encode([$id,$at,$digest,$payload],JSON_THROW_ON_ERROR));
            if (!self::exists($t)) {
                $sql="CREATE TABLE IF NOT EXISTS $t (evidence_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, observation_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, payload LONGTEXT NOT NULL, recorded_at BIGINT UNSIGNED NOT NULL, operator_id BIGINT UNSIGNED NOT NULL, PRIMARY KEY(evidence_id), KEY identity_time(identity,recorded_at)) ENGINE=InnoDB ".$wpdb->get_charset_collate();
                if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
            }
            $engine=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$t),ARRAY_A);
            if (!is_array($engine)||strcasecmp((string)($engine['Engine']??''),'InnoDB')!==0) throw new \RuntimeException('Engine');
            $existing=$wpdb->get_var($wpdb->prepare("SELECT evidence_id FROM $t WHERE evidence_id=%s",$key));
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            if ($existing===$key) return 'replay';
            $total=$wpdb->get_var("SELECT COUNT(*) FROM $t");
            if ($total===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
            $count=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM $t WHERE identity=%s",$id));
            if ($count===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
            if ((int)$total>=self::MAX_TOTAL||(int)$count>=self::MAX_PER_ID) throw new \InvalidArgumentException('Capacity');
            if ($wpdb->insert($t,['evidence_id'=>$key,'identity'=>$id,'observed_at'=>$at,'observation_digest'=>$digest,'payload'=>$payload,'recorded_at'=>time(),'operator_id'=>$actor],['%s','%s','%s','%s','%s','%d','%d'])!==1) throw new \RuntimeException('Write');
            return 'saved';
        } finally {
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock));
            $wpdb->suppress_errors($prior);
        }
    }
    public static function entries(string $id): array {
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$id)) throw new \InvalidArgumentException('Identity');
        global $wpdb;
        $t=self::table();
        if (!self::exists($t)) return [];
        $r=$wpdb->get_results($wpdb->prepare("SELECT observed_at,observation_digest,payload,recorded_at FROM $t WHERE identity=%s ORDER BY recorded_at DESC,evidence_id LIMIT 100",$id),ARRAY_A);
        if (!is_array($r)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $r;
    }
    /** Read-only, CLI-only projection of current manual reference titles. */
    public static function groundingReferences(string $id,string $request,int $now): array {
        if (!defined('WP_CLI') || !WP_CLI) throw new \RuntimeException('CLI only');
        $packet=ObservedResearchRequest::snapshot($id,$now);
        if (!$packet || !hash_equals($packet['request_id'],$request)) throw new \InvalidArgumentException('Stale request');
        $out=[];$seen=[];
        foreach (self::entries($id) as $entry) {
            if ($entry['observed_at']!==$packet['observed_at'] || !hash_equals($packet['observation_digest'],$entry['observation_digest'])) continue;
            $v=json_decode($entry['payload'],true,12,JSON_THROW_ON_ERROR);
            if (($v['provenance']??null)!=='operator-entered' || ($v['equivalence']??null)!=='unreviewed' || !is_string($v['title']??null)) throw new \RuntimeException('Reference provenance');
            if (isset($seen[$v['title']])) continue;
            $seen[$v['title']]=true;
            $out[]=['observed_at'=>$entry['observed_at'],'observation_digest'=>$entry['observation_digest'],'title'=>$v['title'],'provenance'=>'operator-entered'];
            if (count($out)===3) break;
        }
        return $out;
    }
    private static function post(string $k): string {
        if (!isset($_POST[$k])||!is_string($_POST[$k])||strlen($_POST[$k])>5000) throw new \InvalidArgumentException('Input');
        return wp_unslash($_POST[$k]);
    }
    public static function save(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
        check_admin_referer(self::ACTION);
        $id='';
        try {
            $id=self::post('identity');
            $in=[];foreach (['source','title','url','price','availability','notes'] as $k) $in[$k]=self::post($k);
            $result=self::record($id,self::post('observed_at'),self::post('digest'),$in,get_current_user_id());
        } catch (\InvalidArgumentException|\JsonException) { $result='invalid'; }
        catch (\Throwable) { $result='unavailable'; }
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$id)) wp_die('Candidato inválido.','',['response'=>400]);
        wp_safe_redirect(add_query_arg('bk_result',$result,self::url($id)),303);exit;
    }
    /** Counts only references bound to the exact observation. No implied market equivalence. */
    public static function referenceSummary(array $row,array $entries): array
    {
        $current=0;
        foreach ($entries as $entry) {
            if ($entry['observed_at']===$row['observed_at'] && hash_equals($row['digest'],$entry['observation_digest'])) ++$current;
        }
        return ['current'=>$current,'historical'=>count($entries)-$current];
    }

    /** Current manual reference quality, not verified market coverage or equivalence.
     * Group exact stored URLs; multiple versions of the same listing are not independent evidence. */
    public static function referenceQuality(array $row,array $entries): array
    {
        if (count($entries)>self::MAX_PER_ID) throw new \InvalidArgumentException('Reference limit');
        $listings=[];$hosts=[];$current=0;$historical=0;
        foreach ($entries as $entry) {
            if ($entry['observed_at']!==$row['observed_at'] || !hash_equals($row['digest'],$entry['observation_digest'])) {
                ++$historical;continue;
            }
            ++$current;
            $v=json_decode($entry['payload'],true,12,JSON_THROW_ON_ERROR);
            if (!is_array($v) || ($v['provenance']??null)!=='operator-entered' || ($v['equivalence']??null)!=='unreviewed'
                || !is_string($v['url']??null) || !array_key_exists('price_cop',$v)
                || ($v['price_cop']!==null && (!is_int($v['price_cop']) || $v['price_cop']<1 || $v['price_cop']>1000000000))
                || !in_array($v['availability']??null,['unknown','available','unavailable'],true))
                throw new \RuntimeException('Reference quality');
            // Reuse the write-side URL policy; never fetch or resolve the URL.
            $normalized=self::normalize(['source'=>$v['source']??null,'title'=>$v['title']??null,
                'url'=>$v['url'],'price'=>$v['price_cop']===null?'':(string)$v['price_cop'],
                'availability'=>$v['availability'],'notes'=>$v['notes']??null]);
            if ($normalized['url']!==$v['url']) throw new \RuntimeException('Reference URL');
            $url=$v['url'];$host=strtolower((string)parse_url($url,PHP_URL_HOST));
            $hosts[$host]=true;
            $listing=$listings[$url]??['prices'=>[],'availability'=>[]];
            if ($v['price_cop']!==null) $listing['prices'][$v['price_cop']]=true;
            if ($v['availability']!=='unknown') $listing['availability'][$v['availability']]=true;
            $listings[$url]=$listing;
        }
        $priced=0;$availability=0;$conflicting=0;
        foreach ($listings as $listing) {
            if (count($listing['prices'])===1) ++$priced;
            if (count($listing['availability'])===1) ++$availability;
            if (count($listing['prices'])>1 || count($listing['availability'])>1) ++$conflicting;
        }
        return ['current'=>$current,'historical'=>$historical,'listings'=>count($listings),
            'hosts'=>count($hosts),'price_reported'=>$priced,'availability_reported'=>$availability,
            'conflicting'=>$conflicting];
    }

    /** Presentation only. Production callers cannot read or inject fixture receipts. */
    public static function automatedMarketMarkup(?array $receipt=null): string
    {
        $h='<section class="bk-card" id="bk-product-market-auto"><h3>Investigación determinista de mercado</h3>';
        if ($receipt===null) {
            return $h.AdminCharts::badge('Integración operativa no habilitada','muted')
                .'<p>Las consultas automáticas y la recepción comercial de evidencia todavía no están habilitadas. Las referencias manuales conservan su procedencia y revisión independiente.</p></section>';
        }
        // Never expose the disposable receipt archive in the browser or production.
        ObservedMarketReturn::fixtureOperator();
        if (($receipt['schema']??null)!=='bakata-fixture-market-receipt-v1'
            ||($receipt['fixture_only']??null)!==true
            ||!in_array($receipt['state']??null,['current-fixture','historical-fixture'],true))
            throw new \InvalidArgumentException('Fixture presentation');
        foreach (['commercial_authorized','dispatch_authorized','spend_authorized','persistence_authorized'] as $flag)
            if (($receipt[$flag]??null)!==false) throw new \InvalidArgumentException('Fixture authority');
        $e=$receipt['evidence'];
        $labels=['ok'=>'Respuesta recibida','blocked'=>'Fuente bloqueada','http_error'=>'Error HTTP',
            'unparseable'=>'Respuesta no interpretable','unconfirmed'=>'Resultado incierto','not-attempted'=>'No intentada'];
        $h.=AdminCharts::badge('SOLO PRUEBAS · NO ES EVIDENCIA COMERCIAL','warning')
            .'<p>'.esc_html($receipt['state']==='current-fixture'?'Vinculada a la observación actual de prueba.':'Histórica · no corresponde a la observación vigente de prueba.')
            .' No acredita equivalencia, cobertura, demanda ni disponibilidad real.</p>';
        $h.='<details class="bk-dossier-disclosure" id="bk-market-fixture-trace"><summary>Trazabilidad del recibo de prueba</summary><dl class="bk-detail-facts">';
        foreach (['Solicitud'=>$e['binding']['request_id'],'Observación UTC'=>$e['binding']['observed_at'],
            'SHA-256 observación'=>$e['binding']['observation_digest'],'Lote'=>$e['batch_id'],
            'Recepción UTC'=>gmdate('Y-m-d H:i:s',$receipt['accepted_at']),
            'SHA-256 proyección'=>$receipt['payload_sha256'],'SHA-256 primer paquete'=>$receipt['first_envelope_payload_sha256']] as $k=>$v)
            $h.='<div><dt>'.esc_html($k).'</dt><dd>'.esc_html($v).'</dd></div>';
        $h.='</dl></details>';
        foreach ($e['slots'] as $slot) {
            $state=$slot['state'];
            if (!isset($labels[$state])) throw new \InvalidArgumentException('Fixture slot');
            $h.='<details class="bk-dossier-disclosure"><summary>'.esc_html($slot['source'].' · '.$labels[$state]).'</summary>';
            if ($slot['returned']===null) $h.='<p>Sin conteo confirmado; no se puede concluir ausencia de competidores.</p>';
            elseif ($state==='ok') $h.='<p>'.esc_html((string)$slot['returned']).' resultados devueltos · '.esc_html((string)count($slot['references'])).' referencias probables. Una respuesta vacía no demuestra ausencia de mercado.</p>';
            else $h.='<p>Sin referencias utilizables de esta respuesta; no implica ausencia de mercado.</p>';
            if ($slot['journal_receipt_sha256']!==null)
                $h.='<p class="bk-muted">Recibo del journal: <code>'.esc_html($slot['journal_receipt_sha256']).'</code></p>';
            if ($slot['references']!==[]) {
                $h.='<div class="bk-scroll"><table class="widefat striped"><thead><tr><th scope="col">Referencia de prueba</th><th scope="col">Precio declarado</th><th scope="col">Disponibilidad reportada</th><th scope="col">Equivalencia</th></tr></thead><tbody>';
                foreach ($slot['references'] as $ref) {
                    $minor=$ref['price_minor'];
                    $price=$minor===null?'Desconocido':($ref['currency']==='COP'
                        ?number_format(intdiv($minor,100),0,',','.').','.str_pad((string)($minor%100),2,'0',STR_PAD_LEFT).' COP'
                        :(string)$minor.' unidades menores · moneda sin verificar');
                    $availability=$ref['available']===null?'Desconocida':($ref['available']?'Disponible (declarada)':'No disponible (declarada)');
                    // Fixture URLs are text, not navigable external links.
                    $h.='<tr><td>'.esc_html($ref['title']).'<br>'.esc_html($ref['url']).'</td><td>'.esc_html($price)
                        .'</td><td>'.esc_html($availability).'</td><td>Sin confirmar</td></tr>';
                }
                $h.='</tbody></table></div>';
            }
            $h.='</details>';
        }
        return $h.'</section>';
    }

    private static function qualityMarkup(array $row,array $entries): string
    {
        $h='<section class="bk-card" id="bk-product-reference-quality"><h3>Calidad de evidencia de mercado</h3>';
        try {
            $q=self::referenceQuality($row,$entries);
            $h.=AdminCharts::kpis([
                ['label'=>'Anuncios por URL exacta','value'=>(string)$q['listings'],'hint'=>'Referencias de la observación actual'],
                ['label'=>'Dominios observados','value'=>(string)$q['hosts'],'hint'=>'No acredita vendedores independientes'],
                ['label'=>'Precio declarado sin discrepancia','value'=>$q['price_reported'].' / '.$q['listings'],'hint'=>'COP manual, sin verificación'],
                ['label'=>'Disponibilidad declarada sin discrepancia','value'=>$q['availability_reported'].' / '.$q['listings'],'hint'=>'No confirma stock'],
                ['label'=>'Anuncios con discrepancias','value'=>(string)$q['conflicting'],'hint'=>'Precio o disponibilidad contradictorios','tone'=>$q['conflicting']?'warning':'muted'],
            ]);
            $h.='<p class="bk-muted">Se excluyen '.$q['historical'].' registros históricos; '.$q['current'].' registros actuales agrupados por URL exacta. Las URL alternativas pueden corresponder al mismo anuncio. Equivalencia, demanda y cobertura de mercado siguen sin verificar. No se calculan precios recomendados ni márgenes.</p>';
        } catch (\Throwable) { $h.='<p role="status">Calidad de evidencia no disponible.</p>'; }
        return $h.'</section>';
    }

    /** Read-only progress across the existing commercial lifecycle. No state transition. */
    public static function dossierProgress(array $row,array $candidate,array $entries,?array $research=null,bool $costPanel=false): array
    {
        if (($candidate['identity']??null)!==$row['identity']
            || ($candidate['observed_at']??null)!==$row['observed_at']
            || !hash_equals($row['digest'],$candidate['payload_sha256']??''))
            throw new \InvalidArgumentException('Dossier observation mismatch');
        $state=FunnelPanel::researchPresentation($research['request']??null,$research['attempt']??null,$research['available']??false);
        try {
            $q=self::referenceQuality($row,$entries);
            $market=$q['listings']===0?'Sin comparables actuales':($q['conflicting']>0?'Referencias con discrepancias':'Referencias manuales por validar');
            $marketTone=$q['listings']===0?'muted':'warning';
        } catch (\Throwable) { $market='Evidencia no disponible';$marketTone='muted'; }
        $review=$candidate['status']==='review';
        return [
            ['label'=>'Observación del proveedor','value'=>$review?'Por investigar':'Retenida','tone'=>$review?'primary':'warning','anchor'=>'bk-product-origin'],
            ['label'=>'Investigación','value'=>$state['label'],'tone'=>$state['tone'],'anchor'=>'bk-product-research'],
            ['label'=>'Mercado y equivalencia','value'=>$market,'tone'=>$marketTone,'anchor'=>'bk-product-reference-quality'],
            ['label'=>'Evaluación económica','value'=>$costPanel?'Consultar revisión y cálculo':'Sin evaluación vinculada','tone'=>'muted','anchor'=>$costPanel?'bk-cost-review':'bk-product-economics'],
            ['label'=>'Decisión y experimentación','value'=>'Sin autorización comercial','tone'=>'warning','anchor'=>'bk-product-decision'],
            ['label'=>'Rendimiento','value'=>'Sin resultados vinculados','tone'=>'muted','anchor'=>'bk-product-decision'],
        ];
    }

    private static function progressMarkup(array $row,array $candidate,array $entries,?array $research,bool $costPanel): string
    {
        $h='<section class="bk-card" id="bk-product-progress"><h3>Estado del expediente</h3><p class="bk-muted">Estados de esta observación exacta, no etapas aprobadas ni avance porcentual.</p><ul class="bk-dossier-status-grid">';
        foreach (self::dossierProgress($row,$candidate,$entries,$research,$costPanel) as $stage)
            $h.='<li><a href="#'.esc_attr($stage['anchor']).'">'.esc_html($stage['label']).'</a>'.AdminCharts::badge($stage['value'],$stage['tone']).'</li>';
        return $h.'</ul></section>';
    }

    /** Pure presentation of an observed candidate. Missing facts remain explicitly unknown. */
    public static function productOverview(array $row,array $c,array $entries,?array $research=null,bool $costPanel=false): string
    {
        $references=self::referenceSummary($row,$entries);
        $number=static fn($n):string=>$n===null?'Desconocido':number_format($n,0,',','.');
        $labels=FunnelPanel::observedFlagLabels();
        $local=(new \DateTimeImmutable($c['observed_at']))->setTimezone(new \DateTimeZone('America/Bogota'))->format('d/m/Y H:i:s');
        $held=$c['status']!=='review';
        $h='<section class="bk-card bk-product-detail" id="bk-product-origin" aria-label="Ficha integral de producto"><div class="bk-section-heading"><div><p class="bk-eyebrow-dark">EXPEDIENTE COMERCIAL · OBSERVACIÓN LOCAL</p><h2>'.esc_html($c['title']).'</h2>'
            .'<p class="bk-muted">ID '.esc_html($c['external_id']).' · SKU '.esc_html($c['sku']!==''?$c['sku']:'Sin dato').'</p></div>'
            .AdminCharts::badge($held?'Retener para revisión':'Por investigar',$held?'warning':'primary').'</div>';
        $h.=AdminCharts::kpis([
            ['label'=>'Precio mostrado','value'=>$number($c['display_price']),'hint'=>'Moneda no certificada'],
            ['label'=>'Precio sugerido','value'=>$number($c['suggested_price']),'hint'=>'No es precio de venta aprobado'],
            ['label'=>'Stock reportado','value'=>$number($c['stock']),'hint'=>'No garantiza disponibilidad','tone'=>$c['stock']===null?'muted':($c['stock']===0?'warning':'primary')],
            ['label'=>'Referencias actuales','value'=>(string)$references['current'],'hint'=>'Sin equivalencia confirmada'],
        ]);
        $h.='<details id="bk-product-provenance" class="bk-dossier-disclosure"><summary>Origen e historial de la observación</summary><dl class="bk-detail-facts">';
        foreach (['Tienda'=>$c['store'],'Categoría'=>$c['category'],'Bodega'=>$c['warehouse'],'Captura Colombia'=>$local] as $label=>$value) {
            $h.='<div><dt>'.esc_html($label).'</dt><dd>'.esc_html($value!==''?$value:'Sin dato').'</dd></div>';
        }
        $h.='</dl><div class="bk-product__actions"><a class="button" href="'.esc_url(add_query_arg(['page'=>VisibleCatalogPanel::SLUG,'bk_history'=>$c['identity']],admin_url('admin.php'))).'">Historial del producto</a></div></details></section>';
        $h.='<nav class="bk-detail-nav" aria-label="Secciones del expediente"><a href="#bk-product-origin">Origen</a><a href="#bk-product-research">Investigación IA</a><a href="#bk-product-reference-quality">Calidad de evidencia</a><a href="#bk-product-market-auto">Investigación de mercado</a><a href="#'.($costPanel?'bk-cost-review':'bk-product-economics').'">Evaluación económica</a><a href="#bk-product-decision">Decisión</a><a href="#bk-product-references">Referencias ('.esc_html((string)count($entries)).')</a><a href="#bk-product-add-reference">Registrar referencia</a></nav>';
        $h.=self::progressMarkup($row,$c,$entries,$research,$costPanel);
        $h.='<div class="bk-grid"><section class="bk-card" id="bk-product-decision"><h3>Preparación comercial</h3>'.AdminCharts::badge('Sin autorización comercial','warning')
            .'<p>'.($held?'Actualiza o revisa la observación antes de solicitar investigación.':'Completa y valida evidencia antes de decidir una prueba.').'</p>'
            .'<ul class="bk-evidence-checklist">';
        foreach ($c['flags'] as $flag) {
            $h.='<li><span class="bk-evidence-checklist__mark" aria-hidden="true">!</span><span>'.esc_html($labels[$flag]??$flag).'</span></li>';
        }
        $h.='</ul></section><section class="bk-card" id="bk-product-economics"><h3>Rentabilidad y demanda</h3>'.AdminCharts::badge('Sin verificación comercial','warning').'<details class="bk-dossier-disclosure"><summary>Datos pendientes de verificación</summary><dl class="bk-detail-facts">';
        foreach (['Costo de adquisición','Costo de envío','Margen / contribución','CPA de equilibrio','Demanda validada'] as $label) {
            $h.='<div><dt>'.esc_html($label).'</dt><dd>Sin verificar</dd></div>';
        }
        $h.='</dl><p class="bk-muted">No se estiman métricas a partir de precios mostrados ni de referencias sin equivalencia confirmada. Los expedientes económicos archivados requieren un vínculo de procedencia verificado; no se enlazan por nombre o SKU.</p></details></section></div>';
        return $h.self::qualityMarkup($row,$entries).self::automatedMarketMarkup();
    }

    public static function render(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        global $wpdb;
        $id=isset($_GET['bk_research'])&&is_string($_GET['bk_research'])?wp_unslash($_GET['bk_research']):'';
        echo '<div class="bk-product__actions" id="bk-dossier-actions"><a class="button" href="'.esc_url(FunnelPanel::returnUrl()).'">Volver al embudo</a> <a class="button" href="'.esc_url(add_query_arg(array_merge(VisibleCatalogPanel::sharedFilters(FunnelPanel::observedFilters()),['page'=>VisibleCatalogPanel::SLUG]),admin_url('admin.php'))).'">Volver al catálogo</a></div>';
        $prior=$wpdb->suppress_errors(true);
        try {
            $row=VisibleCatalogPanel::observedLatest($id);
            if (!$row) { echo '<p>Candidato no encontrado.</p>'; return; }
            $c=FunnelPanel::observedCandidate($row,time());
            $entries=self::entries($id);
            $research=ObservedResearchRequest::dossierContext($row);
            echo self::productOverview($row,$c,$entries,$research,true);
            ObservedResearchRequest::render($row,$c,$research);
            require_once __DIR__.'/VisibleCatalogResearch.php';
            VisibleCatalogResearch::renderGuide($c['title']);
            require_once __DIR__.'/VisibleTrendRadar.php';
            VisibleTrendRadar::render($row);
            ObservedCostReviewPanel::render($row,$c,time());
            echo '<section class="bk-card" id="bk-product-add-reference"><h2>Registrar referencia de mercado</h2><p>Referencias manuales sin equivalencia confirmada. No se consulta ninguna URL desde el servidor ni se calculan márgenes o demanda.</p>';
            $messages=['saved'=>'Referencia guardada.','replay'=>'La referencia ya estaba guardada.','invalid'=>'Datos inválidos, cupo agotado o la observación cambió. Revisa el formulario.','unavailable'=>'No se confirmó el guardado.'];
            $result=isset($_GET['bk_result'])&&is_string($_GET['bk_result'])?$_GET['bk_result']:'';
            if(isset($messages[$result])) echo '<p role="status">'.esc_html($messages[$result]).'</p>';
            echo '<details class="bk-dossier-disclosure" id="bk-product-reference-editor"'.(isset($messages[$result])?' open':'').'><summary>Agregar referencia a esta observación</summary><p>Observación UTC: '.esc_html($c['observed_at']).' · '.($c['status']==='review'?'Por investigar':'Retener para revisión').'</p>';
            echo '<form class="bk-reference-form" method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
            foreach (['action'=>self::ACTION,'identity'=>$id,'observed_at'=>$row['observed_at'],'digest'=>$row['digest']] as $k=>$value)
                echo '<input type="hidden" name="'.esc_attr($k).'" value="'.esc_attr($value).'">';
            wp_nonce_field(self::ACTION);
            echo '<p><label>Fuente / tienda <input required name="source" maxlength="100"></label></p><p><label>Nombre del anuncio <input required name="title" maxlength="300" class="regular-text"></label></p><p><label>URL pública HTTPS, sin parámetros <input required type="url" name="url" maxlength="1000" class="regular-text"></label></p><p><label>Precio observado COP (opcional, entero sin separadores) <input type="number" min="1" max="1000000000" name="price"></label></p><p><label>Disponibilidad informada <select name="availability"><option value="unknown">Desconocida</option><option value="available">Disponible</option><option value="unavailable">Agotado</option></select></label></p><p><label>Notas de comparación, tamaño, modelo o variante<br><textarea name="notes" maxlength="1000" rows="3" class="large-text"></textarea></label></p>';
            submit_button('Guardar referencia de mercado');
            $summary=self::referenceSummary($row,$entries);
            echo '</form></details></section><section class="bk-card" id="bk-product-references"><h2>Referencias registradas ('.esc_html((string)count($entries)).')</h2><p>La fecha es la del registro manual, no una certificación de la consulta externa.</p>'
                .AdminCharts::kpis([['label'=>'Vinculadas a captura actual','value'=>(string)$summary['current'],'hint'=>'Sin equivalencia confirmada'],['label'=>'Históricas','value'=>(string)$summary['historical'],'hint'=>'Corresponden a otras observaciones','tone'=>'muted']])
                .'<div class="bk-scroll"><table class="widefat striped"><thead><tr><th>Fuente / anuncio</th><th>Precio COP</th><th>Disponibilidad</th><th>Observación vinculada</th><th>Equivalencia y notas</th></tr></thead><tbody>';
            foreach ($entries as $entry) {
                $v=json_decode($entry['payload'],true,12,JSON_THROW_ON_ERROR);
                echo '<tr><td>'.esc_html($v['source'].' · '.$v['title']).'<br><a href="'.esc_url($v['url'],['https']).'" target="_blank" rel="noopener noreferrer">Abrir referencia</a></td><td>'.esc_html($v['price_cop']===null?'Desconocido':number_format($v['price_cop'],0,',','.')).'</td><td>'.esc_html(['unknown'=>'Desconocida','available'=>'Disponible','unavailable'=>'Agotado'][$v['availability']]).'</td><td>'.esc_html($entry['observed_at']).'<br>'.esc_html($entry['observed_at']===$row['observed_at']&&hash_equals($entry['observation_digest'],$row['digest'])?'Actual':'Anterior').'<br>Registro UTC: '.esc_html(gmdate('Y-m-d H:i:s',(int)$entry['recorded_at'])).'</td><td>Sin confirmar<br>'.esc_html($v['notes']).'</td></tr>';
            }
            if (!$entries) echo '<tr><td colspan="5">Sin referencias todavía.</td></tr>';
            echo '</tbody></table></div></section>';
        } catch (\Throwable) { echo '<p role="status">Expediente no disponible.</p>'; }
        finally { $wpdb->suppress_errors($prior); }
    }
}
