<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Strict, synthetic-only local view. No ledger access or request-controlled paths. */
final class FunnelPublishedView
{
    public const PATH='/run/bakata-funnel-view/funnel.json';
    public const MAX_BYTES=131072;
    public const MAX_AGE=900;
    public static function enabled(): bool { return getenv('BAKATA_FUNNEL_AUTO')==='1'; }
    private static function keys(array $v,array $expected): void {
        $keys=array_keys($v); sort($keys); sort($expected);
        if ($keys!==$expected) throw new \InvalidArgumentException();
    }
    private static function integer($v,int $low,int $high): void {
        if (!is_int($v)||$v<$low||$v>$high) throw new \InvalidArgumentException();
    }
    public static function decode(string $raw,int $now): array {
        if (strlen($raw)<1||strlen($raw)>self::MAX_BYTES) throw new \InvalidArgumentException();
        $d=json_decode($raw,true,32,JSON_THROW_ON_ERROR);
        self::keys($d,['schema','mode','run_id','report_digest','as_of','published_at','scanned','counts','budget','truncated','coverage_verified','commercial_authorized','provider_queries','rows']);
        if ($d['schema']!=='bakata-bif-view-v1'||$d['mode']!=='synthetic'||$d['coverage_verified']!==false||$d['commercial_authorized']!==false||$d['provider_queries']!==0||!is_bool($d['truncated'])) throw new \InvalidArgumentException();
        foreach (['run_id','report_digest'] as $k) if (!is_string($d[$k])||!preg_match('/\A[0-9a-f]{64}\z/D',$d[$k])) throw new \InvalidArgumentException();
        self::integer($d['as_of'],1,$now); self::integer($d['published_at'],$d['as_of'],$now);
        if ($now-$d['as_of']>86400||$now-$d['published_at']>self::MAX_AGE) throw new \OutOfRangeException();
        self::integer($d['scanned'],0,1000); self::integer($d['budget'],1,20);
        self::keys($d['counts'],['blocked','review','excluded','watch','shortlisted']);
        foreach ($d['counts'] as $n) self::integer($n,0,1000);
        if (array_sum($d['counts'])!==$d['scanned']||$d['counts']['shortlisted']>$d['budget']||!is_array($d['rows'])||!array_is_list($d['rows'])||count($d['rows'])!==$d['counts']['shortlisted']) throw new \InvalidArgumentException();
        $seen=[];
        foreach ($d['rows'] as $index=>$r) {
            self::keys($r,['research_rank','product_ref','title','stock_reported','observed_at','selection_reasons','quality_flags','source_digest','page_sha256','market_fixture_digest','cost_digest','market_status','action','blockers','min_price_minor','price_minor','contribution_minor','cpa_minor','roas']);
            self::integer($r['research_rank'],1,$d['budget']);
            if ($r['research_rank']!==$index+1) throw new \InvalidArgumentException();
            if (!is_string($r['product_ref'])||!preg_match('/\Abif-[0-9a-f]{32}\z/D',$r['product_ref'])||isset($seen[$r['product_ref']])) throw new \InvalidArgumentException();
            $seen[$r['product_ref']]=true;
            self::integer($r['stock_reported'],1,1000000);
            self::integer($r['observed_at'],1,$d['as_of']);
            foreach (['source_digest','page_sha256'] as $k) if (!is_string($r[$k])||!preg_match('/\A[0-9a-f]{64}\z/D',$r[$k])) throw new \InvalidArgumentException();
            foreach (['market_fixture_digest','cost_digest'] as $k) if ($r[$k]!==null&&(!is_string($r[$k])||!preg_match('/\A[0-9a-f]{64}\z/D',$r[$k]))) throw new \InvalidArgumentException();
            if (!is_array($r['selection_reasons'])||!array_is_list($r['selection_reasons'])||$r['selection_reasons']!==['research-budget-selected']||!is_array($r['quality_flags'])||!array_is_list($r['quality_flags'])||count($r['quality_flags'])>20) throw new \InvalidArgumentException();
            foreach (array_merge($r['selection_reasons'],$r['quality_flags']) as $reason) if (!is_string($reason)||!preg_match('/\A[a-z0-9-]{1,96}\z/D',$reason)) throw new \InvalidArgumentException();
            if (count(array_unique($r['quality_flags']))!==count($r['quality_flags'])) throw new \InvalidArgumentException();
            if (!is_string($r['title'])||trim($r['title'])===''||strlen($r['title'])>1200||preg_match('/[\x00-\x1f]/',$r['title'])||$r['action']!=='hold'||!in_array($r['market_status'],['ok','empty','blocked','error','missing'],true)) throw new \InvalidArgumentException();
            if (!is_array($r['blockers'])||!array_is_list($r['blockers'])||count($r['blockers'])>20||!in_array('synthetic-evidence',$r['blockers'],true)) throw new \InvalidArgumentException();
            foreach ($r['blockers'] as $b) if (!is_string($b)||!preg_match('/\A[a-z0-9-]{1,96}\z/D',$b)) throw new \InvalidArgumentException();
            foreach (['min_price_minor','price_minor','contribution_minor','cpa_minor'] as $k) if ($r[$k]!==null) self::integer($r[$k],$k==='contribution_minor'?-6000000000000:($k==='cpa_minor'?0:1),1000000000000);
            if ($r['roas']!==null&&(!is_string($r['roas'])||!preg_match('/\A[0-9]{1,13}\.[0-9]{2}\z/D',$r['roas']))) throw new \InvalidArgumentException();
            if ($r['price_minor']===null) {
                if ($r['contribution_minor']!==null||$r['cpa_minor']!==null||$r['roas']!==null) throw new \InvalidArgumentException();
            } elseif ($r['contribution_minor']===null||$r['cpa_minor']!==max(0,$r['contribution_minor'])||(($r['contribution_minor']>0)!==($r['roas']!==null))) throw new \InvalidArgumentException();
        }
        return $d;
    }
    public static function read(string $path=self::PATH,?int $now=null): array {
        $now=$now??time();
        $fail=static fn(string $status):array=>['status'=>$status,'data'=>null];
        clearstatcache(true,$path);
        if (is_link($path)) return $fail('invalid');
        if (!file_exists($path)) return $fail('missing');
        if (!is_file($path)) return $fail('invalid');
        $f=@fopen($path,'rb');
        if ($f===false) return $fail('invalid');
        try {
            $s=fstat($f);
            if ($s===false||($s['mode']&0170000)!==0100000||($s['mode']&0027)!==0||$s['nlink']!==1||$s['size']<1||$s['size']>self::MAX_BYTES||$s['mtime']>$now) return $fail('invalid');
            if ($now-$s['mtime']>self::MAX_AGE) return $fail('stale');
            $raw=stream_get_contents($f,self::MAX_BYTES+1);
            if (!is_string($raw)||strlen($raw)!==$s['size']) return $fail('invalid');
            return ['status'=>'fresh','data'=>self::decode($raw,$now)];
        } catch (\OutOfRangeException $e) { return $fail('stale'); }
        catch (\Throwable $e) { return $fail('invalid'); }
        finally { fclose($f); }
    }
}
