<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Derived media-reference sidecar for visible catalog observations (contract v3, Rule A).
 *
 * The sidecar never writes to the observation table. It is keyed by the canonical
 * identity of an existing latest v2 observation and a bounded campaign id. All
 * writes happen under their own GET_LOCK and transaction, verify D9 provenance,
 * assert that the observation fingerprint is unchanged and read back exactly what
 * they reserved. Rollback is the `ignored` flag: nothing is ever deleted here.
 */
final class VisibleCatalogMedia
{
    public const REFERENCE_SCHEMA='bakata-media-reference-v1';
    public const CAMPAIGN_SCHEMA='bakata-media-campaign-v1';
    public const ENABLED_OPTION='bakata_media_enabled_v1';
    public const ACTIVE_CAMPAIGN_OPTION='bakata_media_active_campaign_v1';
    /** WordPress filter through which Product First asks for batched local images. */
    public const FUNNEL_FILTER='bakata_funnel_product_images';

    public const MAX_REFS=20;
    public const MAX_DOWNLOADABLE=8;
    public const MAX_URL_BYTES=1024;
    /** URL bytes only: 20 referenced URLs x 1024 B. The 32 KiB figure is the envelope cap. */
    public const MAX_PRODUCT_URL_BYTES=20480;
    public const MAX_PRODUCT_BYTES=32768;
    public const MAX_DETAIL_BYTES=49152;
    /** Fixed local per-item overhead reserved inside the window budget (C-3). */
    public const ITEM_OVERHEAD_BYTES=32768;
    /** Technical ceiling for items per execution slice (local protection). */
    public const LOCAL_SLICE_TECHNICAL_CEILING=256;
    public const MAX_WINDOW_BYTES=1048576;
    public const MAX_ROWS=200000;
    public const MAX_BYTES=67108864;
    /** Conservative fixed accounting for one campaign row inside the 64 MiB budget. */
    public const CAMPAIGN_ROW_BYTES=256;
    public const MAX_ATTEMPTS=5;
    public const TTL_SECONDS=2592000;
    public const DETAIL_ENDPOINT='https://api.dropi.co/integrations/products/v2/';

    /** Hosts evidenced by the connector audit. api.dropi.co is archived, never downloaded. */
    public const HOSTS=['d39ru7awumhhs2.cloudfront.net'=>'dropi-cdn','api.dropi.co'=>'dropi-api'];
    /** The only host the local attachment resolver will look up or ever read. */
    public const LOCAL_HOST='d39ru7awumhhs2.cloudfront.net';
    /** Attachment mime types the binary phase can legitimately produce. */
    public const LOCAL_MIMES=['image/jpeg','image/png','image/webp'];
    /** Bounded IN() width of the single batched postmeta lookup (chunks beyond it). */
    public const LOCAL_LOOKUP_CHUNK=100;
    public const STATES=['pendiente','reservado','disponible','no_disponible','obsoleto','error_transitorio'];
    public const TRUNCATION_REASONS=['reference_cap','byte_budget','download_cap','source_cut'];
    public const SOURCES=['gallery','photos'];
    public const ROLES=['primary','additional'];

    private const REFERENCE_FIELDS=['media_schema','campaign_id','identity','position','url','url_sha256','host','source','role','supplier_store_id','observed_at','created_at','ignored'];
    private const CAMPAIGN_FIELDS=['campaign_schema','media_schema','campaign_id','identity','external_id','plane','supplier_store_id','state','request_digest','detail_digest','detail_at','source_observed_at','attempts','next_attempt_at','parked','last_error_code','refs_count','bytes','truncated','truncation_reason','ignored','updated_at'];
    private const V1_FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store'];
    private const V2_FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store','supplier_store_id'];

    /** Counters of the last localAttachments() call. It holds no URLs, ids or customer data. */
    private static array $localAudit=['urls'=>0,'hashes'=>0,'queries'=>0,'matched'=>0,'ambiguous'=>0,
        'rejected_urls'=>0,'rejected_rows'=>0,'error'=>false];

