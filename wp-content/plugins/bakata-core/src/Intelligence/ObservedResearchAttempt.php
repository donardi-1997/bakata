<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Separate, durable one-shot discovery pilot ledger. Stores no search content. */
final class ObservedResearchAttempt
{
    private const MAX_ATTEMPTS=3; // lifetime cap for this pilot; failures consume a slot
    private static function cli(): void {
        if (!defined('WP_CLI') || !WP_CLI) throw new \RuntimeException('CLI only');
    }
    private static function table(): string {
        global $wpdb;
        $t=$wpdb->prefix.'bakata_research_attempt';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$t)) throw new \RuntimeException('Table');
        return $t;
    }
    private static function hex(string $id): void {
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$id)) throw new \InvalidArgumentException('Identity');
    }
    private static function exists(string $t): bool {
        global $wpdb;
        $yes=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($t)))===$t;
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $yes;
    }
    public static function current(string $request): ?array {
        self::hex($request);
        global $wpdb;
        $t=self::table();
        if (!self::exists($t)) return null;
        $row=$wpdb->get_row($wpdb->prepare("SELECT state,started_at,finished_at,returned_count,reference_count FROM $t WHERE request_id=%s",$request),ARRAY_A);
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $row;
    }
    /** Bounded read-only lookup; a reserved attempt is not proof of live execution. */
    public static function pageAttempts(array $requests): array {
        if (count($requests)>20) throw new \InvalidArgumentException('Page size');
        if (!$requests) return [];
        $ids=array_values(array_unique($requests));
        foreach ($ids as $id) self::hex($id);
        global $wpdb;
        $t=self::table();
        if (!self::exists($t)) return [];
        $placeholders=implode(',',array_fill(0,count($ids),'%s'));
        $rows=$wpdb->get_results($wpdb->prepare("SELECT request_id,state,started_at,finished_at,returned_count,reference_count FROM $t WHERE request_id IN ($placeholders)",...$ids),ARRAY_A);
        if (!is_array($rows)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        $out=[];
        foreach ($rows as $row) {
            if (!in_array($row['request_id'],$ids,true)||!in_array($row['state'],['reserved','completed','uncertain'],true)) throw new \RuntimeException('Unknown attempt');
            $out[$row['request_id']]=$row;
        }
        return $out;
    }
    /** Read-only advisory quota; claim() remains the authority under its lock. */
    public static function pilotQuota(): array {
        self::cli();
        global $wpdb;
        $t=self::table();$prior=$wpdb->suppress_errors(true);
        try {
            $counts=['reserved'=>0,'completed'=>0,'uncertain'=>0];
            if (self::exists($t)) {
                $rows=$wpdb->get_results("SELECT state,COUNT(*) AS total FROM $t GROUP BY state",ARRAY_A);
                if (!is_array($rows)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
                $seen=[];
                foreach ($rows as $row) {
                    $state=$row['state']??null;$total=$row['total']??null;
                    if (!is_string($state)||!array_key_exists($state,$counts)||isset($seen[$state])
                        ||!is_scalar($total)||!preg_match('/\A[0-9]{1,10}\z/D',(string)$total))
                        throw new \RuntimeException('Quota');
                    $seen[$state]=true;$counts[$state]=(int)$total;
                }
            }
            $used=array_sum($counts);
            if ($used>self::MAX_ATTEMPTS) throw new \RuntimeException('Quota');
            return ['lifetime_limit'=>self::MAX_ATTEMPTS,'used'=>$used,'remaining'=>self::MAX_ATTEMPTS-$used,'states'=>$counts];
        } finally { $wpdb->suppress_errors($prior); }
    }
    public static function claim(string $identity,string $request,int $now): array {
        self::cli();self::hex($identity);self::hex($request);
        global $wpdb;
        $t=self::table();$lock='bk_discovery_'.substr(hash('sha256',DB_NAME.':'.$t),0,48);
        $prior=$wpdb->suppress_errors(true);$locked=false;
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1') throw new \RuntimeException('Busy');
            $locked=true;
            $packet=ObservedResearchRequest::snapshot($identity,$now);
            if (!$packet || !hash_equals($packet['request_id'],$request)) throw new \InvalidArgumentException('Stale request');
            if (!self::exists($t)) {
                $sql="CREATE TABLE IF NOT EXISTS $t (request_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, attempt_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, state VARCHAR(16) NOT NULL, started_at BIGINT UNSIGNED NOT NULL, finished_at BIGINT UNSIGNED NULL, returned_count TINYINT UNSIGNED NULL, reference_count TINYINT UNSIGNED NULL, PRIMARY KEY(request_id)) ENGINE=InnoDB ".$wpdb->get_charset_collate();
                if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
            }
            $engine=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$t),ARRAY_A);
            if (!is_array($engine)||strcasecmp((string)($engine['Engine']??''),'InnoDB')!==0) throw new \RuntimeException('Engine');
            if (self::current($request)!==null) throw new \InvalidArgumentException('Already attempted');
            $n=$wpdb->get_var("SELECT COUNT(*) FROM $t");
            if ($n===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
            if ((int)$n>=self::MAX_ATTEMPTS) throw new \InvalidArgumentException('Pilot exhausted');
            $attempt=bin2hex(random_bytes(32));
            if ($wpdb->insert($t,['request_id'=>$request,'attempt_id'=>$attempt,'state'=>'reserved','started_at'=>$now],['%s','%s','%s','%d'])!==1) throw new \RuntimeException('Reserve');
            return ['attempt_id'=>$attempt,'snapshot'=>$packet];
        } finally {
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock));
            $wpdb->suppress_errors($prior);
        }
    }
    public static function finish(string $request,string $attempt,string $state,?int $returned,?int $references,int $now): void {
        self::cli();self::hex($request);self::hex($attempt);
        if ($state==='completed') {
            if ($returned===null||$references===null||$returned<0||$returned>3||$references<0||$references>$returned) throw new \InvalidArgumentException('Counts');
        } elseif ($state!=='uncertain'||$returned!==null||$references!==null) throw new \InvalidArgumentException('State');
        global $wpdb;
        $t=self::table();
        if (!self::exists($t)) throw new \RuntimeException('Missing ledger');
        $prior=$wpdb->suppress_errors(true);
        try {
            $counts=$state==='completed'?$wpdb->prepare('returned_count=%d,reference_count=%d',$returned,$references):'returned_count=NULL,reference_count=NULL';
            $sql=$wpdb->prepare("UPDATE $t SET state=%s,finished_at=%d,$counts WHERE request_id=%s AND attempt_id=%s AND state='reserved' AND started_at<=%d",$state,$now,$request,$attempt,$now);
            if ($wpdb->query($sql)!==1) throw new \RuntimeException('Finish not confirmed');
        } finally { $wpdb->suppress_errors($prior); }
    }
    public static function render(string $request): void {
        self::renderResult(self::current($request));
    }
    /** Render the same read result used by the dossier summary. */
    public static function renderResult(?array $r): void {
        if (!$r) { echo '<p><strong>Pendiente de búsqueda piloto · No enviada</strong></p>'; return; }
        $labels=['reserved'=>'Intento reservado · Resultado no confirmado','completed'=>'Búsqueda finalizada · Pendiente de revisión','uncertain'=>'Resultado incierto · Sin reintento automático'];
        if (!isset($labels[$r['state']])) throw new \RuntimeException('Unknown state');
        echo '<p><strong>'.esc_html($labels[$r['state']]).'</strong></p>';
        if ($r['state']==='completed') echo '<p>Referencias devueltas: '.esc_html((string)$r['returned_count']).' · Enlaces aptos para revisión transitoria: '.esc_html((string)$r['reference_count']).'. No se guardó contenido de búsqueda; no hay precios ni equivalencia verificados.</p>';
        echo '<p>Este intento no ejecutó el runtime BBA ni aprobó una operación comercial.</p>';
    }
}
