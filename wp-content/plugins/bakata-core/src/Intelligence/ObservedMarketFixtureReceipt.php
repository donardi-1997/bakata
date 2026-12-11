<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Disposable CI receipt archive. Never register as a live importer or market reference. */
final class ObservedMarketFixtureReceipt
{
    private const MAX_ROWS=600;
    private const MAX_BYTES=131072;
    private const BINDING=['identity','request_id','observed_at','observation_digest','requested_at'];

    private static function table(): string {
        global $wpdb;
        $t=$wpdb->prefix.'bakata_fixture_market_receipt';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$t)) throw new \RuntimeException('Table');
        return $t;
    }
    private static function exists(string $t): bool {
        global $wpdb;
        $yes=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($t)))===$t;
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $yes;
    }
    private static function engine(string $t): void {
        global $wpdb;
        $row=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$t),ARRAY_A);
        if (!is_array($row)||strcasecmp((string)($row['Engine']??''),'InnoDB')!==0)
            throw new \RuntimeException('Receipt engine');
    }
    private static function create(string $t): void {
        global $wpdb;
        $sql="CREATE TABLE IF NOT EXISTS $t (
            request_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            payload LONGTEXT NOT NULL, payload_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            first_envelope_payload_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            accepted_at BIGINT UNSIGNED NOT NULL, operator_id BIGINT UNSIGNED NOT NULL,
            PRIMARY KEY(request_id), KEY identity_time(identity,accepted_at)
        ) ENGINE=InnoDB ".$wpdb->get_charset_collate();
        if ($wpdb->query($sql)===false) throw new \RuntimeException('Receipt schema');
    }
    private static function sorted(mixed $v): mixed {
        if (!is_array($v)) return $v;
        if (!array_is_list($v)) ksort($v,SORT_STRING);
        foreach ($v as $k=>$value) $v[$k]=self::sorted($value);
        return $v;
    }
    private static function pack(array $v): string {
        $raw=json_encode(self::sorted($v),JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE);
        if (strlen($raw)>self::MAX_BYTES) throw new \InvalidArgumentException('Receipt size');
        return $raw;
    }
    private static function hex(mixed $v): void {
        if (!is_string($v)||!preg_match('/\A[a-f0-9]{64}\z/D',$v)) throw new \InvalidArgumentException('Receipt identity');
    }
    private static function clock(int $now): void {
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Receipt clock');
    }
    private static function row(string $t,string $request): ?array {
        global $wpdb;
        $r=$wpdb->get_row($wpdb->prepare("SELECT * FROM $t WHERE request_id=%s",$request),ARRAY_A);
        if ($wpdb->last_error!=='') throw new \RuntimeException('Receipt read');
        return $r;
    }
    private static function checked(array $r,string $request): array {
        if (!is_string($r['payload'])||strlen($r['payload'])>self::MAX_BYTES
            ||!hash_equals(hash('sha256',$r['payload']),$r['payload_sha256']))
            throw new \RuntimeException('Receipt integrity');
        $v=json_decode($r['payload'],true,16,JSON_THROW_ON_ERROR);
        if (!is_array($v)||self::pack($v)!==$r['payload']
            ||($v['schema']??null)!=='bakata-fixture-market-return-verification-v1'
            ||($v['fixture_only']??null)!==true||($v['binding']['request_id']??null)!==$request
            ||$r['request_id']!==$request||($v['binding']['identity']??null)!==$r['identity'])
            throw new \RuntimeException('Receipt binding');
        foreach (['persistence_authorized','commercial_authorized','dispatch_authorized','spend_authorized'] as $flag)
            if (($v[$flag]??null)!==false) throw new \RuntimeException('Receipt scope');
        self::hex($r['first_envelope_payload_sha256']);
        return $v;
    }
    /** Only a fresh verified envelope can be accepted, including retransmissions. */
    public static function accept(string $raw,string $key,int $now): string {
        ObservedMarketReturn::fixtureOperator();self::clock($now);
        global $wpdb;
        $t=self::table();$prior=$wpdb->suppress_errors(true);$locked=false;
        $lock='bk_fmr_'.substr(hash('sha256',DB_NAME.':'.$t),0,48);
        try {
            // Authenticate before creating any table; repeat under the ledger lock.
            ObservedMarketReturn::verify($raw,$key,$now);
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1')
                throw new \RuntimeException('Receipt busy');
            $locked=true;
            $v=ObservedMarketReturn::verify($raw,$key,$now);
            $first=$v['payload_sha256'];unset($v['payload_sha256']);
            $payload=self::pack($v);$sha=hash('sha256',$payload);$b=$v['binding'];
            if (!self::exists($t)) self::create($t);
            self::engine($t);
            $old=self::row($t,$b['request_id']);
            if ($old!==null) {
                self::checked($old,$b['request_id']);
                if ($old['payload']!==$payload||!hash_equals($old['payload_sha256'],$sha))
                    throw new \InvalidArgumentException('Conflicting fixture receipt');
                return 'replay';
            }
            $count=$wpdb->get_var("SELECT COUNT(*) FROM $t");
            if ($count===null||$wpdb->last_error!=='') throw new \RuntimeException('Receipt count');
            if ((int)$count>=self::MAX_ROWS) throw new \InvalidArgumentException('Fixture capacity');
            // Exact latest binding checked once more before the single atomic insert.
            $v2=ObservedMarketReturn::verify($raw,$key,$now);
            if ($v2['binding']!==$b) throw new \InvalidArgumentException('Observation changed');
            if ($wpdb->insert($t,['request_id'=>$b['request_id'],'identity'=>$b['identity'],
                'payload'=>$payload,'payload_sha256'=>$sha,'first_envelope_payload_sha256'=>$first,
                'accepted_at'=>$now,'operator_id'=>get_current_user_id()],['%s','%s','%s','%s','%s','%d','%d'])!==1)
                throw new \RuntimeException('Receipt write unconfirmed');
            return 'saved';
        } finally {
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock));
            $wpdb->suppress_errors($prior);
        }
    }
    /** Isolated CLI presentation rehearsal; no route or fixture table read on the web. */
    public static function preview(string $request,int $now): string {
        ObservedMarketReturn::fixtureOperator();
        $receipt=self::inspect($request,$now);
        if ($receipt===null) throw new \InvalidArgumentException('Fixture receipt missing');
        return ObservedMarketEvidence::automatedMarketMarkup($receipt);
    }
    /** Exact request history only. Historical evidence never becomes current again by identity alone. */
    public static function inspect(string $request,int $now): ?array {
        ObservedMarketReturn::fixtureOperator();self::hex($request);self::clock($now);
        global $wpdb;
        $t=self::table();$prior=$wpdb->suppress_errors(true);
        try {
            if (!self::exists($t)) return null;
            self::engine($t);$r=self::row($t,$request);
            if ($r===null) return null;
            $v=self::checked($r,$request);
            $b=$v['binding'];$snapshot=ObservedResearchRequest::snapshot($b['identity'],$now);
            $current=$snapshot!==null&&(int)$r['accepted_at']<=$now;
            foreach (self::BINDING as $field)
                if ($snapshot===null||$snapshot[$field]!==$b[$field]) $current=false;
            return ['schema'=>'bakata-fixture-market-receipt-v1','state'=>$current?'current-fixture':'historical-fixture',
                'accepted_at'=>(int)$r['accepted_at'],'payload_sha256'=>$r['payload_sha256'],
                'first_envelope_payload_sha256'=>$r['first_envelope_payload_sha256'],'evidence'=>$v,
                'fixture_only'=>true,'persistence_authorized'=>false,'commercial_authorized'=>false,
                'dispatch_authorized'=>false,'spend_authorized'=>false];
        } finally { $wpdb->suppress_errors($prior); }
    }
}
