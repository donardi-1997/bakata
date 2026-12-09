<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

/** Bounded read-only reader for the observed bridge funnel publication. */
final class ObservedFunnelPublishedView
{
    public const PATH='/run/bakata-observed-funnel-view/observed-funnel.json';
    public const MAX_BYTES=262144;
    public const MAX_AGE=86400;
    public const SCHEMA='bakata-bif-observed-view-v1';
    private const STATES=['shortlisted','eligible','watch','review','excluded','blocked'];
    private const COUNTS=['blocked','review','excluded','watch','shortlisted'];

    public static function enabled(): bool
    {
        return getenv('BAKATA_OBSERVED_FUNNEL_AUTO')==='1';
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

    public static function decode(string $raw,int $now): array
    {
        if ($raw===''||strlen($raw)>self::MAX_BYTES) throw new \InvalidArgumentException('Size');
        $d=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        $fields=['schema','mode','as_of','store_id','policy_digest','input_digest','evaluated',
            'counts','shortlist','ranking','ranking_truncated','coverage_verified',
            'commercial_authorized','provider_queries'];
        if (!is_array($d)||!self::keys($d,$fields)||$d['schema']!==self::SCHEMA
            || $d['mode']!=='observed-bridge')
            throw new \InvalidArgumentException('Schema');
        if (!is_int($d['as_of'])||$d['as_of']>$now+300||$d['as_of']<$now-self::MAX_AGE)
            throw new \InvalidArgumentException('Time');
        if (!is_string($d['store_id'])||preg_match('/\A[1-9][0-9]{0,9}\z/D',$d['store_id'])!==1
            || !self::hex($d['policy_digest'])||!self::hex($d['input_digest'])
            || !is_int($d['evaluated'])||$d['evaluated']<0||$d['evaluated']>60
            || !is_array($d['counts'])||!self::keys($d['counts'],self::COUNTS))
            throw new \InvalidArgumentException('Identity');
        foreach ($d['counts'] as $count)
            if (!is_int($count)||$count<0) throw new \InvalidArgumentException('Counts');
        if (array_sum($d['counts'])!==$d['evaluated']) throw new \InvalidArgumentException('Counts');
        if (!is_array($d['shortlist'])||!array_is_list($d['shortlist'])
            || count($d['shortlist'])>20
            || array_filter($d['shortlist'],static fn($item):bool=>!self::ref($item)))
            throw new \InvalidArgumentException('Shortlist');
        if (!is_array($d['ranking'])||!array_is_list($d['ranking'])
            || count($d['ranking'])>10||!is_bool($d['ranking_truncated'])
            || $d['coverage_verified']!==false||$d['commercial_authorized']!==false
            || $d['provider_queries']!==0)
            throw new \InvalidArgumentException('Ranking');
        $position=0;
        foreach ($d['ranking'] as $entry) {
            if (!is_array($entry)
                || !self::keys($entry,['position','candidate_id','state','reasons','stock_reported'])
                || !is_int($entry['position'])||$entry['position']!==$position+1
                || !in_array($entry['state'],self::STATES,true)
                || !self::ref($entry['candidate_id'])
                || !is_array($entry['reasons'])||!array_is_list($entry['reasons'])
                || count($entry['reasons'])>10
                || array_filter($entry['reasons'],static fn($item):bool=>!self::ref($item))
                || !($entry['stock_reported']===null
                    || (is_int($entry['stock_reported'])
                        && 0<=$entry['stock_reported']&&$entry['stock_reported']<=1000000)))
                throw new \InvalidArgumentException('Ranking entry');
            $position=$entry['position'];
        }
        return $d;
    }
}
