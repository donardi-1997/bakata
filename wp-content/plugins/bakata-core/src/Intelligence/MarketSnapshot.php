<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Strict contract for the weekly market projection (bakata-market-report-v1). */
final class MarketSnapshot
{
    public const MAX_BYTES=262144;
    public const STATUS=[
        'evaluable'=>'Evaluable: margen positivo a precio de mercado',
        'needs_costs'=>'Falta costo de proveedor y envío para decidir',
        'weak_evidence'=>'Evidencia débil (1 listado)',
        'no_price'=>'Coincidencias sin precio publicado',
        'no_evidence'=>'Sin evidencia en fuentes permitidas',
        'negative_margin'=>'Margen negativo a precio de mercado',
    ];
    public const COMPETITION=['sin_evidencia'=>'Sin evidencia','baja'=>'Baja','media'=>'Media','alta'=>'Alta'];
    public const STATES=['confirmed'=>'Confirmada (GTIN o revisión)','probable'=>'Probable'];
    public const DROPI=[
        'fresh'=>'Dropi actualizado',
        'stale'=>'Captura Dropi vencida (>1 día)',
        'not_captured'=>'Sin captura Dropi',
        'no_dropi_id'=>'Sin ID de producto Dropi',
        'not_loaded'=>'Captura Dropi no cargada',
        'invalid_future'=>'Captura Dropi inválida',
    ];

    private static function ck(bool $ok): void { if (!$ok) { throw new \InvalidArgumentException('Invalid market projection.'); } }
    private static function keys(mixed $v,array $keys): void { self::ck(is_array($v) && !array_is_list($v) && array_keys($v)===$keys); }
    private static function text(mixed $v,int $max,bool $nullable=false): void
    {
        if ($nullable && $v===null) { return; }
        self::ck(is_string($v) && $v!=='' && strlen($v)<=$max*4 && mb_strlen($v,'UTF-8')<=$max && preg_match('/[\x00-\x1F\x7F]/',$v)!==1);
    }
    private static function int(mixed $v,bool $nullable=false,int $min=0,int $max=PHP_INT_MAX): void
    {
        if ($nullable && $v===null) { return; }
        self::ck(is_int($v) && $v>=$min && $v<=$max);
    }
    private static function dec(mixed $v): void { self::ck($v===null || (is_string($v) && preg_match('/\A-?\d{1,6}\.\d{1,2}\z/',$v)===1)); }
    private static function ref(mixed $v): void { self::ck(is_string($v) && preg_match('/\A[A-Za-z0-9._-]{1,64}\z/',$v)===1); }
    private static function utc(mixed $v): void
    {
        if ($v===null) { return; }
        self::text($v,32);
        $date=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:sP',$v);
        self::ck($date!==false && $date->format('Y-m-d\TH:i:sP')===$v && str_ends_with($v,'+00:00'));
    }
    private static function url(mixed $v): void
    {
        self::text($v,2048);
        $p=parse_url($v);
        self::ck(is_array($p) && ($p['scheme']??'')==='https' && isset($p['host']) && !isset($p['user'],$p['pass']) && !isset($p['port']));
    }

    private static function acquisition(mixed $a): void
    {
        self::keys($a,['blocked','budgeted_opener_attempts','changed','coverage_verified','elapsed_ms',
            'first_observed','http_error','logical_gets','model_calls','ok','operations','other',
            'unchanged','unique_observed','unparseable']);
        self::ck($a['coverage_verified']===false && $a['model_calls']===0);
        foreach (['blocked','changed','elapsed_ms','first_observed','http_error','logical_gets','ok',
                  'operations','other','unchanged','unique_observed','unparseable'] as $key) {
            self::int($a[$key],false,0,1000000000);
        }
        self::int($a['budgeted_opener_attempts'],true,0,1000000000);
        self::ck($a['operations']===$a['ok']+$a['blocked']+$a['http_error']+$a['unparseable']+$a['other']);
        self::ck($a['unique_observed']===$a['first_observed']+$a['changed']+$a['unchanged']);
    }

