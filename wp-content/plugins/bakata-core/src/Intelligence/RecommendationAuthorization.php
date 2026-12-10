<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Explicit, operator-approved policy for customer-facing recommendations.
 *
 * The criterion is versioned: only published, commercially authorized products
 * with verified price, stock and availability, plus current profitability and
 * logistics evidence, can be recommended. Insufficient data means abstention.
 * The default policy is unapproved.
 */
final class RecommendationAuthorization
{
    public const OPTION='bakata_recommendation_policy_v1';
    public const SCHEMA='bakata-recommendation-policy-v2';
    public const CRITERION_VERSION='customer-recommendation-criterion-v1';
    public const MAX_AGE=7*86400;
    public const ROW_FIELDS=['product_ref','action','margin_bps','risk_flags','as_of',
        'evidence_as_of','published','commercially_authorized','price_verified',
        'stock_verified','availability_verified','profitability_evidence_ref',
        'logistics_evidence_ref','evidence_refs'];
    private const FIELDS=['schema','criterion_version','approved','approval_ref','valid_until',
        'allowed_actions','min_margin_bps','allowed_risk_flags','max_age_seconds'];

    private static function ref(mixed $value): bool
    {
        return is_string($value) && preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D',$value)===1;
    }

    private static function refs(mixed $value,int $max,bool $allowEmpty=true): bool
    {
        if (!is_array($value) || !array_is_list($value) || count($value)>$max
            || (!$allowEmpty && $value===[]) || count(array_unique($value,SORT_STRING))!==count($value))
            return false;
        foreach ($value as $item) if (!self::ref($item)) return false;
        return true;
    }

    /** Strict policy shape; returns the decoded array or throws. */
    public static function valid(mixed $data): array
    {
        if (!is_array($data) || count($data)!==count(self::FIELDS)
            || array_diff(self::FIELDS,array_keys($data))!==[]
            || $data['schema']!==self::SCHEMA
            || $data['criterion_version']!==self::CRITERION_VERSION
            || !is_bool($data['approved']))
            throw new \InvalidArgumentException('Policy');
        if ($data['approved']===false) {
            if ($data['approval_ref']!==null || $data['valid_until']!==null || $data['allowed_actions']!==[]
                || $data['min_margin_bps']!==null || $data['allowed_risk_flags']!==[]
                || $data['max_age_seconds']!==null)
                throw new \InvalidArgumentException('Unapproved policy cannot carry limits');
            return $data;
        }
        $actions=array_keys(CommercialCenterSnapshot::ACTIONS);
        if (!self::ref($data['approval_ref'])
            || !is_int($data['valid_until']) || $data['valid_until']<1
            || !self::refs($data['allowed_actions'],count($actions),false)
            || array_diff($data['allowed_actions'],$actions)!==[]
            || !is_int($data['min_margin_bps'])
            || !(0<=$data['min_margin_bps'] && $data['min_margin_bps']<=10000)
            || !self::refs($data['allowed_risk_flags'],32)
            || !is_int($data['max_age_seconds'])
            || !(1<=$data['max_age_seconds'] && $data['max_age_seconds']<=self::MAX_AGE))
            throw new \InvalidArgumentException('Approved policy');
        return $data;
    }

    /** Read the stored policy; absent or invalid is unknown, never permissive. */
    public static function policy(?string $raw=null): ?array
    {
        if ($raw===null) {
            if (!function_exists('get_option')) return null;
            $stored=get_option(self::OPTION,false);
            if (!is_string($stored) || $stored==='') return null;
            $raw=$stored;
        }
        try {
            return self::valid(json_decode($raw,true,8,JSON_THROW_ON_ERROR));
        } catch (\Throwable) {
            return null;
        }
    }

    /** Explainable decision for one customer-facing recommendation. */
    public static function evaluate(mixed $recommendation,?array $policy,int $now): array
    {
        if ($now<1 || $now>=4102444800) throw new \InvalidArgumentException('Time');
        $reasons=[];
        if ($policy===null) {
            $reasons[]='policy-missing';
        } else {
            try { $policy=self::valid($policy); }
            catch (\Throwable) { $reasons[]='policy-invalid'; $policy=null; }
            if ($policy!==null) {
                if ($policy['approved']!==true) $reasons[]='policy-unapproved';
                elseif ($now>=$policy['valid_until']) $reasons[]='policy-expired';
            }
        }
        $row=$recommendation;
        if (!is_array($row) || count($row)!==count(self::ROW_FIELDS)
            || array_diff(self::ROW_FIELDS,array_keys($row))!==[]
            || !self::ref($row['product_ref']) || !is_string($row['action'])
            || !isset(CommercialCenterSnapshot::ACTIONS[$row['action']])
            || !is_int($row['margin_bps']) || $row['margin_bps']<0 || $row['margin_bps']>10000
            || !self::refs($row['risk_flags'],32)
            || !is_int($row['as_of']) || $row['as_of']<1
            || !is_int($row['evidence_as_of']) || $row['evidence_as_of']<1
            || !self::ref($row['profitability_evidence_ref'])
            || !self::ref($row['logistics_evidence_ref'])
            || !self::refs($row['evidence_refs'],32,false)
            || !is_bool($row['published']) || !is_bool($row['commercially_authorized'])
            || !is_bool($row['price_verified']) || !is_bool($row['stock_verified'])
            || !is_bool($row['availability_verified'])) {
            $reasons[]='recommendation-invalid';
        } else {
            foreach (['published'=>'not-published',
                      'commercially_authorized'=>'not-commercially-authorized',
                      'price_verified'=>'price-unverified',
                      'stock_verified'=>'stock-unverified',
                      'availability_verified'=>'availability-unverified'] as $field=>$reason)
                if ($row[$field]!==true) $reasons[]=$reason;
            if ($row['evidence_as_of']>$now) $reasons[]='evidence-future';
            if ($policy!==null && $policy['approved']===true && $now<$policy['valid_until']) {
                if ($now-$row['evidence_as_of']>$policy['max_age_seconds'])
                    $reasons[]='evidence-stale';
                if (!in_array($row['action'],$policy['allowed_actions'],true))
                    $reasons[]='action-not-allowed';
                if ($row['margin_bps']<$policy['min_margin_bps'])
                    $reasons[]='margin-below-policy';
                if (array_diff($row['risk_flags'],$policy['allowed_risk_flags'])!==[])
                    $reasons[]='risk-flag-not-allowed';
                if ($now-$row['as_of']>$policy['max_age_seconds'])
                    $reasons[]='recommendation-stale';
                if ($row['as_of']>$now) $reasons[]='recommendation-future';
            }
        }
        return ['authorized'=>$reasons===[],'reasons'=>$reasons];
    }
}
