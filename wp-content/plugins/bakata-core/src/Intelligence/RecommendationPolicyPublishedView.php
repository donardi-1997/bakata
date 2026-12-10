<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

/** Bounded read-only view of versioned commercial-candidate reports. */
final class RecommendationPolicyPublishedView
{
    public const PATH='/run/bakata-recommendation-view/recommendation-report.json';
    public const MAX_BYTES=262144;
    public const MAX_AGE=86400;
    public const SCHEMA='bakata-recommendation-report-v1';
    public const CANDIDATE_SCHEMA='bakata-commercial-candidate-v1';
    public const BANDS=['priority-candidate','validation-candidate','further-research','low-priority','discard'];
    private const DIMENSIONS=['profitability','demand','competition','supplier','logistics','advertising'];
    private const STATES=['ranked','uncertain','blocked'];

    public static function enabled(): bool
    {
        return getenv('BAKATA_RECOMMENDATION_VIEW_AUTO')==='1';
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
        return is_string($value)&&preg_match('/\A[A-Za-z0-9._:-]{1,128}\z/D',$value)===1;
    }

    private static function candidate(array $c,array $report): void
    {
        $fields=['schema','kind','policy_version','policy_sha256','product_ref','observed_at',
            'as_of','state','band','total','dimensions','blockers','missing','economics',
            'sensitivity','authorized_recommendation','approved_for_publication',
            'commercial_authorized','coverage_verified'];
        if (!self::keys($c,$fields)||$c['schema']!==self::CANDIDATE_SCHEMA
            || $c['kind']!=='commercial-candidate'
            || $c['policy_version']!==$report['policy_version']
            || $c['policy_sha256']!==$report['policy_sha256']||$c['as_of']!==$report['as_of']
            || !self::ref($c['product_ref'])||!is_int($c['observed_at'])||$c['observed_at']<1
            || !in_array($c['state'],self::STATES,true)
            || (($c['state']==='ranked')!==($c['total']!==null))
            || ($c['total']!==null&&(!is_int($c['total'])||$c['total']<0||$c['total']>100))
            || ($c['band']!==null&&!in_array($c['band'],self::BANDS,true))
            || (($c['band']===null)!==($c['total']===null))
            || !is_array($c['economics'])||($c['economics']['currency']??null)!=='COP'
            || !is_array($c['blockers'])||!array_is_list($c['blockers'])
            || !is_array($c['missing'])||!array_is_list($c['missing'])
            || !($c['sensitivity']===null||is_array($c['sensitivity']))
            || $c['authorized_recommendation']!==false||$c['approved_for_publication']!==false
            || $c['commercial_authorized']!==false||$c['coverage_verified']!==false)
            throw new \InvalidArgumentException('Candidate');
        if (!is_array($c['dimensions'])||!array_is_list($c['dimensions'])
            || count($c['dimensions'])!==count(self::DIMENSIONS))
            throw new \InvalidArgumentException('Dimensions');
        foreach ($c['dimensions'] as $index=>$dimension) {
            if (!is_array($dimension)
                || !self::keys($dimension,['dimension','score','weight_bps','points_bps','reason'])
                || $dimension['dimension']!==self::DIMENSIONS[$index]
                || !($dimension['score']===null||(is_int($dimension['score'])&&0<=$dimension['score']&&$dimension['score']<=100))
                || !is_int($dimension['weight_bps'])||$dimension['weight_bps']<0||$dimension['weight_bps']>10000
                || (($dimension['points_bps']===null)!==($dimension['score']===null))
                || !($dimension['points_bps']===null||is_int($dimension['points_bps']))
                || !self::ref($dimension['reason']))
                throw new \InvalidArgumentException('Dimension');
        }
    }

    public static function decode(string $raw,int $now): array
    {
        if ($raw===''||strlen($raw)>self::MAX_BYTES) throw new \InvalidArgumentException('Size');
        $d=json_decode($raw,true,16,JSON_THROW_ON_ERROR);
        if (!is_array($d)
            || !self::keys($d,['schema','as_of','policy_version','policy_sha256','candidates',
                'counts','coverage_verified','commercial_authorized'])
            || $d['schema']!==self::SCHEMA)
            throw new \InvalidArgumentException('Schema');
        if (!is_int($d['as_of'])||$d['as_of']>$now+300||$d['as_of']<$now-self::MAX_AGE)
            throw new \InvalidArgumentException('Time');
        if (!self::ref($d['policy_version'])||!self::hex($d['policy_sha256'])
            || !is_array($d['candidates'])||!array_is_list($d['candidates'])
            || count($d['candidates'])<1||count($d['candidates'])>20
            || $d['coverage_verified']!==false||$d['commercial_authorized']!==false)
            throw new \InvalidArgumentException('Identity');
        $counts=$d['counts'];
        if (!is_array($counts)||!self::keys($counts,['states','bands'])
            || !is_array($counts['states'])||!self::keys($counts['states'],self::STATES)
            || !is_array($counts['bands'])||!self::keys($counts['bands'],array_merge(self::BANDS,['unclassified'])))
            throw new \InvalidArgumentException('Counts');
        foreach (array_merge(array_values($counts['states']),array_values($counts['bands'])) as $value)
            if (!is_int($value)||$value<0) throw new \InvalidArgumentException('Counts');
        if (array_sum($counts['states'])!==count($d['candidates'])
            || array_sum($counts['bands'])!==count($d['candidates']))
            throw new \InvalidArgumentException('Counts');
        foreach ($d['candidates'] as $candidate) {
            if (!is_array($candidate)) throw new \InvalidArgumentException('Candidate');
            self::candidate($candidate,$d);
        }
        return $d;
    }
}
