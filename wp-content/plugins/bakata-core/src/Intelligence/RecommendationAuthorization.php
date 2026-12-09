<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Explicit, operator-approved policy for customer-facing recommendations.
 *
 * This is the mechanism, not the criterion: the default policy is
 * unapproved, so nothing is authorized until the owner records an exact
 * policy with its approval reference and validity.
 */
final class RecommendationAuthorization
{
    public const OPTION='bakata_recommendation_policy_v1';
    public const SCHEMA='bakata-recommendation-policy-v1';
    public const MAX_AGE=7*86400;
    private const FIELDS=['schema','approved','approval_ref','valid_until','allowed_actions',
        'min_margin_bps','allowed_risk_flags','max_age_seconds'];
    private const ROW_FIELDS=['product_ref','action','margin_bps','risk_flags','as_of','evidence_refs'];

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
        if (!is_array($data) || count($data)!==count(self::FIELDS) || array_diff(self::FIELDS,array_keys($data))!==[]
            || $data['schema']!==self::SCHEMA || !is_bool($data['approved']))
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

    /** Explainable decision for one recommendation row. */
    public static function evaluate(mixed $recommendation,?array $policy,int $now): array
    {
        if ($now<1 || $now>=4102444800) throw new \InvalidArgumentException('Time');
        $reasons=[];
        if ($policy===null) {
            $reasons[]='policy-missing';
        } else {
            try { $policy=self::valid($policy); } catch (\Throwable) { $reasons[]='policy-invalid'; $policy=null; }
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
            || !self::refs($row['risk_flags'],32) || !is_int($row['as_of']) || $row['as_of']<1
            || !self::refs($row['evidence_refs'],32,false)) {
            $reasons[]='recommendation-invalid';
        } elseif ($policy!==null && $policy['approved']===true && $now<$policy['valid_until']) {
            if (!in_array($row['action'],$policy['allowed_actions'],true)) $reasons[]='action-not-allowed';
            if ($row['margin_bps']<$policy['min_margin_bps']) $reasons[]='margin-below-policy';
            if (array_diff($row['risk_flags'],$policy['allowed_risk_flags'])!==[]) $reasons[]='risk-flag-not-allowed';
            if ($now-$row['as_of']>$policy['max_age_seconds']) $reasons[]='recommendation-stale';
            if ($row['as_of']>$now) $reasons[]='recommendation-future';
        }
        return ['authorized'=>$reasons===[],'reasons'=>$reasons];
    }
}
