<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Local intent ledger only. No worker, dispatch, AWS access or model invocation. */
final class ObservedResearchRequest
{
    private const ACTION='bakata_observed_research_request';
    public const BATCH_ACTION='bakata_observed_research_batch';
    public const BATCH_MAX=20;
    private const CAPACITY=10000;
    private const STATE='pending_integration';
    public static function register(): void {
        add_action('admin_post_'.self::ACTION,[self::class,'save']);
        add_action('admin_post_'.self::BATCH_ACTION,[self::class,'saveBatch']);
    }
    private static function table(): string {
        global $wpdb;
        $t=$wpdb->prefix.'bakata_observed_research';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$t)) throw new \RuntimeException('Table');
        return $t;
    }
    private static function exists(string $t): bool {
        global $wpdb;
        $exists=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($t)))===$t;
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $exists;
    }
    private static function key(string $id,string $at,string $digest): string {
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$id)||!preg_match('/\A[a-f0-9]{64}\z/D',$digest)
            ||!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$at)) throw new \InvalidArgumentException('Observation');
        return hash('sha256',json_encode(['observed-research-intent-v1',$id,$at,$digest],JSON_THROW_ON_ERROR));
    }
    public static function request(string $id,string $at,string $digest,int $actor,int $now): string {
        global $wpdb;
        if ($actor<1) throw new \InvalidArgumentException('Actor');
        $key=self::key($id,$at,$digest);
        $t=self::table();$prior=$wpdb->suppress_errors(true);$locked=false;
        $lock='bk_research_'.substr(hash('sha256',DB_NAME.':'.$t),0,48);
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1') throw new \RuntimeException('Busy');
            $locked=true;
            $row=VisibleCatalogPanel::observedLatest($id);
            if (!$row||$row['observed_at']!==$at||!hash_equals($row['digest'],$digest)) throw new \InvalidArgumentException('Observation changed');
            $c=FunnelPanel::observedCandidate($row,$now);
            if ($c['status']!=='review'||$c['commercial_authorized']!==false) throw new \InvalidArgumentException('Ineligible');
            if (!self::exists($t)) {
                $sql="CREATE TABLE IF NOT EXISTS $t (request_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, observation_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, state VARCHAR(32) NOT NULL, requested_at BIGINT UNSIGNED NOT NULL, operator_id BIGINT UNSIGNED NOT NULL, PRIMARY KEY(request_id), KEY identity_time(identity,requested_at)) ENGINE=InnoDB ".$wpdb->get_charset_collate();
                if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
            }
            $engine=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$t),ARRAY_A);
            if (!is_array($engine)||strcasecmp((string)($engine['Engine']??''),'InnoDB')!==0) throw new \RuntimeException('Engine');
            $existing=$wpdb->get_var($wpdb->prepare("SELECT request_id FROM $t WHERE request_id=%s",$key));
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            if ($existing===$key) return 'replay';
            $n=$wpdb->get_var("SELECT COUNT(*) FROM $t");
            if ($n===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
            if ((int)$n>=self::CAPACITY) throw new \InvalidArgumentException('Capacity');
            if ($wpdb->insert($t,['request_id'=>$key,'identity'=>$id,'observed_at'=>$at,'observation_digest'=>$digest,'state'=>self::STATE,'requested_at'=>$now,'operator_id'=>$actor],['%s','%s','%s','%s','%s','%d','%d'])!==1) throw new \RuntimeException('Write');
            return 'saved';
        } finally {
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock));
            $wpdb->suppress_errors($prior);
        }
    }
    /** Validate the complete selection before writing any intent. Each identity
     * is unique in a batch and bound to the exact observation shown to the operator. */
    public static function batchSelection(mixed $selection): array {
        if (!is_array($selection)||!array_is_list($selection)||count($selection)<1||count($selection)>self::BATCH_MAX)
            throw new \InvalidArgumentException('Selection');
        $items=[];
        foreach ($selection as $token) {
            if (!is_string($token)||strlen($token)!==154) throw new \InvalidArgumentException('Selection');
            $parts=explode('|',$token);
            if (count($parts)!==3) throw new \InvalidArgumentException('Selection');
            [$id,$at,$digest]=$parts;
            self::key($id,$at,$digest);
            if (isset($items[$id])) throw new \InvalidArgumentException('Duplicate identity');
            $items[$id]=[$id,$at,$digest];
        }
        return array_values($items);
    }
    /** Independent, idempotent local writes, not an atomic batch or a dispatch.
     * Stop after an unconfirmed write; never retry it implicitly. */
    public static function requestBatch(mixed $selection,int $actor,callable $clock): array {
        if ($actor<1) throw new \InvalidArgumentException('Actor');
        $items=self::batchSelection($selection);
        $result=['saved'=>0,'replay'=>0,'invalid'=>0,'unconfirmed'=>0,'not_attempted'=>0];
        foreach ($items as $i=>[$id,$at,$digest]) {
            try {
                $state=self::request($id,$at,$digest,$actor,$clock());
                if (!in_array($state,['saved','replay'],true)) throw new \RuntimeException('Unknown result');
                $result[$state]++;
            } catch (\InvalidArgumentException|\JsonException) { $result['invalid']++; }
            catch (\Throwable) {
                $result['unconfirmed']++;
                $result['not_attempted']=count($items)-$i-1;
                break;
            }
        }
        return $result;
    }
    private static function batchReceiptKey(string $id,int $actor): string {
        return 'bk_research_batch_'.$actor.'_'.$id;
    }
    public static function saveBatch(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
        check_admin_referer(self::BATCH_ACTION);
        $actor=get_current_user_id();
        try { $result=self::requestBatch($_POST['bk_selection']??null,$actor,static fn():int=>time()); }
        catch (\InvalidArgumentException) { wp_die('Selecciona de 1 a 20 observaciones distintas y válidas.','',['response'=>400]); return; }
        $receipt=bin2hex(random_bytes(16));
        // Only counts are stored, scoped to the authenticated operator.
        $saved=set_transient(self::batchReceiptKey($receipt,$actor),$result,600);
        wp_safe_redirect(add_query_arg('bk_batch_receipt',$saved?$receipt:'unavailable',FunnelPanel::returnUrl()),303);exit;
    }
    public static function renderBatchReceipt(): void {
        $id=$_GET['bk_batch_receipt']??null;
        if (!is_string($id)) return;
        $result=preg_match('/\A[a-f0-9]{32}\z/D',$id)?get_transient(self::batchReceiptKey($id,get_current_user_id())):false;
        $labels=['saved'=>'Registradas','replay'=>'Ya existentes','invalid'=>'No elegibles, cambiadas o sin cupo','unconfirmed'=>'Sin confirmación','not_attempted'=>'No intentadas'];
        if (!is_array($result)||array_keys($result)!==array_keys($labels)) {
            echo '<p role="status">Resumen del lote no disponible; consulta el estado de cada observación antes de volver a solicitar.</p>';
            return;
        }
        echo '<section class="bk-card" id="bk-research-batch-receipt" aria-label="Resultado del lote"><h3>Resultado del lote local</h3><ul>';
        foreach ($labels as $key=>$label) echo '<li>'.esc_html($label).': <strong>'.esc_html((string)$result[$key]).'</strong></li>';
        echo '</ul><p>Las solicitudes registradas no se han enviado. Si hubo un resultado sin confirmación, revisa los expedientes antes de repetir.</p></section>';
    }
    public static function current(string $id,string $at,string $digest): ?array {
        global $wpdb;
        $key=self::key($id,$at,$digest);$t=self::table();
        if (!self::exists($t)) return null;
        $r=$wpdb->get_row($wpdb->prepare("SELECT request_id,state,requested_at FROM $t WHERE request_id=%s",$key),ARRAY_A);
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        if ($r!==null&&$r['state']!==self::STATE) throw new \RuntimeException('Unknown state');
        return $r;
    }
    /** Bounded read-only lookup of requests matching the exact current observations. */
    public static function pageRequests(array $candidates): array {
        if (count($candidates)>20) throw new \InvalidArgumentException('Page size');
        if (!$candidates) return [];
        global $wpdb;
        $keys=[];
        foreach ($candidates as $c) $keys[self::key($c['identity'],$c['observed_at'],$c['payload_sha256'])]=$c['identity'];
        $t=self::table();
        if (!self::exists($t)) return [];
        $placeholders=implode(',',array_fill(0,count($keys),'%s'));
        $rows=$wpdb->get_results($wpdb->prepare("SELECT request_id,state,requested_at FROM $t WHERE request_id IN ($placeholders)",...array_keys($keys)),ARRAY_A);
        if (!is_array($rows)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        $out=[];
        foreach ($rows as $row) {
            if (!isset($keys[$row['request_id']])||$row['state']!==self::STATE) throw new \RuntimeException('Unknown request');
            $out[$keys[$row['request_id']]]=$row;
        }
        return $out;
    }
    /** Local worker preparation only; not a BBA input or a dispatch API. */
    public static function snapshot(string $id,int $now): ?array {
        if (!defined('WP_CLI') || !WP_CLI) throw new \RuntimeException('CLI only');
        $row=VisibleCatalogPanel::observedLatest($id);
        if (!$row) return null;
        $intent=self::current($id,$row['observed_at'],$row['digest']);
        if (!$intent || (int)$intent['requested_at']>$now
            || FunnelPanel::observedCandidate($row,$now)['status']!=='review') return null;
        return ['schema'=>'bakata-local-research-snapshot-v1','request_id'=>$intent['request_id'],
            'identity'=>$id,'observed_at'=>$row['observed_at'],'observation_digest'=>$row['digest'],
            'requested_at'=>(int)$intent['requested_at'],'payload'=>$row['payload'],
            'commercial_authorized'=>false,'dispatch_authorized'=>false];
    }
    /** Advisory private CLI plan. A page is a bounded scan, not a lease or a
     * global pending count. Never reserve, send, or expose product payloads. */
    public static function pilotPlan(int $page,int $now): array {
        if (!defined('WP_CLI')||!WP_CLI||get_current_user_id()<1||!current_user_can(AdminPanel::CAPABILITY))
            throw new \RuntimeException('Authorized CLI operator required');
        if ($page<1||$page>5000) throw new \InvalidArgumentException('Page');
        global $wpdb;
        $prior=$wpdb->suppress_errors(true);
        try {
            $result=VisibleCatalogPanel::observedSearch(['bk_status'=>'review'],$page,$now);
            $candidates=[];
            foreach ($result['rows'] as $row) {
                $candidate=FunnelPanel::observedCandidate($row,$now);
                if ($candidate['status']!=='review') throw new \RuntimeException('Eligibility changed');
                $candidates[]=$candidate;
            }
            $requests=self::pageRequests($candidates);
            $attempts=ObservedResearchAttempt::pageAttempts(array_column($requests,'request_id'));
            $pending=[];$counts=['no_request'=>0,'already_attempted'=>0,'changed'=>0,'pending'=>0];
            foreach ($candidates as $candidate) {
                $id=$candidate['identity'];$request=$requests[$id]??null;
                if ($request===null) { $counts['no_request']++;continue; }
                if (isset($attempts[$request['request_id']])) { $counts['already_attempted']++;continue; }
                $packet=self::snapshot($id,$now);
                if ($packet===null||$packet['request_id']!==$request['request_id']
                    ||$packet['observed_at']!==$candidate['observed_at']
                    ||!hash_equals($packet['observation_digest'],$candidate['payload_sha256'])) {
                    $counts['changed']++;continue;
                }
                // Re-read attempt state before including a pending reference.
                if (ObservedResearchAttempt::current($packet['request_id'])!==null) { $counts['already_attempted']++;continue; }
                $pending[]=array_intersect_key($packet,array_flip(['identity','request_id','observed_at','observation_digest','requested_at']));
                $counts['pending']++;
            }
            $quota=ObservedResearchAttempt::pilotQuota();
            return ['schema'=>'bakata-observed-pilot-plan-v1','checked_at'=>$now,
                'page'=>$result['page'],'pages'=>$result['pages'],'eligible_total'=>$result['total'],
                'scanned'=>count($candidates),'counts'=>$counts,'pending'=>$pending,'quota'=>$quota,
                'provider_called'=>false,'dispatch_authorized'=>false,'commercial_authorized'=>false,'spend_authorized'=>false];
        } finally { $wpdb->suppress_errors($prior); }
    }
    private static function post(string $k): string {
        if (!isset($_POST[$k])||!is_string($_POST[$k])||strlen($_POST[$k])>128) throw new \InvalidArgumentException('Input');
        return wp_unslash($_POST[$k]);
    }
    public static function save(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
        check_admin_referer(self::ACTION);
        $id='';
        try {
            $id=self::post('identity');
            $result=self::request($id,self::post('observed_at'),self::post('digest'),get_current_user_id(),time());
        } catch (\InvalidArgumentException|\JsonException) { $result='invalid'; }
        catch (\Throwable) { $result='unavailable'; }
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$id)) wp_die('Candidato inválido.','',['response'=>400]);
        wp_safe_redirect(add_query_arg('bk_request_result',$result,ObservedMarketEvidence::url($id)),303);exit;
    }
    /** One bounded read for dossier summary and detail; not an atomic DB snapshot. */
    public static function dossierContext(array $row): array {
        try {
            $request=self::current($row['identity'],$row['observed_at'],$row['digest']);
            $attempt=$request===null?null:ObservedResearchAttempt::current($request['request_id']);
            if ($attempt!==null && !in_array($attempt['state'],['reserved','completed','uncertain'],true))
                throw new \RuntimeException('Unknown attempt');
            return ['available'=>true,'request'=>$request,'attempt'=>$attempt];
        } catch (\Throwable) {
            return ['available'=>false,'request'=>null,'attempt'=>null];
        }
    }

    public static function render(array $row,array $candidate,?array $context=null): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) return;
        echo '<section class="bk-card" id="bk-product-research"><h2>Investigación con IA · Solicitud</h2><p>Registra una solicitud local para esta observación. El botón no inicia una búsqueda por sí solo. El piloto de descubrimiento requiere un operador CLI autorizado; no ejecuta modelos ni autoriza venta.</p>';
        try {
            $context=$context??self::dossierContext($row);
            if (!$context['available']) throw new \RuntimeException('Read');
            $r=$context['request'];
            $result=isset($_GET['bk_request_result'])&&is_string($_GET['bk_request_result'])?$_GET['bk_request_result']:'';
            $messages=['saved'=>'Solicitud registrada; no enviada.','replay'=>'La solicitud ya existía; no se duplicó.','invalid'=>'Observación no elegible, desactualizada o cupo agotado.','unavailable'=>'No se confirmó el registro.'];
            if (isset($messages[$result])) echo '<p role="status">'.esc_html($messages[$result]).'</p>';
            if ($r!==null) {
                echo '<details class="bk-dossier-disclosure" id="bk-research-trace"><summary>Trazabilidad de la solicitud</summary><p>Registro UTC: '.esc_html(gmdate('Y-m-d H:i:s',(int)$r['requested_at'])).'<br>Solicitud: <code>'.esc_html($r['request_id']).'</code></p></details>';
                ObservedResearchAttempt::renderResult($context['attempt']);
                if ($candidate['status']!=='review') echo '<p>Observación actualmente retenida; exige revisión antes de cualquier envío.</p>';
            } elseif ($candidate['status']!=='review') {
                echo '<p>Actualiza o revisa la observación antes de solicitar investigación.</p>';
            } else {
                echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
                foreach (['action'=>self::ACTION,'identity'=>$row['identity'],'observed_at'=>$row['observed_at'],'digest'=>$row['digest']] as $k=>$v)
                    echo '<input type="hidden" name="'.esc_attr($k).'" value="'.esc_attr($v).'">';
                wp_nonce_field(self::ACTION);
                submit_button('Solicitar investigación con IA','primary','submit',false);
                echo '</form>';
            }
        } catch (\Throwable) { echo '<p role="status">Solicitudes no disponibles.</p>'; }
        finally { echo '</section>'; }
    }
}
