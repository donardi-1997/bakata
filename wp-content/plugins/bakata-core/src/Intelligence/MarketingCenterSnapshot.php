<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class MarketingCenterSnapshot
{
    public const MAX_BYTES=262144;
    public const ACTIONS=['hold-review'=>'Mantener en revisión','optimize-review'=>'Optimizar en revisión',
        'suspend-review'=>'Suspender en revisión','candidate-review'=>'Candidata a revisión'];
    public const OUTCOMES=['placed_orders','retained_orders','failed_delivery_orders','returned_orders',
        'retained_revenue_minor','retained_cost_minor','failed_delivery_loss_minor','return_loss_minor'];
    private const TRAFFIC=['impressions','link_clicks','ad_spend_minor','reported_conversions'];
    private const FLAGS=['source_authenticated','causality_verified','winner_declared','spend_authorized',
        'execution_authorized','woo_mutation','ledger_mutation'];
    private static function ck(bool $ok):void {if(!$ok) throw new \InvalidArgumentException('Invalid marketing snapshot');}
    private static function shape(mixed $v,array $keys):void {
        self::ck(is_array($v)&&count($v)===count($keys)&&array_diff($keys,array_keys($v))===[]);
    }
    private static function match(mixed $v,string $pattern):bool {return is_string($v)&&preg_match($pattern,$v)===1;}
    private static function ref(mixed $v):bool {return self::match($v,'/\A[A-Za-z0-9._-]{1,128}\z/D');}
    private static function amount(mixed $v):bool {return is_int($v)&&$v>=0&&$v<=2000000000000000;}
    private static function date(mixed $v):void {
        self::ck(self::match($v,'/\A20[0-9]{2}-[0-9]{2}-[0-9]{2}\z/D'));
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        self::ck($d!==false&&$d->format('Y-m-d')===$v);
    }
    private static function outcome(array $r):void {
        foreach(self::OUTCOMES as $k) self::ck(self::amount($r[$k]));
        self::ck($r['placed_orders']<=40&&$r['placed_orders']===$r['retained_orders']+$r['returned_orders']+$r['failed_delivery_orders']);
        foreach(['retained_orders'=>['retained_revenue_minor','retained_cost_minor'],
                 'returned_orders'=>['return_loss_minor'],'failed_delivery_orders'=>['failed_delivery_loss_minor']] as $k=>$fields)
            if($r[$k]===0) foreach($fields as $f) self::ck($r[$f]===0);
    }
    private static function review(array $r):void {
        self::ck(is_string($r['recommendation'])&&isset(self::ACTIONS[$r['recommendation']]));
        $v=$r['reasons'];
        self::ck(is_array($v)&&array_is_list($v)&&count($v)<=32);
        foreach($v as $x) self::ck(self::match($x,'/\A[a-z0-9-]{1,128}\z/D'));
        self::ck(count(array_unique($v))===count($v));
    }
    public static function decode(string $raw):array {
        self::ck(strlen($raw)>0&&strlen($raw)<=self::MAX_BYTES);
        $raw=str_ends_with($raw,"\n")?substr($raw,0,-1):$raw;
        $d=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        self::ck(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)===$raw);
        $refs=['archive_ref','product_ref','experiment_ref','policy_ref'];
        $hashes=['ledger_head_sha256','manifest_sha256','metrics_sha256','sales_sha256','attribution_sha256',
            'baseline_sha256','policy_sha256','evaluation_sha256'];
        self::shape($d,array_merge($refs,$hashes,self::FLAGS,['schema','mode','currency','ledger_revision',
            'as_of','platform','start_utc','end_utc','mature_on','recommendation','reasons','variants','nonpaid','totals']));
        self::ck($d['schema']==='bakata-marketing-center-v1'&&$d['mode']==='offline-review'&&$d['currency']==='COP'
            &&in_array($d['platform'],['meta','tiktok','google'],true)&&is_int($d['ledger_revision'])
            &&$d['ledger_revision']>=2&&$d['ledger_revision']<=2000);
        foreach($refs as $k) self::ck(self::ref($d[$k]));
        foreach($hashes as $k) self::ck(self::match($d[$k],'/\A[0-9a-f]{64}\z/D'));
        foreach(self::FLAGS as $k) self::ck($d[$k]===false);
        foreach(['as_of','mature_on'] as $k) self::date($d[$k]);
        foreach(['start_utc','end_utc'] as $k){
            self::ck(self::match($d[$k],'/\A20[0-9]{2}-[0-9]{2}-[0-9]{2}T00:00:00Z\z/D'));
            self::date(substr($d[$k],0,10));
        }
        self::ck($d['start_utc']<$d['end_utc']&&substr($d['end_utc'],0,10)<=$d['mature_on']&&$d['mature_on']<=$d['as_of']);
        self::review($d);
        self::ck($d['recommendation']!=='candidate-review');
        $sums=array_fill_keys(array_merge(self::OUTCOMES,self::TRAFFIC),0);
        $unknown=false;$seen=[];
        self::ck(is_array($d['variants'])&&array_is_list($d['variants'])&&count($d['variants'])>=1&&count($d['variants'])<=200);
        foreach($d['variants'] as $r){
            self::shape($r,array_merge(self::OUTCOMES,self::TRAFFIC,['campaign_ref','variant_ref','recommendation','reasons']));
            self::ck(self::ref($r['campaign_ref'])&&self::ref($r['variant_ref']));
            $id=$r['campaign_ref'].'~'.$r['variant_ref'];self::ck(!isset($seen[$id]));$seen[$id]=true;
            self::outcome($r);self::review($r);
            foreach(self::TRAFFIC as $k){
                if($k==='reported_conversions'&&$r[$k]===null){$unknown=true;continue;}
                self::ck(self::amount($r[$k]));$sums[$k]+=$r[$k];
            }
            foreach(self::OUTCOMES as $k) $sums[$k]+=$r[$k];
        }
        self::ck(is_array($d['nonpaid'])&&array_is_list($d['nonpaid'])&&count($d['nonpaid'])===3);
        $classes=[];
        foreach($d['nonpaid'] as $r){
            self::shape($r,array_merge(self::OUTCOMES,['classification']));
            self::ck(in_array($r['classification'],['ambiguous','organic','unattributed'],true)&&!isset($classes[$r['classification']]));
            $classes[$r['classification']]=true;self::outcome($r);
            foreach(self::OUTCOMES as $k) $sums[$k]+=$r[$k];
        }
        $t=$d['totals'];self::shape($t,array_merge(self::OUTCOMES,self::TRAFFIC,['fixed_test_cost_minor','contribution_minor']));
        self::outcome($t);self::ck(self::amount($t['fixed_test_cost_minor']));
        foreach($sums as $k=>$v){
            if($k==='reported_conversions'&&$unknown){self::ck($t[$k]===null);continue;}
            self::ck(self::amount($t[$k])&&$t[$k]===$v);
        }
        self::ck($t['contribution_minor']===$t['retained_revenue_minor']-$t['retained_cost_minor']
            -$t['failed_delivery_loss_minor']-$t['return_loss_minor']-$t['ad_spend_minor']-$t['fixed_test_cost_minor']);
        return $d;
    }
}
