<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

/** Bounded read-only reader for the observed commercial funnel publication. */
final class CommercialFunnelPublishedView
{
    public const PATH='/run/bakata-commercial-funnel-view/commercial-funnel.json';
    public const MAX_BYTES=262144;
    public const MAX_AGE=86400;
    public const SCHEMA='bakata-commercial-funnel-v1';
    public const STATES=['shortlisted','eligible','watch','review','excluded','blocked'];
    public const POLICY_STATES=['ranked','uncertain','blocked'];
    public const BANDS=['priority-candidate','validation-candidate','further-research','low-priority','discard'];

    public static function enabled(): bool
    {
        return getenv('BAKATA_COMMERCIAL_FUNNEL_AUTO')==='1';
    }

    public static function read(string $path=self::PATH,?int $now=null): array
    {
        return PrivatePublicationReader::read($path,$now??time(),self::MAX_BYTES,self::MAX_AGE,
            static fn(string $raw,int $at):array=>self::decode($raw,$at),
            static fn(array $data,int $mtime,int $at):string=>
                ($data['as_of']>$at||$at-$data['as_of']>self::MAX_AGE)?'stale':'fresh');
    }

    private static function keys(array $value,array $expected): bool
    {
        $actual=array_keys($value);
        sort($actual);
        sort($expected);
        return $actual===$expected;
    }

    private static function hex(mixed $value): bool
    {
        return is_string($value)&&preg_match('/\A[0-9a-f]{64}\z/D',$value)===1;
    }

    private static function ref(mixed $value): bool
    {
        return is_string($value)&&preg_match('/\A[A-Za-z0-9:._-]{1,128}\z/D',$value)===1;
    }

    private static function count(mixed $value): bool
    {
        return $value===null||(is_int($value)&&$value>=0);
    }

    private static function candidate(array $c): void
    {
        if (!self::keys($c,['product_ref','title','category','stock_reported','base_price_reported',
                'screening_state','screening_reasons','policy_state','policy_band','policy_total',
                'margin_bps','max_cpa_minor','break_even_price_minor','blockers','missing'])
            || !self::ref($c['product_ref'])||!is_string($c['title'])||!is_string($c['category'])
            || !in_array($c['screening_state'],self::STATES,true)
            || !in_array($c['policy_state'],self::POLICY_STATES,true)
            || !($c['policy_band']===null||in_array($c['policy_band'],self::BANDS,true))
            || !self::count($c['stock_reported'])||!self::count($c['policy_total'])
            || !self::count($c['margin_bps'])||!self::count($c['max_cpa_minor'])
            || !self::count($c['break_even_price_minor'])
            || !is_array($c['screening_reasons'])||!array_is_list($c['screening_reasons'])
            || !is_array($c['blockers'])||!array_is_list($c['blockers'])
            || !is_array($c['missing'])||!array_is_list($c['missing'])
            || ($c['policy_state']==='ranked')!==($c['policy_total']!==null)
            || (($c['policy_band']===null)!==($c['policy_total']===null)))
            throw new \InvalidArgumentException('Candidate');
    }

    public static function decode(string $raw,int $now): array
    {
        if ($raw===''||strlen($raw)>self::MAX_BYTES) throw new \InvalidArgumentException('Size');
        $d=json_decode($raw,true,16,JSON_THROW_ON_ERROR);
        if (!is_array($d)
            || !self::keys($d,['schema','as_of','store_id','quality','screening','policy',
                'candidates','selection_ready','coverage_verified','commercial_authorized',
                'provider_queries'])
            || $d['schema']!==self::SCHEMA)
            throw new \InvalidArgumentException('Schema');
        if (!is_int($d['as_of'])||$d['as_of']>$now+300||$d['as_of']<$now-self::MAX_AGE)
            throw new \InvalidArgumentException('Time');
        if (!self::ref($d['store_id'])||$d['coverage_verified']!==false
            || $d['commercial_authorized']!==false||$d['provider_queries']!==0
            || !is_int($d['selection_ready'])||$d['selection_ready']<0
            || !is_array($d['candidates'])||!array_is_list($d['candidates'])
            || count($d['candidates'])>20)
            throw new \InvalidArgumentException('Identity');
        $quality=$d['quality'];
        if (!is_array($quality)
            || !self::keys($quality,['identities','stock','missing','unresolved_type',
                'distinct_categories','stale','future','source_digest'])
            || !is_int($quality['identities'])||$quality['identities']<0
            || !is_array($quality['stock'])
            || !self::keys($quality['stock'],['known','unknown','zero','positive'])
            || !is_array($quality['missing'])
            || !self::keys($quality['missing'],['title','sku','base_price','suggested_price',
                'category','warehouse'])
            || !is_int($quality['unresolved_type'])||!is_int($quality['distinct_categories'])
            || !is_int($quality['stale'])||!is_int($quality['future'])
            || !self::hex($quality['source_digest']))
            throw new \InvalidArgumentException('Quality');
        foreach (array_merge(array_values($quality['stock']),array_values($quality['missing']))
                 as $value)
            if (!is_int($value)||$value<0) throw new \InvalidArgumentException('Quality counts');
        if (!is_array($d['screening'])||!is_array($d['policy']))
            throw new \InvalidArgumentException('Sections');
        $policy=$d['policy'];
        if (!self::keys($policy,['version','sha256','counts'])||!self::ref($policy['version'])
            || !self::hex($policy['sha256'])||!is_array($policy['counts'])
            || !self::keys($policy['counts'],['states','bands'])
            || !is_array($policy['counts']['states'])
            || !self::keys($policy['counts']['states'],self::POLICY_STATES)
            || !is_array($policy['counts']['bands'])
            || !self::keys($policy['counts']['bands'],
                array_merge(self::BANDS,['unclassified'])))
            throw new \InvalidArgumentException('Policy');
        foreach (array_merge(array_values($policy['counts']['states']),
                             array_values($policy['counts']['bands'])) as $value)
            if (!is_int($value)||$value<0) throw new \InvalidArgumentException('Policy counts');
        foreach ($d['candidates'] as $candidate) {
            if (!is_array($candidate)) throw new \InvalidArgumentException('Candidate');
            self::candidate($candidate);
        }
        return $d;
    }
}
