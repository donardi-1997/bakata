<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Local operator-attested cost reviews. No calculation, publication or approval. */
final class ObservedCostReview
{
    private const MAX_TOTAL=10000;
    private const MAX_PER_ID=100;
    private const FIELDS=['sale_price_minor','supplier_cost_minor','shipping_minor','fixed_fee_minor','return_reserve_minor','other_cost_minor','variable_deduction_bps'];

    private static function actor(): int
    {
        $id=get_current_user_id();
        if ($id<1 || !current_user_can(AdminPanel::CAPABILITY)) throw new \InvalidArgumentException('Operator required');
        return $id;
    }
    private static function hex(string $v): void
    {
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$v)) throw new \InvalidArgumentException('Digest');
    }
    private static function ref(mixed $v): void
    {
        if (!is_string($v) || !preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D',$v)) throw new \InvalidArgumentException('Evidence reference');
    }
    private static function shape(array $v,array $fields): void
    {
        $keys=array_keys($v); sort($keys); sort($fields);
        if ($keys!==$fields) throw new \InvalidArgumentException('Fields');
    }
    private static function table(): string
    {
        global $wpdb;
        $t=$wpdb->prefix.'bakata_observed_cost_review';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$t)) throw new \RuntimeException('Table');
        return $t;
    }
    private static function exists(string $t): bool
    {
        global $wpdb;
        $exists=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($t)))===$t;
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $exists;
    }
    private static function create(string $t): void
    {
        global $wpdb;
        if (!self::exists($t)) {
            $sql="CREATE TABLE IF NOT EXISTS `$t` (
                seq BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                revision_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                observation_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                predecessor CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                payload LONGTEXT NOT NULL,
                payload_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                reviewed_at BIGINT UNSIGNED NOT NULL,
                valid_until BIGINT UNSIGNED NOT NULL,
                operator_id BIGINT UNSIGNED NOT NULL,
                revoked_at BIGINT UNSIGNED NULL,
                revoked_by BIGINT UNSIGNED NULL,
                revocation_ref VARCHAR(128) NULL,
                PRIMARY KEY(seq), UNIQUE KEY revision(revision_id),
                KEY observation(identity,observed_at,observation_digest,seq)
            ) ENGINE=InnoDB ".$wpdb->get_charset_collate();
            if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
        }
        $engine=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$t),ARRAY_A);
        if (!is_array($engine)||strcasecmp((string)($engine['Engine']??''),'InnoDB')!==0) throw new \RuntimeException('Engine');
    }
    /** Same advisory lock as VisibleCatalogPanel::persist, then the review lock.
     * This prevents accepting a superseded observation during an owner-side write.
     */
    private static function locked(callable $work): mixed
    {
        global $wpdb;
        $t=self::table();
        $locks=['bk_visible_'.substr(hash('sha256',DB_NAME.':'.$wpdb->prefix.'bakata_visible_catalog'),0,48),
            'bk_cost_'.substr(hash('sha256',DB_NAME.':'.$t),0,48)];
        $held=[];$prior=$wpdb->suppress_errors(true);
        try {
            foreach ($locks as $lock) {
                if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1') throw new \RuntimeException('Busy');
                $held[]=$lock;
            }
            return $work($t);
        } finally {
            foreach (array_reverse($held) as $lock) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock));
            $wpdb->suppress_errors($prior);
        }
    }
    private static function input(array $data): array
    {
        self::shape($data,['variant_ref','variant_evidence_ref','inputs']);
        self::ref($data['variant_ref']);self::ref($data['variant_evidence_ref']);
        if (!is_array($data['inputs'])) throw new \InvalidArgumentException('Inputs');
        self::shape($data['inputs'],self::FIELDS);
        $inputs=[];
        foreach (self::FIELDS as $key) {
            $item=$data['inputs'][$key];
            if (!is_array($item)) throw new \InvalidArgumentException('Input');
            self::shape($item,['value','evidence_ref']);
            $value=$item['value'];$ref=$item['evidence_ref'];
            if ($value===null) {
                if ($ref!==null) throw new \InvalidArgumentException('Unknown evidence');
            } else {
                $max=$key==='variable_deduction_bps'?10000:1000000000000;
                if (!is_int($value)||$value<($key==='sale_price_minor'?1:0)||$value>$max) throw new \InvalidArgumentException('Amount');
                self::ref($ref);
            }
            $inputs[$key]=['value'=>$value,'evidence_ref'=>$ref];
        }
        return ['variant_ref'=>$data['variant_ref'],'variant_evidence_ref'=>$data['variant_evidence_ref'],'inputs'=>$inputs];
    }
    private static function latest(string $t,string $id,string $at,string $digest): ?array
    {
        global $wpdb;
        $r=$wpdb->get_row($wpdb->prepare("SELECT * FROM `$t` WHERE identity=%s AND observed_at=%s AND observation_digest=%s ORDER BY seq DESC LIMIT 1",$id,$at,$digest),ARRAY_A);
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $r;
    }
    /** Internal authenticated entry point. expected='' for first revision.
     * Identical retries return the original revision, never reactivate it.
     */
    public static function record(string $id,string $at,string $digest,string $expected,array $data,int $now,int $until): array
    {
        $actor=self::actor();self::hex($id);self::hex($digest);
        if ($expected!=='') self::hex($expected);
        $normalized=self::input($data);
        if ($now<1||$now>=4102444800||$until<=$now||$until>=4102444800||$until-$now>86400) throw new \InvalidArgumentException('Validity');
        return self::locked(static function(string $t) use ($actor,$id,$at,$digest,$expected,$normalized,$now,$until): array {
            global $wpdb;
            $row=VisibleCatalogPanel::observedLatest($id);
            if (!$row||$row['observed_at']!==$at||!hash_equals($row['digest'],$digest)) throw new \InvalidArgumentException('Observation changed');
            $candidate=FunnelPanel::observedCandidate($row,$now);
            $observed=(new \DateTimeImmutable($at))->getTimestamp();
            if ($candidate['status']!=='review'||$now>=$observed+86400||$until>$observed+86400) throw new \InvalidArgumentException('Observation held or expired');
            // Stable request identity excludes server review time, but includes the desired expiry.
            $key=hash('sha256',json_encode(['cost-review-v1',$id,$at,$digest,$expected,$actor,$until,$normalized],JSON_THROW_ON_ERROR));
            self::create($t);
            $existing=$wpdb->get_var($wpdb->prepare("SELECT revision_id FROM `$t` WHERE revision_id=%s",$key));
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            if ($existing===$key) return ['status'=>'replay','revision_id'=>$key];
            $latest=self::latest($t,$id,$at,$digest);
            if (($latest['revision_id']??'')!==$expected) throw new \InvalidArgumentException('Revision changed');
            $total=$wpdb->get_var("SELECT COUNT(*) FROM `$t`");
            if ($total===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
            $count=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$t` WHERE identity=%s",$id));
            if ($count===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
            if ((int)$total>=self::MAX_TOTAL||(int)$count>=self::MAX_PER_ID) throw new \InvalidArgumentException('Capacity');
            $payload=json_encode(['schema'=>'bakata-observed-cost-review-v1','identity'=>$id,'observed_at'=>$at,
                'observation_digest'=>$digest,'currency'=>'COP','variant_ref'=>$normalized['variant_ref'],
                'variant_evidence_ref'=>$normalized['variant_evidence_ref'],'reviewer_ref'=>'wp-user-'.$actor,
                'review_ref'=>$key,'reviewed_at'=>$now,'valid_until'=>$until,'inputs'=>$normalized['inputs']],JSON_THROW_ON_ERROR);
            if ($wpdb->insert($t,['revision_id'=>$key,'identity'=>$id,'observed_at'=>$at,'observation_digest'=>$digest,
                'predecessor'=>$expected,'payload'=>$payload,'payload_sha256'=>hash('sha256',$payload),'reviewed_at'=>$now,
                'valid_until'=>$until,'operator_id'=>$actor],['%s','%s','%s','%s','%s','%s','%s','%d','%d','%d'])!==1)
                throw new \RuntimeException('Write');
            return ['status'=>'saved','revision_id'=>$key];
        });
    }
    /** Revocation is one-way. Historical revisions may also be revoked. */
    public static function revoke(string $id,string $revision,string $reason,int $now): string
    {
        $actor=self::actor();self::hex($id);self::hex($revision);self::ref($reason);
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Time');
        return self::locked(static function(string $t) use ($actor,$id,$revision,$reason,$now): string {
            global $wpdb;
            if (!self::exists($t)) throw new \InvalidArgumentException('Revision missing');
            $r=$wpdb->get_row($wpdb->prepare("SELECT reviewed_at,revoked_at,revoked_by,revocation_ref FROM `$t` WHERE identity=%s AND revision_id=%s",$id,$revision),ARRAY_A);
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            if (!$r||$now<(int)$r['reviewed_at']) throw new \InvalidArgumentException('Revision');
            if ($r['revoked_at']!==null) {
                if ((int)$r['revoked_by']!==$actor||$r['revocation_ref']!==$reason) throw new \InvalidArgumentException('Already revoked');
                return 'replay';
            }
            if ($wpdb->query($wpdb->prepare("UPDATE `$t` SET revoked_at=%d,revoked_by=%d,revocation_ref=%s WHERE identity=%s AND revision_id=%s AND revoked_at IS NULL",$now,$actor,$reason,$id,$revision))!==1)
                throw new \RuntimeException('Revocation');
            return 'revoked';
        });
    }
    /** Validate stored bytes and metadata. A hash is integrity, not attestation authenticity. */
    private static function checked(array $r): array
    {
        if (!hash_equals($r['payload_sha256'],hash('sha256',$r['payload']))) throw new \RuntimeException('Review digest');
        $p=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
        self::shape($p,['schema','identity','observed_at','observation_digest','currency','variant_ref','variant_evidence_ref','reviewer_ref','review_ref','reviewed_at','valid_until','inputs']);
        if ($p['schema']!=='bakata-observed-cost-review-v1'||$p['currency']!=='COP'||$p['identity']!==$r['identity']
            ||$p['observed_at']!==$r['observed_at']||$p['observation_digest']!==$r['observation_digest']
            ||$p['review_ref']!==$r['revision_id']||$p['reviewer_ref']!=='wp-user-'.(int)$r['operator_id']
            ||$p['reviewed_at']!==(int)$r['reviewed_at']||$p['valid_until']!==(int)$r['valid_until']
            ||($r['revoked_at']===null)!==($r['revoked_by']===null)||($r['revoked_at']===null)!==($r['revocation_ref']===null))
            throw new \RuntimeException('Review metadata');
        self::input(['variant_ref'=>$p['variant_ref'],'variant_evidence_ref'=>$p['variant_evidence_ref'],'inputs'=>$p['inputs']]);
        return $p;
    }
    /** Read exact latest revision only; never fall back after expiry/revocation.
     * Same lock order as writes. Read result is not a lease or approval.
     */
    public static function current(string $id,int $now,?array $binding=null): array
    {
        self::actor();self::hex($id);
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Time');
        return self::locked(static function(string $t) use ($id,$now,$binding): array {
            $row=VisibleCatalogPanel::observedLatest($id);
            if ($binding!==null && (!$row||($binding['observed_at']??null)!==$row['observed_at']
                ||($binding['digest']??null)!==$row['digest'])) throw new \InvalidArgumentException('Observation changed');
            if (!$row) return ['status'=>'missing','revision_id'=>null,'review'=>null];
            if (!self::exists($t)) return ['status'=>'missing','revision_id'=>null,'review'=>null];
            $r=self::latest($t,$id,$row['observed_at'],$row['digest']);
            if (!$r) return ['status'=>'missing','revision_id'=>null,'review'=>null];
            $p=self::checked($r);
            $state=self::state($r,$p,$row,$now);
            return ['status'=>$state,'revision_id'=>$r['revision_id'],'review'=>$state==='recorded'?$p:null];
        });
    }
    private static function state(array $r,array $p,array $row,int $now): string
    {
        return $r['revoked_at']!==null?'revoked':($p['reviewed_at']>$now?'invalid':
            ($p['valid_until']<=$now?'expired':(FunnelPanel::observedCandidate($row,$now)['status']!=='review'?'held':'recorded')));
    }
    /** Private WP-CLI handoff only. The caller must explicitly select a revision.
     * Reads capture, intent and review under the existing owner-side locks.
     * Not a lease: later revocation/supersession invalidates future consumption.
     */
    public static function project(string $id,string $revision,int $now): array
    {
        if (!defined('WP_CLI')||!WP_CLI) throw new \RuntimeException('CLI only');
        self::actor();self::hex($id);self::hex($revision);
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Time');
        return self::locked(static function(string $t) use ($id,$revision,$now): array {
            $row=VisibleCatalogPanel::observedLatest($id);
            if (!$row||!self::exists($t)) throw new \InvalidArgumentException('Review unavailable');
            $r=self::latest($t,$id,$row['observed_at'],$row['digest']);
            if (!$r||$r['revision_id']!==$revision) throw new \InvalidArgumentException('Review changed');
            $p=self::checked($r);
            if (self::state($r,$p,$row,$now)!=='recorded') throw new \InvalidArgumentException('Review not current');
            $snapshot=ObservedResearchRequest::snapshot($id,$now);
            if (!$snapshot||$snapshot['observed_at']!==$row['observed_at']
                ||$snapshot['observation_digest']!==$row['digest']||$snapshot['payload']!==$row['payload'])
                throw new \InvalidArgumentException('Current research intent required');
            return ['schema'=>'bakata-local-cost-handoff-v1','exported_at'=>$now,'snapshot'=>$snapshot,
                'revision_id'=>$revision,'review_payload'=>$r['payload'],'review_payload_sha256'=>$r['payload_sha256'],
                'commercial_authorized'=>false,'dispatch_authorized'=>false,'spend_authorized'=>false];
        });
    }

    private static function resultTable(bool $campaign=false): string
    {
        global $wpdb;
        $t=$wpdb->prefix.($campaign?'bakata_observed_campaign_result':'bakata_observed_cost_result');
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$t)) throw new \RuntimeException('Table');
        return $t;
    }
    /** Validate projection shape and live binding; no independent economic calculation. */
    private static function checkedResult(string $raw,array $row,array $r,array $p,int $now): array
    {
        if (strlen($raw)>8192) throw new \InvalidArgumentException('Result size');
        $v=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        self::shape($v,['schema','revision_id','review_payload_sha256','exported_at','calculated_at','identity','observed_at',
            'observation_digest','request_id','valid_until','currency','unit','status','missing_inputs',
            'contribution_minor','margin_pct','unit_break_even_ad_cost_minor','commercial_authorized','dispatch_authorized','spend_authorized']);
        if ($v['schema']!=='bakata-observed-cost-return-v1'||$v['revision_id']!==$r['revision_id']
            ||$v['review_payload_sha256']!==$r['payload_sha256']||$v['identity']!==$row['identity']
            ||$v['observed_at']!==$row['observed_at']||$v['observation_digest']!==$row['digest']
            ||$v['currency']!=='COP'||$v['unit']!=='minor-100-per-peso'||$v['valid_until']!==$p['valid_until']
            ||$v['commercial_authorized']!==false||$v['dispatch_authorized']!==false||$v['spend_authorized']!==false
            ||!is_int($v['exported_at'])||!is_int($v['calculated_at'])||$v['exported_at']<$p['reviewed_at']
            ||$v['calculated_at']<$v['exported_at']||$v['calculated_at']-$v['exported_at']>60
            ||$v['calculated_at']>$now||$now>=$v['valid_until'])
            throw new \InvalidArgumentException('Result binding');
        $intent=ObservedResearchRequest::current($row['identity'],$row['observed_at'],$row['digest']);
        if (!$intent||$intent['request_id']!==$v['request_id']||(int)$intent['requested_at']>$v['exported_at'])
            throw new \InvalidArgumentException('Request binding');
        $missing=[];
        foreach (self::FIELDS as $field) if ($p['inputs'][$field]['value']===null) $missing[]=$field;
        if ($v['missing_inputs']!==$missing) throw new \InvalidArgumentException('Missing inputs');
        $c=$v['contribution_minor'];$m=$v['margin_pct'];$ceiling=$v['unit_break_even_ad_cost_minor'];
        if ($missing) {
            if ($v['status']!=='incomplete'||$c!==null||$m!==null||$ceiling!==null) throw new \InvalidArgumentException('Incomplete metrics');
        } elseif (!is_int($c)||$c < -6000000000000||$c>1000000000000
            ||!is_string($m)||strlen($m)>80||!preg_match('/\A-?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,3})?\z/D',$m)
            ||!is_finite((float)$m)||$ceiling!==($c>0?$c:null)
            ||$v['status']!==($c>0?'scenario-prepared':'nonpositive-contribution')) {
            throw new \InvalidArgumentException('Result metrics');
        }
        return $v;
    }

    /** Preserve the unit validation and verify bounded campaign projection, not a second financial engine. */
    private static function checkedCampaign(string $raw,array $row,array $r,array $p,int $now): array
    {
        if (strlen($raw)>16384) throw new \InvalidArgumentException('Campaign size');
        $v=json_decode($raw,true,16,JSON_THROW_ON_ERROR);
        if (!is_array($v)||($v['schema']??null)!=='bakata-observed-campaign-return-v1') throw new \InvalidArgumentException('Campaign schema');
        $unit=$v;$extra=['assumptions_payload','assumption_sha256','campaign_valid_until','campaign_status','scenarios'];
        foreach ($extra as $field) {
            if (!array_key_exists($field,$unit)) throw new \InvalidArgumentException('Campaign fields');
            unset($unit[$field]);
        }
        $unit['schema']='bakata-observed-cost-return-v1';
        self::checkedResult(json_encode($unit,JSON_THROW_ON_ERROR),$row,$r,$p,$now);
        if ($unit['missing_inputs']!==[]||!is_string($v['assumptions_payload'])||strlen($v['assumptions_payload'])>8192
            ||!is_string($v['assumption_sha256'])||!hash_equals(hash('sha256',$v['assumptions_payload']),$v['assumption_sha256']))
            throw new \InvalidArgumentException('Campaign inputs');
        $a=json_decode($v['assumptions_payload'],true,12,JSON_THROW_ON_ERROR);
        self::shape($a,['schema','identity','observed_at','observation_digest','review_sha256','currency','unit','assumption_ref',
            'reviewer_ref','reviewed_at','valid_until','allocation','losses','plan','scenarios','evidence_refs']);
        if ($a['schema']!=='bakata-observed-campaign-assumptions-v1'||$a['identity']!==$row['identity']
            ||$a['observed_at']!==$row['observed_at']||$a['observation_digest']!==$row['digest']
            ||$a['currency']!=='COP'||$a['unit']!=='minor-100-per-peso'||$a['allocation']!=='exclusive-outcomes-v1'
            ||!is_int($a['reviewed_at'])||$a['reviewed_at']<$p['reviewed_at']||$a['reviewed_at']>$v['calculated_at']
            ||!is_int($a['valid_until'])||$a['valid_until']!==$v['campaign_valid_until']
            ||$a['valid_until']>$p['valid_until']||$now>=$a['valid_until'])
            throw new \InvalidArgumentException('Campaign validity');
        self::hex($a['review_sha256']);
        // Python review hash sorts object keys recursively; all review strings
        // are bounded ASCII by the existing ledger contract.
        $sort=static function(array $value) use (&$sort): array {
            ksort($value,SORT_STRING);
            foreach ($value as &$item) if (is_array($item)) $item=$sort($item);
            unset($item);
            return $value;
        };
        if (!hash_equals(hash('sha256',json_encode($sort($p),JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE)),$a['review_sha256']))
            throw new \InvalidArgumentException('Campaign cost review digest');
        self::ref($a['assumption_ref']);self::ref($a['reviewer_ref']);
        self::shape($a['evidence_refs'],['failed_delivery_loss_minor','return_loss_minor','retained_cost_allocation','plan','base','stress']);
        foreach ($a['evidence_refs'] as $ref) self::ref($ref);
        self::shape($a['losses'],['failed_delivery_loss_minor','return_loss_minor']);
        self::shape($a['plan'],['placed_orders','ad_cpa_minor','fixed_test_cost_minor','max_loss_minor','target_profit_per_placed_order_minor']);
        foreach ($a['losses']+$a['plan'] as $key=>$value) {
            if (!is_int($value)||$value<($key==='placed_orders'?1:0)||$value>($key==='placed_orders'?100000:1000000000000))
                throw new \InvalidArgumentException('Campaign amount');
        }
        self::shape($a['scenarios'],['base','stress']);self::shape($v['scenarios'],['base','stress']);
        $blocked=false;
        foreach (['base','stress'] as $name) {
            $mix=$a['scenarios'][$name];self::shape($mix,['retained_bps','failed_delivery_bps','returned_bps']);
            foreach ($mix as $n) if (!is_int($n)||$n<0||$n>10000) throw new \InvalidArgumentException('Mix');
            if (array_sum($mix)!==10000) throw new \InvalidArgumentException('Mix total');
            $m=$v['scenarios'][$name];
            self::shape($m,['expected_net_test_floor_minor','max_break_even_cpa_minor','max_target_cpa_minor','max_loss_cap_cpa_minor',
                'max_orders_under_loss_cap','planned_ad_spend_minor','worst_case_test_loss_minor','loss_cap_respected_in_model','status','reasons']);
            foreach (['expected_net_test_floor_minor','planned_ad_spend_minor','worst_case_test_loss_minor','max_orders_under_loss_cap'] as $field) {
                $n=$m[$field];
                if (!is_int($n)||$n<($field==='expected_net_test_floor_minor'?-300000000000000000:0)
                    ||$n>($field==='max_orders_under_loss_cap'?100000:300000000000000000)) throw new \InvalidArgumentException('Campaign metric');
            }
            foreach (['max_break_even_cpa_minor','max_target_cpa_minor','max_loss_cap_cpa_minor'] as $field)
                if ($m[$field]!==null&&(!is_int($m[$field])||$m[$field]<0||$m[$field]>1000000000000)) throw new \InvalidArgumentException('CPA');
            if (!is_array($m['reasons'])||!array_is_list($m['reasons'])||count($m['reasons'])>3
                ||count(array_unique($m['reasons'],SORT_REGULAR))!==count($m['reasons'])) throw new \InvalidArgumentException('Reasons');
            foreach ($m['reasons'] as $reason)
                if (!in_array($reason,['nonpositive-expected-test-profit','below-target-profit','declared-loss-cap-exceeded'],true))
                    throw new \InvalidArgumentException('Reason');
            $respected=$m['worst_case_test_loss_minor']<=$a['plan']['max_loss_minor'];
            if ($m['loss_cap_respected_in_model']!==$respected
                ||in_array('declared-loss-cap-exceeded',$m['reasons'],true)===$respected
                ||$m['status']!==($m['reasons']?'blocked-by-assumptions':'scenario-review-ready'))
                throw new \InvalidArgumentException('Campaign status');
            $blocked=$blocked||$m['reasons']!==[];
        }
        if ($a['scenarios']['stress']['retained_bps']>$a['scenarios']['base']['retained_bps']
            ||$v['scenarios']['stress']['expected_net_test_floor_minor']>$v['scenarios']['base']['expected_net_test_floor_minor']
            ||$v['campaign_status']!==($blocked?'blocked-by-assumptions':'scenario-review-ready'))
            throw new \InvalidArgumentException('Campaign aggregate');
        return $v;
    }

    /** Accept only a dedicated-key authenticated calculation via privileged CLI.
     * One immutable result per revision; no overwrite or fallback.
     */
    public static function acceptResult(string $raw,int $now): string
    { return self::acceptProjection($raw,$now,false); }

    public static function acceptCampaign(string $raw,int $now): string
    { return self::acceptProjection($raw,$now,true); }

    private static function acceptProjection(string $raw,int $now,bool $campaign): string
    {
        if (!defined('WP_CLI')||!WP_CLI) throw new \RuntimeException('CLI only');
        $actor=self::actor();
        if ($now<1||$now>=4102444800||strlen($raw)>($campaign?32768:16384)) throw new \InvalidArgumentException('Result');
        $envelope=json_decode($raw,true,8,JSON_THROW_ON_ERROR);
        self::shape($envelope,['payload','mac']);
        $key=getenv('BAKATA_COST_RETURN_KEY_HEX');
        if (!is_string($key)||!preg_match('/\A[a-f0-9]{64}\z/D',$key)||!is_string($envelope['payload'])
            ||!is_string($envelope['mac'])||!preg_match('/\A[a-f0-9]{64}\z/D',$envelope['mac'])
            ||!hash_equals(hash_hmac('sha256',($campaign?"bakata-campaign-return-v1\0":"bakata-cost-return-v1\0").$envelope['payload'],hex2bin($key)),$envelope['mac']))
            throw new \InvalidArgumentException('Result authentication');
        $payload=$envelope['payload'];
        $v=json_decode($payload,true,12,JSON_THROW_ON_ERROR);
        if (!is_array($v)||!is_string($v['identity']??null)||!is_string($v['revision_id']??null)) throw new \InvalidArgumentException('Result identity');
        self::hex($v['identity']);self::hex($v['revision_id']);
        return self::locked(static function(string $t) use ($payload,$v,$now,$actor,$campaign): string {
            global $wpdb;
            $row=VisibleCatalogPanel::observedLatest($v['identity']);
            if (!$row||!self::exists($t)) throw new \InvalidArgumentException('Review unavailable');
            $r=self::latest($t,$row['identity'],$row['observed_at'],$row['digest']);
            if (!$r||$r['revision_id']!==$v['revision_id']) throw new \InvalidArgumentException('Review changed');
            $p=self::checked($r);
            if (self::state($r,$p,$row,$now)!=='recorded') throw new \InvalidArgumentException('Review not current');
            $v=$campaign?self::checkedCampaign($payload,$row,$r,$p,$now):self::checkedResult($payload,$row,$r,$p,$now);
            if ($now-$v['calculated_at']>60) throw new \InvalidArgumentException('Result age');
            $out=self::resultTable($campaign);
            if (!self::exists($out)) {
                $sql="CREATE TABLE IF NOT EXISTS `$out` (revision_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                    payload LONGTEXT NOT NULL,payload_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                    accepted_at BIGINT UNSIGNED NOT NULL,operator_id BIGINT UNSIGNED NOT NULL,PRIMARY KEY(revision_id))
                    ENGINE=InnoDB ".$wpdb->get_charset_collate();
                if ($wpdb->query($sql)===false) throw new \RuntimeException('Result schema');
            }
            $engine=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$out),ARRAY_A);
            if (!is_array($engine)||strcasecmp((string)($engine['Engine']??''),'InnoDB')!==0) throw new \RuntimeException('Engine');
            $existing=$wpdb->get_row($wpdb->prepare("SELECT payload,payload_sha256 FROM `$out` WHERE revision_id=%s",$r['revision_id']),ARRAY_A);
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            $digest=hash('sha256',$payload);
            if ($existing!==null) {
                if ($existing['payload']!==$payload||!hash_equals($existing['payload_sha256'],$digest)) throw new \InvalidArgumentException('Result already recorded');
                return 'replay';
            }
            if ($wpdb->insert($out,['revision_id'=>$r['revision_id'],'payload'=>$payload,'payload_sha256'=>$digest,
                'accepted_at'=>$now,'operator_id'=>$actor],['%s','%s','%s','%d','%d'])!==1) throw new \RuntimeException('Write');
            return 'saved';
        });
    }
    /** Only an authenticated local import, rechecked against the current observation/revision.
     * No key in the browser; trust the same private DB boundary as the review ledger.
     */
    public static function currentResult(string $id,array $binding,string $revision,int $now): ?array
    { return self::currentProjection($id,$binding,$revision,$now,false); }

    public static function currentCampaign(string $id,array $binding,string $revision,int $now): ?array
    { return self::currentProjection($id,$binding,$revision,$now,true); }

    private static function currentProjection(string $id,array $binding,string $revision,int $now,bool $campaign): ?array
    {
        self::actor();self::hex($id);self::hex($revision);
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Time');
        return self::locked(static function(string $t) use ($id,$binding,$revision,$now,$campaign): ?array {
            global $wpdb;
            $row=VisibleCatalogPanel::observedLatest($id);
            if (!$row||($binding['observed_at']??null)!==$row['observed_at']||($binding['digest']??null)!==$row['digest']
                ||!self::exists($t)) return null;
            $r=self::latest($t,$id,$row['observed_at'],$row['digest']);
            if (!$r||$r['revision_id']!==$revision) return null;
            $p=self::checked($r);
            if (self::state($r,$p,$row,$now)!=='recorded') return null;
            $out=self::resultTable($campaign);
            if (!self::exists($out)) return null;
            $record=$wpdb->get_row($wpdb->prepare("SELECT payload,payload_sha256,accepted_at FROM `$out` WHERE revision_id=%s",$revision),ARRAY_A);
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            if (!$record) return null;
            if (!hash_equals($record['payload_sha256'],hash('sha256',$record['payload']))) throw new \RuntimeException('Result digest');
            if ($campaign) {
                $stored=json_decode($record['payload'],true,16,JSON_THROW_ON_ERROR);
                if (is_int($stored['campaign_valid_until']??null)&&$stored['campaign_valid_until']<=$now) return null;
            }
            $v=$campaign?self::checkedCampaign($record['payload'],$row,$r,$p,$now):self::checkedResult($record['payload'],$row,$r,$p,$now);
            if ((int)$record['accepted_at']<$v['calculated_at']||(int)$record['accepted_at']>$now
                ||(int)$record['accepted_at']-$v['calculated_at']>60) throw new \RuntimeException('Result metadata');
            return $v;
        });
    }

    /** Bounded history, includes superseded and revoked revisions; admin only. */
    public static function history(string $id): array
    {
        self::actor();self::hex($id);
        global $wpdb;$t=self::table();
        if (!self::exists($t)) return [];
        $rows=$wpdb->get_results($wpdb->prepare("SELECT * FROM `$t` WHERE identity=%s ORDER BY seq DESC LIMIT 101",$id),ARRAY_A);
        if (!is_array($rows)||$wpdb->last_error!==''||count($rows)>self::MAX_PER_ID) throw new \RuntimeException('Read');
        foreach ($rows as &$r) { $r['review']=self::checked($r);unset($r['payload']); }
        unset($r);
        return $rows;
    }
}
