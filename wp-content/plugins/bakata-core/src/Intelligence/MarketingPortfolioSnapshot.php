<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class MarketingPortfolioSnapshot
{
    public const MAX_BYTES=262144;
    private const FLAGS=['source_authenticated','causality_verified','winner_declared','spend_authorized',
        'execution_authorized','woo_mutation','ledger_mutation','comparative_winner_declared'];
    private const HASHES=['manifest_sha256','metrics_sha256','sales_sha256','attribution_sha256',
        'baseline_sha256','policy_sha256','evaluation_sha256','review_head_sha256','config_sha256'];
    private static function ck(bool $ok):void {if(!$ok)throw new \InvalidArgumentException('Invalid marketing portfolio');}
    private static function shape(mixed $v,array $keys):void {
        self::ck(is_array($v)&&count($v)===count($keys)&&array_diff($keys,array_keys($v))===[]);
    }
    private static function match(mixed $v,string $p):bool {return is_string($v)&&preg_match($p,$v)===1;}
    private static function ref(mixed $v):bool {return self::match($v,'/\A[A-Za-z0-9._-]{1,128}\z/D');}
    private static function hash(mixed $v):bool {return self::match($v,'/\A[0-9a-f]{64}\z/D');}
    private static function number(mixed $v,int $min=0,int $max=2000000000000000):bool {
        return is_int($v)&&$v>=$min&&$v<=$max;
    }
    private static function date(mixed $v):void {
        self::ck(self::match($v,'/\A20[0-9]{2}-[0-9]{2}-[0-9]{2}\z/D'));
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        self::ck($d!==false&&$d->format('Y-m-d')===$v);
    }
    private static function ratio(mixed $v,int $n,int $d):void {
        if($d===0){self::ck($v===null);return;}
        self::shape($v,['numerator','denominator']);
        $a=$n;$b=$d;
        while($b!==0){$r=$a%$b;$a=$b;$b=$r;}
        self::ck($v['numerator']===intdiv($n,$a)&&$v['denominator']===intdiv($d,$a));
    }
    public static function decode(string $raw):array {
        self::ck(strlen($raw)>0&&strlen($raw)<=self::MAX_BYTES);
        $raw=str_ends_with($raw,"\n")?substr($raw,0,-1):$raw;
        $d=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        self::ck(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)===$raw);
        self::shape($d,array_merge(self::FLAGS,['schema','mode','currency','archive_ref','ledger_revision',
            'ledger_head_sha256','as_of','coverage','experiment_count','ledger_experiment_count','experiments',
            'portfolio_totals','aggregation_blocked_reason','portfolio_sha256']));
        self::ck($d['schema']==='bakata-marketing-portfolio-v1'&&$d['mode']==='offline-review'
            &&$d['currency']==='COP'&&$d['coverage']==='selected-reviewed-experiments-only'
            &&$d['portfolio_totals']===null&&$d['aggregation_blocked_reason']==='cross-experiment-cost-coverage-unverified'
            &&self::ref($d['archive_ref'])&&self::hash($d['ledger_head_sha256'])
            &&self::number($d['ledger_revision'],2,2000)&&self::hash($d['portfolio_sha256']));
        foreach(self::FLAGS as $k)self::ck($d[$k]===false);
        $body=$d;unset($body['portfolio_sha256']);
        self::ck(hash_equals($d['portfolio_sha256'],hash('sha256',json_encode($body,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES))));
        self::date($d['as_of']);
        self::ck(self::number($d['experiment_count'],1,10)&&self::number($d['ledger_experiment_count'],$d['experiment_count'],2000)
            &&is_array($d['experiments'])&&array_is_list($d['experiments'])&&count($d['experiments'])===$d['experiment_count']);
        $previous=null;
        foreach($d['experiments'] as $r){
            self::shape($r,array_merge(self::HASHES,['experiment_ref','product_ref','platform','start_utc','end_utc',
                'mature_on','recommendation','reasons','review_revision','campaign_count','variant_count','totals','paid_attributed']));
            self::ck(self::ref($r['experiment_ref'])&&self::ref($r['product_ref'])
                &&($previous===null||strcmp($previous,$r['experiment_ref'])<0)
                &&in_array($r['platform'],['meta','google','tiktok'],true)
                &&self::number($r['review_revision'],1,32)&&self::number($r['campaign_count'],1,200)
                &&self::number($r['variant_count'],$r['campaign_count'],200));
            $previous=$r['experiment_ref'];
            foreach(self::HASHES as $k)self::ck(self::hash($r[$k]));
            self::date($r['mature_on']);
            foreach(['start_utc','end_utc'] as $k){
                self::ck(self::match($r[$k],'/\A20[0-9]{2}-[0-9]{2}-[0-9]{2}T00:00:00Z\z/D'));
                self::date(substr($r[$k],0,10));
            }
            self::ck($r['start_utc']<$r['end_utc']&&substr($r['end_utc'],0,10)<=$r['mature_on']&&$r['mature_on']<=$d['as_of']);
            self::ck(is_string($r['recommendation'])&&isset(MarketingCenterSnapshot::ACTIONS[$r['recommendation']])
                &&$r['recommendation']!=='candidate-review'&&is_array($r['reasons'])&&array_is_list($r['reasons'])
                &&count($r['reasons'])<=32);
            foreach($r['reasons'] as $reason)self::ck(self::match($reason,'/\A[a-z0-9-]{1,128}\z/D'));
            self::ck(count(array_unique($r['reasons']))===count($r['reasons']));
            $t=$r['totals'];
            $nonnegative=array_merge(MarketingCenterSnapshot::OUTCOMES,['ad_spend_minor','fixed_test_cost_minor','impressions','link_clicks']);
            self::shape($t,array_merge($nonnegative,['contribution_minor','reported_conversions']));
            foreach($nonnegative as $k)self::ck(self::number($t[$k]));
            self::ck($t['reported_conversions']===null||self::number($t['reported_conversions']));
            self::ck($t['placed_orders']<=40&&$t['placed_orders']===$t['retained_orders']+$t['failed_delivery_orders']+$t['returned_orders']);
            self::ck($t['contribution_minor']===$t['retained_revenue_minor']-$t['retained_cost_minor']
                -$t['failed_delivery_loss_minor']-$t['return_loss_minor']-$t['ad_spend_minor']-$t['fixed_test_cost_minor']);
            $p=$r['paid_attributed'];
            self::shape($p,['placed_orders','retained_orders','retained_revenue_minor','cpa_placed_minor','cpa_retained_minor','roas_retained']);
            foreach(['placed_orders','retained_orders','retained_revenue_minor'] as $k)self::ck(self::number($p[$k],0,$t[$k]));
            self::ck($p['retained_orders']<=$p['placed_orders']&&($p['retained_orders']!==0||$p['retained_revenue_minor']===0));
            self::ratio($p['cpa_placed_minor'],$t['ad_spend_minor'],$p['placed_orders']);
            self::ratio($p['cpa_retained_minor'],$t['ad_spend_minor'],$p['retained_orders']);
            self::ratio($p['roas_retained'],$p['retained_revenue_minor'],$t['ad_spend_minor']);
        }
        return $d;
    }
}