    public static function decode(string $raw): array
    {
        self::ck(strlen($raw)>0 && strlen($raw)<=self::MAX_BYTES);
        $d=json_decode($raw,true,8,JSON_THROW_ON_ERROR);
        if (is_array($d) && array_key_exists('acquisition',$d)) {
            self::keys($d,['acquisition','approval_granted','blocked','candidates','generated_at','run_id','schema','sources']);
            self::acquisition($d['acquisition']);
        } else {
            self::keys($d,['approval_granted','blocked','candidates','generated_at','run_id','schema','sources']);
        }
        self::ck($d['schema']==='bakata-market-report-v1' && $d['approval_granted']===false);
        self::int($d['run_id'],false,1);
        self::ck(is_string($d['generated_at']) && \DateTimeImmutable::createFromFormat(DATE_ATOM,$d['generated_at'])!==false);
        self::ck(is_array($d['sources']) && array_is_list($d['sources']) && count($d['sources'])<=40);
        foreach ($d['sources'] as $s) { self::ref($s); }
        self::ck(is_array($d['blocked']) && array_is_list($d['blocked']) && count($d['blocked'])<=40);
        foreach ($d['blocked'] as $b) { self::keys($b,['reason','source']); self::ref($b['source']); self::text($b['reason'],300); }
        self::ck(is_array($d['candidates']) && array_is_list($d['candidates']) && count($d['candidates'])<=60);
        $legacyKeys=['breakeven_roas','competition','confirmed','dropi_base_price_minor','dropi_status','dropi_stock',
            'id','listings','margin_pct','market','market_to_base_ratio','matched','max_cpa_minor',
            'min_viable_price_minor','missing_inputs','name','risks','sources_with_match','status'];
        $extendedKeys=['breakeven_roas','competition','confirmed','dropi_approval_ref','dropi_base_price_minor',
            'dropi_capture_at','dropi_capture_sha256','dropi_sku','dropi_status','dropi_stock',
            'dropi_stock_reported','dropi_type','id','listings','margin_pct','market','market_to_base_ratio',
            'matched','max_cpa_minor','min_viable_price_minor','missing_inputs','name','risks','sources_with_match','status'];
        foreach ($d['candidates'] as &$c) {
            self::ck(is_array($c) && !array_is_list($c));
            if (array_keys($c)===$legacyKeys) {
                foreach (['dropi_approval_ref','dropi_capture_at','dropi_capture_sha256','dropi_sku',
                          'dropi_stock_reported','dropi_type'] as $key) { $c[$key]=null; }
                ksort($c);
            } else {
                self::keys($c,$extendedKeys);
            }
            self::ck(isset(self::DROPI[$c['dropi_status']]));
            // Dropi facts are only shown when fresh; stale or missing data stays unknown.
            if ($c['dropi_status']!=='fresh') {
                self::ck($c['dropi_base_price_minor']===null && $c['dropi_stock']===null && $c['market_to_base_ratio']===null);
            }
            self::int($c['dropi_base_price_minor'],true,1); self::int($c['dropi_stock'],true,0);
            self::utc($c['dropi_capture_at']);
            self::ck($c['dropi_capture_sha256']===null
                || (is_string($c['dropi_capture_sha256']) && preg_match('/\A[a-f0-9]{64}\z/',$c['dropi_capture_sha256'])===1));
            self::ck($c['dropi_approval_ref']===null
                || (is_string($c['dropi_approval_ref']) && preg_match('/\A[A-Za-z0-9._-]{1,128}\z/',$c['dropi_approval_ref'])===1));
            self::text($c['dropi_sku'],128,true);
            self::ck($c['dropi_type']===null || in_array($c['dropi_type'],['simple','unresolved'],true));
            self::int($c['dropi_stock_reported'],true,0,1000000);
            self::dec($c['market_to_base_ratio']);
            self::ref($c['id']); self::text($c['name'],300);
            self::ck(isset(self::STATUS[$c['status']]) && isset(self::COMPETITION[$c['competition']]));
            self::int($c['matched'],false,0,10000); self::int($c['confirmed'],false,0,$c['matched']);
            self::int($c['sources_with_match'],false,0,40);
            if ($c['market']!==null) {
                self::keys($c['market'],['max','median','min','n']);
                foreach (['min','median','max'] as $k) { self::int($c['market'][$k],false,1); }
                self::int($c['market']['n'],false,1,10000);
                self::ck($c['market']['min']<=$c['market']['median'] && $c['market']['median']<=$c['market']['max']);
            }
            self::int($c['min_viable_price_minor'],true,1); self::int($c['max_cpa_minor'],true,0);
            self::dec($c['margin_pct']); self::dec($c['breakeven_roas']);
            // Economics only exist when no input is missing.
            self::ck(is_array($c['missing_inputs']) && array_is_list($c['missing_inputs'])
                && array_diff($c['missing_inputs'],['supplier_cost_minor','shipping_minor'])===[]);
            if ($c['missing_inputs']!==[]) {
                self::ck($c['min_viable_price_minor']===null && $c['margin_pct']===null && $c['max_cpa_minor']===null && $c['breakeven_roas']===null);
            }
            self::ck(is_array($c['risks']) && array_is_list($c['risks']) && count($c['risks'])<=6);
            foreach ($c['risks'] as $r) { self::text($r,200); }
            self::ck(is_array($c['listings']) && array_is_list($c['listings']) && count($c['listings'])<=5);
            foreach ($c['listings'] as $l) {
                self::keys($l,['available','price_change_pct','price_minor','seller','source','state','title','url']);
                self::ref($l['source']); self::ck(isset(self::STATES[$l['state']]));
                self::int($l['price_minor'],true,1); self::ck($l['available']===null || is_bool($l['available']));
                self::text($l['seller'],120,true); self::text($l['title'],300); self::url($l['url']);
                self::ck($l['price_change_pct']===null || (is_string($l['price_change_pct']) && preg_match('/\A-?\d{1,5}\.\d\z/',$l['price_change_pct'])===1));
            }
        }
        unset($c);
        return $d;
    }

    public static function money(?int $minor): string
    {
        return $minor===null?'Desconocido':'COP '.number_format(intdiv($minor,100),0,',','.');
    }
}
