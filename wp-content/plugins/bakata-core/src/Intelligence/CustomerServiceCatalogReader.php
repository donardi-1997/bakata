<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Factual, read-only catalog contract for Customer Service.
 *
 * Returns observed supplier facts only: no profitability claim, no commercial
 * authorization, no customer data and no write path. Recommendations remain
 * empty until an authorization criterion is approved by the operator.
 */
final class CustomerServiceCatalogReader
{
    public const MAX_RESULTS=20;
    public const MAX_QUERY=120;
    public const FACT_SCHEMA='bakata-customer-catalog-fact-v1';
    public const LOOKUP_SCHEMA='bakata-customer-catalog-lookup-v1';
    public const RECOMMENDATION_SCHEMA='bakata-customer-recommendation-v1';

    private static function time(int $now): void
    {
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Time');
    }

    /** Pure projection of one stored observation; never authorizes a sale. */
    public static function project(array $row,int $now): array
    {
        self::time($now);
        $candidate=FunnelPanel::observedCandidate($row,$now);
        return [
            'schema'=>self::FACT_SCHEMA,
            'identity'=>$candidate['identity'],
            'external_id'=>$candidate['external_id'],
            'sku'=>$candidate['sku'],
            'title'=>$candidate['title'],
            'category'=>$candidate['category'],
            'warehouse'=>$candidate['warehouse'],
            'display_price_minor'=>$candidate['display_price'],
            'suggested_price_minor'=>$candidate['suggested_price'],
            'stock_reported'=>$candidate['stock'],
            'observed_at'=>$candidate['observed_at'],
            'status'=>$candidate['status'],
            'flags'=>$candidate['flags'],
            'currency'=>null,
            'acquisition_cost_minor'=>null,
            'commercial_authorized'=>false,
        ];
    }

    /** Bounded factual lookup over the observed catalog. */
    public static function lookup(string $query,int $now,int $limit=10): array
    {
        self::time($now);
        if ($limit<1||$limit>self::MAX_RESULTS) throw new \InvalidArgumentException('Limit');
        if (strlen($query)>self::MAX_QUERY || preg_match('/[\x00-\x1f\x7f]/',$query)===1)
            throw new \InvalidArgumentException('Query');
        $page=VisibleCatalogPanel::observedSearch(['bk_q'=>$query,'bk_sort'=>'recent'],1,$now);
        return ['schema'=>self::LOOKUP_SCHEMA,'as_of'=>$now,
            'query_sha256'=>hash('sha256',$query),'total'=>$page['total'],
            'rows'=>array_map(static fn(array $row):array=>self::project($row,$now),
                array_slice($page['rows'],0,$limit)),
            'coverage_verified'=>false,'commercial_authorized'=>false];
    }

    public static function byIdentity(string $identity,int $now): ?array
    {
        self::time($now);
        $row=VisibleCatalogPanel::observedLatest($identity);
        return $row===null?null:self::project($row,$now);
    }

    /**
     * Customer-facing recommendations are deliberately unavailable.
     * A published snapshot is not consent; an authorization criterion and
     * its evidence contract must be approved first.
     */
    public static function recommendations(int $now,array $recommendations=[],?array $policy=null): array
    {
        self::time($now);
        if (count($recommendations)>100) throw new \InvalidArgumentException('Recommendations');
        $policy=$policy ?? RecommendationAuthorization::policy();
        $approved=$policy!==null && ($policy['approved']??null)===true
            && $now<($policy['valid_until']??0);
        $rows=[];
        $rejected=0;
        foreach ($recommendations as $row) {
            if (RecommendationAuthorization::evaluate($row,$policy,$now)['authorized'])
                $rows[]=$row;
            else
                $rejected++;
        }
        $rows=array_slice($rows,0,self::MAX_RESULTS);
        return ['schema'=>self::RECOMMENDATION_SCHEMA,'as_of'=>$now,
            'state'=>!$approved?'awaiting-authorization-criterion'
                :($rows?'authorized-for-read':'no-authorized-recommendations'),
            'policy_ref'=>$approved?$policy['approval_ref']:null,
            'rows'=>$rows,'rejected'=>$rejected,
            'reason'=>$approved?null:'No existe todavía un criterio aprobado que haga autorizada una recomendación para el cliente.',
            'commercial_authorized'=>$rows!==[],'published'=>$rows!==[]];
    }
}