    private static function referencesTable(): string
    {
        global $wpdb;
        $name=$wpdb->prefix.'bakata_visible_catalog_media';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$name)) throw new \RuntimeException('Table');
        return $name;
    }

    private static function campaignTable(): string
    {
        global $wpdb;
        $name=$wpdb->prefix.'bakata_visible_catalog_media_campaign';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$name)) throw new \RuntimeException('Table');
        return $name;
    }

    private static function observationTable(): string
    {
        global $wpdb;
        $name=$wpdb->prefix.'bakata_visible_catalog';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$name)) throw new \RuntimeException('Table');
        return $name;
    }

    /** Media is off unless a local mirror of an approved policy explicitly enables it. */
    public static function enabled(): bool
    {
        if (!function_exists('get_option')) return false;
        return get_option(self::ENABLED_OPTION,false)===true;
    }

    /** Read-only active campaign; absent, expired or malformed means no media is shown. */
    public static function activeCampaign(): ?string
    {
        if (!function_exists('get_option')) return null;
        $value=get_option(self::ACTIVE_CAMPAIGN_OPTION,false);
        return is_string($value)&&preg_match('/\A[a-f0-9]{64}\z/D',$value)===1?$value:null;
    }

    public static function canonicalJson(mixed $value): string
    {
        return json_encode($value,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
    }

    public static function campaignId(string $approvalRef,string $mode,string $supplierStoreId): string
    {
        if (preg_match('/\A[A-Za-z0-9_-]{1,64}\z/D',$approvalRef)!==1
            || !in_array($mode,['initial','maintenance'],true)
            || preg_match('/\A[1-9][0-9]{0,9}\z/D',$supplierStoreId)!==1)
            throw new \InvalidArgumentException('Campaign identity');
        return hash('sha256',self::canonicalJson([self::CAMPAIGN_SCHEMA,$approvalRef,$mode,$supplierStoreId]));
    }

    public static function requestDigest(string $campaignId,string $identity,string $externalId): string
    {
        if (preg_match('/\A[a-f0-9]{64}\z/D',$campaignId)!==1
            || preg_match('/\A[a-f0-9]{64}\z/D',$identity)!==1
            || preg_match('/\A[1-9][0-9]{0,29}\z/D',$externalId)!==1)
            throw new \InvalidArgumentException('Request identity');
        return hash('sha256',self::canonicalJson([$campaignId,$identity,$externalId,self::DETAIL_ENDPOINT.$externalId,'GET']));
    }

    /** Digest of the bounded reference set. It never covers raw detail bodies or full URLs. */
    public static function detailDigest(array $campaign,array $refs): string
    {
        $entries=[];
        foreach (array_values($refs) as $ref) {
            $entries[]=['url_sha256'=>$ref['url_sha256'],'host'=>$ref['host'],'source'=>$ref['source'],
                'position'=>(int)$ref['position'],'role'=>$ref['role']];
        }
        return hash('sha256',self::canonicalJson(['state'=>$campaign['state'],'truncated'=>(int)$campaign['truncated'],
            'truncation_reason'=>$campaign['truncation_reason'],'entries'=>$entries]));
    }

    public static function refsDigest(array $refs): string
    {
        $hashes=[];
        foreach ($refs as $ref) $hashes[]=(string)$ref['url_sha256'];
        return hash('sha256',self::canonicalJson($hashes));
    }

    /**
     * Canonical URL check used before persistence. It accepts only the exact
     * canonical form produced by the capture adapter (https, allowlisted host,
     * no credentials/port/query/fragment, decoded segments re-encoded once).
     */
    public static function validateUrl(string $url): string
    {
        $length=strlen($url);
        if ($length<12 || $length>self::MAX_URL_BYTES || preg_match('/\A[\x21-\x7e]+\z/D',$url)!==1)
            throw new \InvalidArgumentException('Media URL');
        $parts=parse_url($url);
        if (!is_array($parts) || ($parts['scheme']??null)!=='https'
            || isset($parts['user']) || isset($parts['pass']) || isset($parts['port'])
            || isset($parts['query']) || isset($parts['fragment']))
            throw new \InvalidArgumentException('Media URL');
        $host=$parts['host']??null;
        if (!is_string($host) || !isset(self::HOSTS[$host])) throw new \InvalidArgumentException('Media host');
        $path=$parts['path']??null;
        if (!is_string($path) || $path==='' || $path[0]!=='/') throw new \InvalidArgumentException('Media path');
        $raw=substr($path,1);
        if ($raw==='') throw new \InvalidArgumentException('Media path');
        $segments=[];
        foreach (explode('/',$raw) as $segment) {
            if ($segment==='') throw new \InvalidArgumentException('Media path');
            $decoded=rawurldecode($segment);
            if ($decoded==='' || $decoded==='.' || $decoded==='..'
                || preg_match('/[\/\\\\?#:\x00-\x20\x7f]/',$decoded)!==0)
                throw new \InvalidArgumentException('Media path');
            $segments[]=rawurlencode($decoded);
        }
        $canonical='https://'.$host.'/'.implode('/',$segments);
        if ($canonical!==$url || str_contains($url,'%00') || preg_match('/%25(?:2f|5c)/i',$url)===1)
            throw new \InvalidArgumentException('Media URL');
        return $host;
    }

    private static function hex(mixed $value): bool
    {
        return is_string($value)&&preg_match('/\A[a-f0-9]{64}\z/D',$value)===1;
    }

    private static function stamp(mixed $value): bool
    {
        if (!is_string($value)||preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$value)!==1) return false;
        $at=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$value,new \DateTimeZone('UTC'));
        return $at!==false && $at->format('Y-m-d\TH:i:s.v\Z')===$value;
    }

    private static function stampOrNull(mixed $value): bool
    {
        return $value===null || self::stamp($value);
    }

    private static function flag(mixed $value): bool
    {
        return $value===0 || $value===1;
    }

    /** MariaDB returns every numeric column as a string through wpdb. */
    private static function number(mixed $value,int $max): ?int
    {
        if (is_int($value)) return $value>=0&&$value<=$max?$value:null;
        if (!is_string($value)||preg_match('/\A[0-9]{1,10}\z/D',$value)!==1) return null;
        $number=(int)$value;
        return $number<=$max?$number:null;
    }

    private static function supplier(mixed $value): bool
    {
        return is_string($value)&&preg_match('/\A[1-9][0-9]{0,9}\z/D',$value)===1;
    }

    private static function keys(array $value,array $expected): bool
    {
        $actual=array_keys($value);sort($actual);sort($expected);
        return $actual===$expected;
    }

    public static function validateReference(array $row): array
    {
        if (!self::keys($row,self::REFERENCE_FIELDS)) throw new \InvalidArgumentException('Media fields');
        if ($row['media_schema']!==self::REFERENCE_SCHEMA) throw new \InvalidArgumentException('Unsupported media schema');
        if (!self::hex($row['campaign_id']) || !self::hex($row['identity'])) throw new \InvalidArgumentException('Media identity');
        if (!is_int($row['position']) || $row['position']<0 || $row['position']>=self::MAX_REFS)
            throw new \InvalidArgumentException('Media position');
        if (!is_string($row['url'])) throw new \InvalidArgumentException('Media URL');
        $host=self::validateUrl($row['url']);
        if (!is_string($row['url_sha256']) || !hash_equals(hash('sha256',$row['url']),$row['url_sha256']))
            throw new \InvalidArgumentException('Media hash');
        if ($row['host']!==self::HOSTS[$host]) throw new \InvalidArgumentException('Media host');
        if (!in_array($row['source'],self::SOURCES,true) || !in_array($row['role'],self::ROLES,true))
            throw new \InvalidArgumentException('Media enums');
        if (!self::supplier($row['supplier_store_id']) || !self::stamp($row['observed_at'])
            || !self::stamp($row['created_at']) || !self::flag($row['ignored']))
            throw new \InvalidArgumentException('Media metadata');
        return $row;
    }

    public static function validateCampaign(array $row): array
    {
        if (!self::keys($row,self::CAMPAIGN_FIELDS)) throw new \InvalidArgumentException('Campaign fields');
        if ($row['campaign_schema']!==self::CAMPAIGN_SCHEMA) throw new \InvalidArgumentException('Unsupported campaign schema');
        if ($row['media_schema']!==self::REFERENCE_SCHEMA) throw new \InvalidArgumentException('Unsupported media schema');
        if (!self::hex($row['campaign_id']) || !self::hex($row['identity'])) throw new \InvalidArgumentException('Campaign identity');
        if (!is_string($row['external_id']) || preg_match('/\A[1-9][0-9]{0,29}\z/D',$row['external_id'])!==1)
            throw new \InvalidArgumentException('Campaign external id');
        if ($row['plane']!=='v2' || !self::supplier($row['supplier_store_id']))
            throw new \InvalidArgumentException('Campaign plane');
        if (!in_array($row['state'],self::STATES,true)) throw new \InvalidArgumentException('Campaign state');
        if ($row['request_digest']!==null && !self::hex($row['request_digest'])) throw new \InvalidArgumentException('Campaign digest');
        if ($row['detail_digest']!==null && !self::hex($row['detail_digest'])) throw new \InvalidArgumentException('Campaign digest');
        if (!self::stampOrNull($row['detail_at']) || !self::stamp($row['source_observed_at'])
            || !self::stampOrNull($row['next_attempt_at']) || !self::stamp($row['updated_at']))
            throw new \InvalidArgumentException('Campaign time');
        if (!is_int($row['attempts']) || $row['attempts']<0 || $row['attempts']>self::MAX_ATTEMPTS)
            throw new \InvalidArgumentException('Campaign attempts');
        if (!self::flag($row['parked']) || !self::flag($row['truncated']) || !self::flag($row['ignored']))
            throw new \InvalidArgumentException('Campaign flags');
        if ($row['last_error_code']!==null && (!is_string($row['last_error_code'])
            || preg_match('/\A[a-z][a-z0-9_]{0,39}\z/D',$row['last_error_code'])!==1))
            throw new \InvalidArgumentException('Campaign error code');
        if (!is_int($row['refs_count']) || $row['refs_count']<0 || $row['refs_count']>self::MAX_REFS
            || !is_int($row['bytes']) || $row['bytes']<0 || $row['bytes']>self::MAX_PRODUCT_URL_BYTES)
            throw new \InvalidArgumentException('Campaign totals');
        if (($row['truncated']===1)!==($row['truncation_reason']!==null)
            || ($row['truncation_reason']!==null && !in_array($row['truncation_reason'],self::TRUNCATION_REASONS,true)))
            throw new \InvalidArgumentException('Campaign truncation');
        if (in_array($row['state'],['reservado','disponible','no_disponible','obsoleto'],true)
            && $row['request_digest']===null)
            throw new \InvalidArgumentException('Campaign request');
        if (in_array($row['state'],['disponible','no_disponible','obsoleto'],true)
            && ($row['detail_digest']===null || $row['detail_at']===null))
            throw new \InvalidArgumentException('Campaign detail');
        if ($row['state']==='error_transitorio' && ($row['last_error_code']===null || $row['parked']!==1))
            throw new \InvalidArgumentException('Campaign error');
        if (in_array($row['state'],['disponible','no_disponible','obsoleto'],true) && $row['parked']!==0)
            throw new \InvalidArgumentException('Campaign parked');
        return $row;
    }

    /** Validates one campaign plus its exact ordered reference set. */
    public static function validateSet(array $campaign,array $refs): array
    {
        $campaign=self::validateCampaign($campaign);
        if (!array_is_list($refs) || count($refs)!==$campaign['refs_count'])
            throw new \InvalidArgumentException('Media set count');
        $bytes=0;$hashes=[];$primary=0;$firstCdn=null;
        foreach ($refs as $index=>$ref) {
            if (!is_array($ref)) throw new \InvalidArgumentException('Media set');
            $ref=self::validateReference($ref);
            if ((int)$ref['position']!==$index || $ref['campaign_id']!==$campaign['campaign_id']
                || $ref['identity']!==$campaign['identity'] || $ref['supplier_store_id']!==$campaign['supplier_store_id']
                || $ref['media_schema']!==$campaign['media_schema'])
                throw new \InvalidArgumentException('Media set binding');
            if (isset($hashes[$ref['url_sha256']])) throw new \InvalidArgumentException('Media set duplicate');
            $hashes[$ref['url_sha256']]=true;
            $bytes+=strlen($ref['url']);
            if ($ref['role']==='primary') {++$primary;$firstCdn=$firstCdn??$index;}
            if ($ref['host']==='dropi-cdn' && $firstCdn===null) $firstCdn=$index;
            $refs[$index]=$ref;
        }
        if ($bytes!==$campaign['bytes']) throw new \InvalidArgumentException('Media set bytes');
        if ($primary>1 || ($primary===1 && $firstCdn!==null && $refs[$firstCdn]['role']!=='primary'))
            throw new \InvalidArgumentException('Media set role');
        if (strlen(self::canonicalJson($refs))>self::MAX_PRODUCT_BYTES
            || strlen(self::canonicalJson(['campaign'=>$campaign,'references'=>$refs]))>self::MAX_DETAIL_BYTES)
            throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
        return $refs;
    }

    private static function tableExists(string $table): bool
    {
        global $wpdb;
        $found=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($table)));
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $found===$table;
    }

    private static function ensureSchema(): void
    {
        global $wpdb;
        $charset=$wpdb->get_charset_collate();
        $refs=self::referencesTable();
        if (!self::tableExists($refs)) {
            $sql="CREATE TABLE IF NOT EXISTS `$refs` (
                media_schema VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                campaign_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                position SMALLINT UNSIGNED NOT NULL,
                url VARCHAR(1024) CHARACTER SET ascii NOT NULL,
                url_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                host VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                source VARCHAR(8) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                role VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                supplier_store_id VARCHAR(10) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                created_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                ignored TINYINT(1) NOT NULL DEFAULT 0,
                PRIMARY KEY(campaign_id,identity,position),
                UNIQUE KEY ref(campaign_id,identity,url_sha256),
                KEY identity(identity),KEY url(url_sha256),KEY campaign_time(campaign_id,observed_at)
            ) ENGINE=InnoDB $charset";
            if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
        }
        $campaign=self::campaignTable();
        if (!self::tableExists($campaign)) {
            $sql="CREATE TABLE IF NOT EXISTS `$campaign` (
                campaign_schema VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                media_schema VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                campaign_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                external_id VARCHAR(30) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                plane VARCHAR(2) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                supplier_store_id VARCHAR(10) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                state VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                request_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
                detail_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
                detail_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NULL,
                source_observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                attempts TINYINT UNSIGNED NOT NULL,
                next_attempt_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NULL,
                parked TINYINT(1) NOT NULL,
                last_error_code VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NULL,
                refs_count SMALLINT UNSIGNED NOT NULL,
                bytes INT UNSIGNED NOT NULL,
                truncated TINYINT(1) NOT NULL,
                truncation_reason VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NULL,
                ignored TINYINT(1) NOT NULL DEFAULT 0,
                updated_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                PRIMARY KEY(campaign_id,identity),KEY identity(identity),KEY campaign_state(campaign_id,state)
            ) ENGINE=InnoDB $charset";
            if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
        }
    }

    private static function lockName(string $table): string
    {
        global $wpdb;
        return 'bk_media_'.substr(hash('sha256',DB_NAME.':'.$table),0,48);
    }

    /**
     * Bounded change detector for the observation table: exact row count,
     * identity count and a 64-bit-per-row SHA-256 prefix sum over the latest set.
     * Media writes must leave it identical.
     */
    private static function observationFingerprint(): array
    {
        global $wpdb;
        $table=self::observationTable();
        $sql="SELECT COUNT(*) n,COUNT(DISTINCT identity) d,
            COALESCE(SUM(CONV(SUBSTRING(SHA2(CONCAT_WS(':',identity,observed_at,digest),256),1,16),16,10)),0) h
            FROM (SELECT t.identity,t.observed_at,t.digest FROM `$table` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at) latest";
        $row=$wpdb->get_row($sql,ARRAY_A);
        if (!is_array($row) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
        foreach (['n','d','h'] as $key)
            if (!isset($row[$key]) || !is_scalar($row[$key])) throw new \RuntimeException('Count');
        return ['n'=>(string)$row['n'],'d'=>(string)$row['d'],'h'=>(string)$row['h']];
    }

    /** Reads and revalidates the latest observation. Only an exact v2 payload is admitted. */
    private static function observationLatest(string $identity): array
    {
        global $wpdb;
        $table=self::observationTable();
        $row=$wpdb->get_row($wpdb->prepare("SELECT identity,observed_at,payload,digest FROM `$table` WHERE identity=%s ORDER BY observed_at DESC LIMIT 1 LOCK IN SHARE MODE",$identity),ARRAY_A);
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        if (!is_array($row)) throw new \InvalidArgumentException('STOP-D9-PLANE');
        $payload=$row['payload']??null;$digest=$row['digest']??null;
        if (!is_string($payload)||!is_string($digest)||!hash_equals(hash('sha256',$payload),$digest))
            throw new \InvalidArgumentException('STOP-D9-PLANE');
        try {$data=json_decode($payload,true,12,JSON_THROW_ON_ERROR);} catch (\JsonException) {throw new \InvalidArgumentException('STOP-D9-PLANE');}
        if (!is_array($data)) throw new \InvalidArgumentException('STOP-D9-PLANE');
        $keys=array_keys($data);sort($keys);
        $v2=self::V2_FIELDS;sort($v2);
        if ($keys!==$v2 || !self::supplier($data['supplier_store_id']??null))
            throw new \InvalidArgumentException('STOP-D9-PLANE');
        $store=$data['store']??null;$external=$data['external_id']??null;
        if (!is_string($store)||trim($store)===''||!is_string($external)
            || preg_match('/\A[1-9][0-9]{0,29}\z/D',$external)!==1
            || !hash_equals(hash('sha256',json_encode([$store,$external],JSON_THROW_ON_ERROR)),$identity))
            throw new \InvalidArgumentException('STOP-D9-PLANE');
        return ['identity'=>$identity,'observed_at'=>$row['observed_at'],'payload'=>$data,
            'supplier_store_id'=>$data['supplier_store_id'],'external_id'=>$external];
    }

    private static function limit90(int $limit): int
    {
        return intdiv($limit*9,10);
    }

    /**
     * Derived slice bound (C-3, A3 review): items per execution slice from
     * local resources only — the 1 MiB window reserve divided by the
     * worst-case per-item reservation (48 KiB detail envelope + fixed
     * overhead), under a technical ceiling. This is a local protection
     * bound, never a provider quota or the census page budget; detail
     * authorization lives in the signed durable grant.
     */
    public static function sliceBound(): int
    {
        $perItem=self::MAX_DETAIL_BYTES+self::ITEM_OVERHEAD_BYTES;
        return min(self::LOCAL_SLICE_TECHNICAL_CEILING,
            intdiv(self::MAX_WINDOW_BYTES,$perItem));
    }

    /** Window reserve: accounted bytes (payload + per-item overhead) <= 1 MiB. */
    public static function windowBytes(array $details): int
    {
        if (count($details)>self::sliceBound()) throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
        $total=0;
        foreach ($details as $detail) {
            if (!is_array($detail) || !isset($detail['bytes']) || !is_int($detail['bytes'])
                || $detail['bytes']<0 || $detail['bytes']>self::MAX_DETAIL_BYTES)
                throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
            $total+=$detail['bytes']+self::ITEM_OVERHEAD_BYTES;
        }
        if ($total>self::MAX_WINDOW_BYTES) throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
        return $total;
    }

    /** Accounted sidecar usage: reference rows plus campaign rows and their fixed overhead. */
    private static function mediaTotals(): array
    {
        global $wpdb;
        $table=self::referencesTable();$campaigns=self::campaignTable();
        $row=$wpdb->get_row("SELECT COUNT(*) n,COALESCE(SUM(OCTET_LENGTH(url)),0) b FROM `$table`",ARRAY_A);
        if (!is_array($row)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        $campaignCount=$wpdb->get_var("SELECT COUNT(*) FROM `$campaigns`");
        if ($campaignCount===null||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        return [(int)$row['n']+(int)$campaignCount,
            (int)$row['b']+self::CAMPAIGN_ROW_BYTES*(int)$campaignCount];
    }

    /** Exact readback of the campaign row and its ordered references. */
    private static function readback(array $campaign,array $refs): void
    {
        global $wpdb;
        $refTable=self::referencesTable();$campTable=self::campaignTable();
        $rows=$wpdb->get_results($wpdb->prepare("SELECT position,url,url_sha256,host,source,role,supplier_store_id FROM `$refTable` WHERE campaign_id=%s AND identity=%s ORDER BY position",$campaign['campaign_id'],$campaign['identity']),ARRAY_A);
        if (!is_array($rows)||$wpdb->last_error!=='') throw new \RuntimeException('Readback');
        $expected=[];$actual=[];
        foreach ($refs as $ref) $expected[]=['position'=>(int)$ref['position'],'url'=>$ref['url'],
            'url_sha256'=>$ref['url_sha256'],'host'=>$ref['host'],'source'=>$ref['source'],
            'role'=>$ref['role'],'supplier_store_id'=>$ref['supplier_store_id']];
        foreach ($rows as $row) $actual[]=['position'=>(int)$row['position'],'url'=>$row['url'],
            'url_sha256'=>$row['url_sha256'],'host'=>$row['host'],'source'=>$row['source'],
            'role'=>$row['role'],'supplier_store_id'=>$row['supplier_store_id']];
        if ($actual!==$expected) throw new \RuntimeException('Readback mismatch');
        $totals=$wpdb->get_row($wpdb->prepare("SELECT COUNT(*) n,COALESCE(SUM(OCTET_LENGTH(url)),0) b FROM `$refTable` WHERE campaign_id=%s AND identity=%s",$campaign['campaign_id'],$campaign['identity']),ARRAY_A);
        if (!is_array($totals)||(int)$totals['n']!==$campaign['refs_count']||(int)$totals['b']!==$campaign['bytes'])
            throw new \RuntimeException('Readback totals');
        $stored=$wpdb->get_row($wpdb->prepare("SELECT state,refs_count,bytes,truncated,truncation_reason,detail_digest,detail_at,ignored FROM `$campTable` WHERE campaign_id=%s AND identity=%s",$campaign['campaign_id'],$campaign['identity']),ARRAY_A);
        if (!is_array($stored)) throw new \RuntimeException('Readback campaign');
        foreach (['state','truncation_reason','detail_digest','detail_at'] as $key)
            if ($stored[$key]!==$campaign[$key]) throw new \RuntimeException('Readback campaign');
        foreach (['refs_count','bytes','truncated','ignored'] as $key)
            if ((int)$stored[$key]!==(int)$campaign[$key]) throw new \RuntimeException('Readback campaign');
    }

    /**
     * Persists one campaign row plus its exact reference set.
     * Returns ['state','inserted','refs','bytes'] or throws with a contract stop code.
     */
    public static function persist(array $campaign,array $refs): array
    {
        global $wpdb;
        if (!self::enabled()) throw new \RuntimeException('STOP-MEDIA-DISABLED');
        $campaign=self::validateCampaign($campaign);
        $refs=self::validateSet($campaign,array_values($refs));
        $refTable=self::referencesTable();$campTable=self::campaignTable();
        // Fixed lock order: the observation writer's own advisory lock first
        // (same name as VisibleCatalogPanel::persist), then the media lock.
        $observationLock=self::lockName(self::observationTable());
        $mediaLock=self::lockName($refTable);
        $prior=$wpdb->suppress_errors(true);
        $observationLocked=false;$mediaLocked=false;$tx=false;
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$observationLock))!=='1')
                throw new \RuntimeException('Busy');
            $observationLocked=true;
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$mediaLock))!=='1')
                throw new \RuntimeException('Busy');
            $mediaLocked=true;
            if (!self::tableExists(self::observationTable())) throw new \InvalidArgumentException('STOP-D9-PLANE');
            self::ensureSchema();
            if ($wpdb->query('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')===false)
                throw new \RuntimeException('Transaction');
            if ($wpdb->query('START TRANSACTION')===false) throw new \RuntimeException('Transaction');
            $tx=true;
            $before=self::observationFingerprint();
            $latest=self::observationLatest($campaign['identity']);
            if ($latest['supplier_store_id']!==$campaign['supplier_store_id']
                || $latest['external_id']!==$campaign['external_id']
                || $latest['observed_at']!==$campaign['source_observed_at'])
                throw new \InvalidArgumentException('STOP-D9-PLANE');
            $existing=$wpdb->get_row($wpdb->prepare("SELECT media_schema,supplier_store_id,state,request_digest,parked,detail_digest,ignored FROM `$campTable` WHERE campaign_id=%s AND identity=%s",$campaign['campaign_id'],$campaign['identity']),ARRAY_A);
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            if (is_array($existing)) {
                if ((int)$existing['ignored']===1) throw new \InvalidArgumentException('Ignored campaign');
                if ($existing['media_schema']!==$campaign['media_schema']
                    || $existing['supplier_store_id']!==$campaign['supplier_store_id'])
                    throw new \InvalidArgumentException('STOP-D9-PLANE');
                if ($existing['state']==='reservado')
                    throw new \InvalidArgumentException('Reservation pending reconciliation');
                if ((int)$existing['parked']===1)
                    throw new \InvalidArgumentException('Reservation parked');
                if ($existing['detail_digest']===null) {
                    // A reconciled pending row may settle the same intent exactly once.
                    if (!is_string($existing['request_digest'])
                        || !hash_equals($existing['request_digest'],$campaign['request_digest']))
                        throw new \InvalidArgumentException('STOP-CONFLICT');
                    [$rows,$bytes]=self::mediaTotals();
                    if ($rows+count($refs)>self::limit90(self::MAX_ROWS)
                        || $bytes+$campaign['bytes']>self::limit90(self::MAX_BYTES))
                        throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
                    if ($wpdb->update($campTable,$campaign,['campaign_id'=>$campaign['campaign_id'],
                        'identity'=>$campaign['identity']])===false) throw new \RuntimeException('Write');
                    $referenceFormats=['%s','%s','%s','%d','%s','%s','%s','%s','%s','%s','%s','%s','%d'];
                    foreach ($refs as $ref)
                        if ($wpdb->insert($refTable,$ref,$referenceFormats)!==1) throw new \RuntimeException('Write');
                    self::readback($campaign,$refs);
                    if (self::observationFingerprint()!==$before) throw new \RuntimeException('Observation changed');
                    if ($wpdb->query('COMMIT')===false) throw new \RuntimeException('Commit');
                    $tx=false;
                    return ['state'=>$campaign['state'],'inserted'=>count($refs),'refs'=>$campaign['refs_count'],'bytes'=>$campaign['bytes']];
                }
                if (!hash_equals($existing['detail_digest'],$campaign['detail_digest']))
                    throw new \InvalidArgumentException('STOP-CONFLICT');
                self::readback($campaign,$refs);
                if (self::observationFingerprint()!==$before) throw new \RuntimeException('Observation changed');
                if ($wpdb->query('COMMIT')===false) throw new \RuntimeException('Commit');
                $tx=false;
                return ['state'=>'replayed','inserted'=>0,'refs'=>$campaign['refs_count'],'bytes'=>$campaign['bytes']];
            }
            [$rows,$bytes]=self::mediaTotals();
            // Reserve the campaign row itself as well as its references.
            if ($rows+count($refs)+1>self::limit90(self::MAX_ROWS)
                || $bytes+$campaign['bytes']+self::CAMPAIGN_ROW_BYTES>self::limit90(self::MAX_BYTES))
                throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
            $campaignFormats=['%s','%s','%s','%s','%s','%s','%s','%s','%s','%s','%s','%s','%d','%s','%d','%s','%d','%d','%d','%s','%d','%s'];
            if ($wpdb->insert($campTable,$campaign,$campaignFormats)!==1) throw new \RuntimeException('Write');
            $referenceFormats=['%s','%s','%s','%d','%s','%s','%s','%s','%s','%s','%s','%s','%d'];
            foreach ($refs as $ref)
                if ($wpdb->insert($refTable,$ref,$referenceFormats)!==1) throw new \RuntimeException('Write');
            self::readback($campaign,$refs);
            if (self::observationFingerprint()!==$before) throw new \RuntimeException('Observation changed');
            if ($wpdb->query('COMMIT')===false) throw new \RuntimeException('Commit');
            $tx=false;
            return ['state'=>$campaign['state'],'inserted'=>count($refs),'refs'=>$campaign['refs_count'],'bytes'=>$campaign['bytes']];
        } finally {
            if ($tx) $wpdb->query('ROLLBACK');
            if ($mediaLocked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$mediaLock));
            if ($observationLocked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$observationLock));
            $wpdb->suppress_errors($prior);
        }
    }

    /** Rollback is a flag: media is hidden, never deleted, and observation counts stay identical. */
    public static function rollback(string $campaignId,string $at): array
    {
        global $wpdb;
        if (preg_match('/\A[a-f0-9]{64}\z/D',$campaignId)!==1 || !self::stamp($at))
            throw new \InvalidArgumentException('Rollback');
        $refTable=self::referencesTable();$campTable=self::campaignTable();
        $observationLock=self::lockName(self::observationTable());
        $mediaLock=self::lockName($refTable);
        $prior=$wpdb->suppress_errors(true);
        $observationLocked=false;$mediaLocked=false;$tx=false;
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$observationLock))!=='1')
                throw new \RuntimeException('Busy');
            $observationLocked=true;
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$mediaLock))!=='1')
                throw new \RuntimeException('Busy');
            $mediaLocked=true;
            if ($wpdb->query('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')===false)
                throw new \RuntimeException('Transaction');
            if ($wpdb->query('START TRANSACTION')===false) throw new \RuntimeException('Transaction');
            $tx=true;
            [$beforeRows,$beforeBytes]=self::mediaTotals();
            $count=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$refTable` WHERE campaign_id=%s",$campaignId));
            if ($count===null||$wpdb->last_error!=='') throw new \RuntimeException('Read');
            $campaigns=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$campTable` WHERE campaign_id=%s",$campaignId));
            if ((int)$campaigns<1) throw new \InvalidArgumentException('Unknown campaign');
            if ($wpdb->query($wpdb->prepare("UPDATE `$refTable` SET ignored=1 WHERE campaign_id=%s",$campaignId))===false
                || $wpdb->query($wpdb->prepare("UPDATE `$campTable` SET ignored=1,updated_at=%s WHERE campaign_id=%s",$at,$campaignId))===false)
                throw new \RuntimeException('Write');
            $ignoredRefs=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$refTable` WHERE campaign_id=%s AND ignored=1",$campaignId));
            if ((int)$ignoredRefs!==(int)$count) throw new \RuntimeException('Readback');
            $ignored=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$campTable` WHERE campaign_id=%s AND ignored=1",$campaignId));
            if ((int)$ignored!==(int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$campTable` WHERE campaign_id=%s",$campaignId)))
                throw new \RuntimeException('Readback');
            [$afterRows,$afterBytes]=self::mediaTotals();
            if ($afterRows!==$beforeRows||$afterBytes!==$beforeBytes) throw new \RuntimeException('Readback totals');
            if ($wpdb->query('COMMIT')===false) throw new \RuntimeException('Commit');
            $tx=false;
            return ['campaign_id'=>$campaignId,'refs'=>(int)$count,'ignored'=>true];
        } finally {
            if ($tx) $wpdb->query('ROLLBACK');
            if ($mediaLocked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$mediaLock));
            if ($observationLocked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$observationLock));
            $wpdb->suppress_errors($prior);
        }
    }

    public const RECONCILE_OUTCOMES=['confirmed-call','no-call-verified'];

    /**
     * Explicit reconciliation of a charged reservation left by a dead process.
     * Nothing is automatic: the row must be `reservado` and the operator must
     * present a 64-hex evidence digest. A confirmed call is parked without
     * retry; only verified no-call evidence returns it to `pendiente`, and the
     * shared census ledger release remains a separate host operation.
     */
    public static function reconcile(string $campaignId,string $identity,string $outcome,
        string $evidenceDigest,string $at): array
    {
        global $wpdb;
        if (!self::hex($campaignId)||!self::hex($identity)
            || !in_array($outcome,self::RECONCILE_OUTCOMES,true)||!self::hex($evidenceDigest)||!self::stamp($at))
            throw new \InvalidArgumentException('Reconciliation');
        $campTable=self::campaignTable();
        $observationLock=self::lockName(self::observationTable());
        $mediaLock=self::lockName(self::referencesTable());
        $prior=$wpdb->suppress_errors(true);
        $observationLocked=false;$mediaLocked=false;$tx=false;
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$observationLock))!=='1')
                throw new \RuntimeException('Busy');
            $observationLocked=true;
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$mediaLock))!=='1')
                throw new \RuntimeException('Busy');
            $mediaLocked=true;
            if ($wpdb->query('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')===false)
                throw new \RuntimeException('Transaction');
            if ($wpdb->query('START TRANSACTION')===false) throw new \RuntimeException('Transaction');
            $tx=true;
            $row=$wpdb->get_row($wpdb->prepare("SELECT state,request_digest FROM `$campTable` WHERE campaign_id=%s AND identity=%s",$campaignId,$identity),ARRAY_A);
            if (!is_array($row)||$row['state']!=='reservado'||!self::hex($row['request_digest']??null))
                throw new \InvalidArgumentException('Not reserved');
            $state=$outcome==='confirmed-call'?'error_transitorio':'pendiente';
            $parked=$outcome==='confirmed-call'?1:0;
            $errorCode=$outcome==='confirmed-call'?'reconciled_call':'reconciled_no_call';
            if ($wpdb->update($campTable,['state'=>$state,'parked'=>$parked,'last_error_code'=>$errorCode,
                'next_attempt_at'=>null,'updated_at'=>$at],
                ['campaign_id'=>$campaignId,'identity'=>$identity])===false)
                throw new \RuntimeException('Write');
            $stored=$wpdb->get_row($wpdb->prepare("SELECT state,ignored FROM `$campTable` WHERE campaign_id=%s AND identity=%s",$campaignId,$identity),ARRAY_A);
            if (!is_array($stored)||$stored['state']!==$state||(int)$stored['ignored']!==0)
                throw new \RuntimeException('Readback');
            if ($wpdb->query('COMMIT')===false) throw new \RuntimeException('Commit');
            $tx=false;
            return ['state'=>$state,'parked'=>$parked,
                'release_authorized'=>$outcome==='no-call-verified','evidence'=>$evidenceDigest];
        } finally {
            if ($tx) $wpdb->query('ROLLBACK');
            if ($mediaLocked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$mediaLock));
            if ($observationLocked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$observationLock));
            $wpdb->suppress_errors($prior);
        }
    }

    /**
     * One batched read per page: campaign rows LEFT JOIN their references.
     * No URL is dereferenced and no per-product query is issued.
     */
    public static function readPage(array $identities,int $now): array
    {
        global $wpdb;
        $empty=['campaign_id'=>null,'error'=>null,'products'=>[]];
        if (!self::enabled()) return $empty;
        $campaign=self::activeCampaign();
        if ($campaign===null) return $empty;
        $ids=[];
        foreach ($identities as $identity)
            if (is_string($identity)&&preg_match('/\A[a-f0-9]{64}\z/D',$identity)===1) $ids[$identity]=true;
        $ids=array_keys($ids);
        if ($ids===[]||count($ids)>100) return $empty;
        $refTable=self::referencesTable();$campTable=self::campaignTable();
        if (!self::tableExists(self::observationTable())||!self::tableExists($refTable)||!self::tableExists($campTable))
            return $empty;
        $placeholders=implode(',',array_fill(0,count($ids),'%s'));
        $obs=self::observationTable();
        $sql="SELECT l.identity,l.observed_at latest_at,l.digest latest_digest,l.payload latest_payload,
                c.campaign_schema,c.media_schema campaign_media_schema,c.state,c.truncated,
                c.truncation_reason,c.detail_at,c.supplier_store_id campaign_supplier,c.ignored campaign_ignored,
                c.refs_count campaign_refs,c.bytes campaign_bytes,
                m.media_schema,m.position,m.url,m.url_sha256,m.host,m.source,m.role,
                m.supplier_store_id reference_supplier,m.ignored reference_ignored
            FROM (SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$obs` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$obs` GROUP BY identity) x
                ON x.identity=t.identity AND x.latest_at=t.observed_at) l
            JOIN `$campTable` c ON c.identity=l.identity AND c.source_observed_at=l.observed_at
            LEFT JOIN `$refTable` m ON m.campaign_id=c.campaign_id AND m.identity=c.identity AND m.ignored=0
            WHERE c.campaign_id=%s AND c.ignored=0 AND c.identity IN ($placeholders)
            ORDER BY l.identity,m.position";
        $rows=$wpdb->get_results($wpdb->prepare($sql,$campaign,...$ids),ARRAY_A);
        if (!is_array($rows)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        $products=[];$error=null;$expected=[];
        foreach ($rows as $row) {
            if (!is_array($row)) {$error='schema';continue;}
            $identity=$row['identity']??null;
            if (!is_string($identity)||!in_array($identity,$ids,true)) continue;
            // The media query derives latest in the same statement and joins on
            // source_observed_at = latest_at, so payload and media share one snapshot.
            $payload=$row['latest_payload']??null;$digest=$row['latest_digest']??null;
            if (!is_string($payload)||!is_string($digest)||!hash_equals(hash('sha256',$payload),$digest)) {$error='schema';continue;}
            try {$data=json_decode($payload,true,12,JSON_THROW_ON_ERROR);} catch (\JsonException) {$error='schema';continue;}
            if (!is_array($data)) {$error='schema';continue;}
            $keys=array_keys($data);sort($keys);$v2=self::V2_FIELDS;sort($v2);
            if ($keys!==$v2||!self::supplier($data['supplier_store_id']??null)) {$error='schema';continue;}
            $supplier=$data['supplier_store_id'];
            $campaignIgnored=self::number($row['campaign_ignored']??null,1);
            $truncated=self::number($row['truncated']??null,1);
            if (($row['campaign_schema']??null)!==self::CAMPAIGN_SCHEMA
                || ($row['campaign_media_schema']??null)!==self::REFERENCE_SCHEMA
                || !in_array($row['state']??null,self::STATES,true)
                || $campaignIgnored!==0 || $truncated===null
                || !self::supplier($row['campaign_supplier']??null)) {$error='schema';unset($products[$identity]);continue;}
            if (!isset($products[$identity])) {
                $campaignRefs=self::number($row['campaign_refs']??null,self::MAX_REFS);
                $campaignBytes=self::number($row['campaign_bytes']??null,self::MAX_PRODUCT_URL_BYTES);
                if ($campaignRefs===null||$campaignBytes===null) {$error='schema';unset($products[$identity]);continue;}
                $expected[$identity]=['refs'=>$campaignRefs,'bytes'=>$campaignBytes];
                $entry=['state'=>$row['state'],'truncated'=>$truncated===1,
                    'truncation_reason'=>$row['truncation_reason']??null,'stale'=>false,
                    'supplier_mismatch'=>$row['campaign_supplier']!==$supplier,'refs'=>[]];
                if (!$entry['truncated']) $entry['truncation_reason']=null;
                elseif (!in_array($entry['truncation_reason'],self::TRUNCATION_REASONS,true)) {$error='schema';continue;}
                $detailAt=null;
                if (is_string($row['detail_at']??null)&&self::stamp($row['detail_at'])) $detailAt=strtotime($row['detail_at']);
                if ($detailAt!==null&&$now-$detailAt>self::TTL_SECONDS) {
                    $entry['stale']=true;
                    if ($entry['state']==='disponible') $entry['state']='obsoleto';
                }
                if ($entry['supplier_mismatch']) {$entry['refs']=[];$error='supplier-mismatch';}
                $products[$identity]=$entry;
            }
            if ($products[$identity]['supplier_mismatch']||$row['media_schema']===null) continue;
            $position=self::number($row['position']??null,self::MAX_REFS-1);
            $referenceIgnored=self::number($row['reference_ignored']??null,1);
            $urlHost=null;
            if (is_string($row['url']??null)) {
                try {$urlHost=self::validateUrl($row['url']);} catch (\InvalidArgumentException) {$urlHost=null;}
            }
            if ($row['media_schema']!==self::REFERENCE_SCHEMA || $position===null || $urlHost===null
                || self::HOSTS[$urlHost]!==$row['host']
                || !in_array($row['source'],self::SOURCES,true)||!in_array($row['role'],self::ROLES,true)
                || !self::supplier($row['reference_supplier']??null)||$referenceIgnored!==0
                || !is_string($row['url_sha256']??null)
                || !hash_equals(hash('sha256',$row['url']),$row['url_sha256'])) {$error='schema';unset($products[$identity]);continue;}
            if ($row['reference_supplier']!==$supplier) {
                $products[$identity]['supplier_mismatch']=true;$products[$identity]['refs']=[];
                $error='supplier-mismatch';continue;
            }
            $products[$identity]['refs'][]=['position'=>$position,'url'=>$row['url'],
                'host'=>$row['host'],'source'=>$row['source'],'role'=>$row['role']];
        }
        foreach ($products as $identity=>$entry) {
            if ($entry['supplier_mismatch']) continue;
            $positions=array_column($entry['refs'],'position');
            if ((in_array($entry['state'],['disponible','obsoleto'],true)&&$entry['refs']===[])
                || ($entry['state']==='no_disponible'&&$entry['refs']!==[])
                || $positions!==($positions===[]?[]:range(0,count($positions)-1))
                || count($entry['refs'])!==$expected[$identity]['refs']
                || array_sum(array_map('strlen',array_column($entry['refs'],'url')))!==$expected[$identity]['bytes']) {
                unset($products[$identity]);$error='schema';continue;
            }
            $primary=array_keys(array_column($entry['refs'],'role'),'primary');
            if (count($primary)>1||($primary!==[]&&$primary[0]!==0)) {
                unset($products[$identity]);$error='schema';
            }
        }
        return ['campaign_id'=>$campaign,'error'=>$error,'products'=>$products];
    }

    /**
     * Read-only post-restore audit: campaign rows whose source_observed_at is no
     * longer the latest (or whose supplier moved). Orphans are hidden by the
     * read join; this only counts them. Nothing is deleted or repaired here.
     */
    public static function auditOrphans(): array
    {
        global $wpdb;
        $campaigns=self::campaignTable();$obs=self::observationTable();
        $total=$wpdb->get_var("SELECT COUNT(*) FROM `$campaigns`");
        if ($total===null||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        $bound=$wpdb->get_var("SELECT COUNT(*) FROM `$campaigns` c JOIN (
                SELECT t.identity,t.observed_at,t.payload FROM `$obs` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$obs` GROUP BY identity) x
                ON x.identity=t.identity AND x.latest_at=t.observed_at) l
            ON l.identity=c.identity AND l.observed_at=c.source_observed_at
            WHERE JSON_VALUE(l.payload,'$.supplier_store_id')=c.supplier_store_id");
        if ($bound===null||$wpdb->last_error!=='') throw new \RuntimeException('Read');
        $total=(int)$total;$bound=(int)$bound;
        if ($bound<0||$bound>$total) throw new \RuntimeException('Count');
        return ['campaigns'=>$total,'bound'=>$bound,'orphans'=>$total-$bound];
    }

    /** Only a positive attachment id or a site-relative path crosses the image seam. */
    private static function localRef(mixed $ref): ?string
    {
        if (is_int($ref)) $ref=(string)$ref;
        if (!is_string($ref)||$ref==='') return null;
        if (preg_match('/\A[1-9][0-9]{0,19}\z/D',$ref)===1) return $ref;
        if (preg_match('#\A/(?!/)[A-Za-z0-9._~!$&\'()*+,;=:@%/-]*\z#D',$ref)===1) return $ref;
        return null;
    }

    /** Counters of the last localAttachments() call; never contains URLs, ids or customer data. */
    public static function localAudit(): array
    {
        return self::$localAudit;
    }

    /**
     * Default WordPress-only local resolver for funnelImages(): maps canonical
     * CDN URLs to already existing attachment ids whose
     * `_bakata_dropi_photo_key` equals sha256(url).
     *
     * One batched postmeta query per bounded chunk of hashes (never one query
     * per card), and only the evidenced CDN host is looked up. It never
     * downloads, creates attachments or writes binaries; a URL without an
     * unambiguous local attachment simply stays out of the map (pending).
     * A hash with more than one valid attachment is dropped fail-closed and
     * counted in localAudit()['ambiguous'].
     *
     * @param list<string> $urls
     * @return array<string,int> url sha256 => positive attachment id
     */
    public static function localAttachments(array $urls): array
    {
        self::$localAudit=['urls'=>0,'hashes'=>0,'queries'=>0,'matched'=>0,'ambiguous'=>0,
            'rejected_urls'=>0,'rejected_rows'=>0,'error'=>false];
        if (!self::enabled()) return [];
        global $wpdb;
        if (!is_object($wpdb)||!method_exists($wpdb,'prepare')||!method_exists($wpdb,'get_results')) return [];
        $postmeta=$wpdb->postmeta??null;$posts=$wpdb->posts??null;
        if (!is_string($postmeta)||!is_string($posts)
            ||preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$postmeta)!==1
            ||preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$posts)!==1) return [];
        $hashes=[];
        foreach ($urls as $url) {
            ++self::$localAudit['urls'];
            if (!is_string($url)) {++self::$localAudit['rejected_urls'];continue;}
            try {$host=self::validateUrl($url);} catch (\InvalidArgumentException) {++self::$localAudit['rejected_urls'];continue;}
            if ($host!==self::LOCAL_HOST) {++self::$localAudit['rejected_urls'];continue;}
            $hashes[hash('sha256',$url)]=true;
        }
        $hashes=array_keys($hashes);
        self::$localAudit['hashes']=count($hashes);
        if ($hashes===[]) return [];
        $candidates=[];
        foreach (array_chunk($hashes,self::LOCAL_LOOKUP_CHUNK) as $chunk) {
            $allowed=array_fill_keys($chunk,true);
            $placeholders=implode(',',array_fill(0,count($chunk),'%s'));
            $sql="SELECT pm.meta_value photo_key,p.ID attachment_id,p.post_type,p.post_status,p.post_mime_type
                FROM `$postmeta` pm INNER JOIN `$posts` p ON p.ID=pm.post_id
                WHERE pm.meta_key=%s AND pm.meta_value IN ($placeholders)
                ORDER BY p.ID ASC";
            $rows=$wpdb->get_results($wpdb->prepare($sql,'_bakata_dropi_photo_key',...$chunk),ARRAY_A);
            ++self::$localAudit['queries'];
            if (!is_array($rows)||$wpdb->last_error!=='') {
                // Fail closed: a partial or failed lookup never yields a mapping.
                self::$localAudit['error']=true;
                return [];
            }
            foreach ($rows as $row) {
                if (!is_array($row)) {++self::$localAudit['rejected_rows'];continue;}
                $hash=$row['photo_key']??null;$id=$row['attachment_id']??null;
                if (!self::hex($hash)||!isset($allowed[$hash])) {++self::$localAudit['rejected_rows'];continue;}
                if (!is_int($id)&&!is_string($id)) {++self::$localAudit['rejected_rows'];continue;}
                $id=(string)$id;
                if (preg_match('/\A[1-9][0-9]{0,17}\z/D',$id)!==1||(string)(int)$id!==$id) {
                    ++self::$localAudit['rejected_rows'];continue;
                }
                if (($row['post_type']??null)!=='attachment'||($row['post_status']??null)!=='inherit'
                    ||!in_array($row['post_mime_type']??null,self::LOCAL_MIMES,true)) {
                    ++self::$localAudit['rejected_rows'];continue;
                }
                $candidates[$hash][(int)$id]=true;
            }
        }
        $map=[];
        foreach ($candidates as $hash=>$ids) {
            if (count($ids)!==1) {++self::$localAudit['ambiguous'];continue;}
            $map[$hash]=(int)array_key_first($ids);
            ++self::$localAudit['matched'];
        }
        return $map;
    }

    /**
     * Data shape consumed by the FunnelPanel seam (no UI): one batched read for
     * the whole page, keyed by canonical identity:
     * ['status'=>'available'|'pending'|'unavailable','main'=>?string,
     *  'gallery'=>list<string>,'alt'=>string].
     * Canonical provider URLs are never returned here: the seam accepts only
     * local attachment refs. Without an explicit resolver the default
     * WordPress resolver (localAttachments) maps every URL of the page in one
     * batched lookup; `$localResolver`, when given, is an optional
     * callable(string $url): mixed returning such a ref per URL (tests or a
     * custom caller) and takes precedence over the default.
     */
    public static function funnelImages(array $identities,int $now,?callable $localResolver=null): array
    {
        $out=[];
        foreach ($identities as $identity)
            if (is_string($identity)&&preg_match('/\A[a-f0-9]{64}\z/D',$identity)===1)
                $out[$identity]=['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>''];
        if ($out===[]) return [];
        $page=self::readPage(array_keys($out),$now);
        $eligible=[];
        foreach ($out as $identity=>$default) {
            $media=$page['products'][$identity]??null;
            if (!is_array($media)) continue; // no campaign row: honest pending default
            if ($media['supplier_mismatch']) {
                $out[$identity]=['status'=>'unavailable','main'=>null,'gallery'=>[],'alt'=>''];
                continue;
            }
            if ($media['state']==='no_disponible') {
                $out[$identity]=['status'=>'unavailable','main'=>null,'gallery'=>[],'alt'=>''];
                continue;
            }
            if (!in_array($media['state'],['disponible','obsoleto'],true)) continue;
            $urls=[];
            foreach ($media['refs'] as $ref)
                if (is_string($ref['url']??null)) $urls[]=$ref['url'];
            if ($urls!==[]) $eligible[$identity]=$urls;
        }
        if ($eligible===[]) return $out;
        $batch=[];
        if ($localResolver===null) {
            $unique=[];
            foreach ($eligible as $urls) foreach ($urls as $url) $unique[$url]=true;
            $batch=self::localAttachments(array_keys($unique));
        }
        foreach ($eligible as $identity=>$urls) {
            $resolved=[];
            foreach ($urls as $url) {
                $local=$localResolver===null
                    ? self::localRef($batch[hash('sha256',$url)]??null)
                    : self::localRef($localResolver($url));
                if ($local!==null&&!in_array($local,$resolved,true)) $resolved[]=$local;
            }
            if ($resolved===[]) continue;
            $out[$identity]=['status'=>'available','main'=>$resolved[0],
                'gallery'=>array_slice($resolved,1),'alt'=>''];
        }
        return $out;
    }

    /**
     * Registers the Product First funnel provider. Registration is inert
     * outside WordPress or while media is disabled (the default): in those
     * cases no filter is added and nothing is queried.
     */
    public static function register(): void
    {
        try {
            if (!function_exists('add_filter')||!self::enabled()) return;
            add_filter(self::FUNNEL_FILTER,[self::class,'funnelFilter'],10,2);
        } catch (\Throwable) {
            // Registration must never break plugin loading.
        }
    }

    /**
     * Provider for `bakata_funnel_product_images`: one funnelImages() call per
     * page for the canonical identities, returning the four-key map consumed
     * by FunnelPanel. Fail-closed: when media is disabled, when no canonical
     * identity survives validation, or on any database/environment error, the
     * incoming $images value is returned unchanged and nothing is logged
     * (no URLs, ids or personal data ever reach a log here).
     */
    public static function funnelFilter(mixed $images,mixed $identities): mixed
    {
        try {
            if (!self::enabled()) return $images;
            if (!is_array($identities)) return $images;
            $ids=[];
            foreach ($identities as $identity) {
                if (!is_string($identity)||preg_match('/\A[a-f0-9]{64}\z/D',$identity)!==1) continue;
                $ids[$identity]=true;
            }
            $ids=array_keys($ids);
            if ($ids===[]) return $images;
            $result=self::funnelImages($ids,time());
            if (!is_array($result)) return $images;
            foreach ($result as $identity=>$entry) {
                if (!is_string($identity)||preg_match('/\A[a-f0-9]{64}\z/D',$identity)!==1
                    ||!is_array($entry)||array_keys($entry)!==['status','main','gallery','alt']
                    ||!in_array($entry['status']??null,['available','pending','unavailable'],true)
                    ||!(($entry['main']??null)===null||is_string($entry['main']??null))
                    ||!is_array($entry['gallery']??null)||!array_is_list($entry['gallery'])
                    ||!is_string($entry['alt']??null)) return $images;
            }
            return $result;
        } catch (\Throwable) {
            return $images;
        }
    }
}
