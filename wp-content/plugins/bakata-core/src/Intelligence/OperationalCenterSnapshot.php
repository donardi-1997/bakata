<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class OperationalCenterSnapshot
{
    public const MAX_BYTES=262144;
    public const STATES=['not-enrolled'=>'Sin incorporar','discovered'=>'Descubierto','test-review-ready'=>'Prueba revisada','testing'=>'Experimentación registrada','review-pending'=>'Pendiente de revisión','optimizing'=>'Optimización','scale-review-ready'=>'Escalamiento en revisión','suspended'=>'Suspendido','discarded'=>'Descartado'];
    private const MONEY=['reserved_spend_minor','reserved_loss_minor','consumed_spend_minor','consumed_loss_minor','available_spend_minor','available_loss_minor','spend_deficit_minor','loss_deficit_minor'];
    private static function ck(bool $v): void { if (!$v) throw new \InvalidArgumentException('Invalid operational export.'); }
    private static function shape(mixed $v,array $keys): void { self::ck(is_array($v)&&count($v)===count($keys)&&array_diff($keys,array_keys($v))===[]); }
    private static function match(mixed $v,string $pattern): bool { return is_string($v)&&preg_match($pattern,$v)===1; }
    private static function ref(mixed $v): bool { return self::match($v,'/\A[A-Za-z0-9._-]{1,128}\z/D'); }
    private static function sha(mixed $v): bool { return self::match($v,'/\A[a-f0-9]{64}\z/D'); }
    private static function n(mixed $v,int $max): bool { return is_int($v)&&$v>=0&&$v<=$max; }
    private static function money(mixed $v,bool $signed=false): bool { return self::match($v,$signed?'/\A(?:0|-?[1-9][0-9]{0,16})\z/D':'/\A(?:0|[1-9][0-9]{0,16})\z/D'); }
    private static function date(mixed $v): bool {
        if (!self::match($v,'/\A20[0-9]{2}-[0-9]{2}-[0-9]{2}\z/D')) return false;
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        return $d!==false&&$d->format('Y-m-d')===$v;
    }
    public static function decode(string $raw): array {
        self::ck(strlen($raw)>0&&strlen($raw)<=self::MAX_BYTES&&PHP_INT_SIZE===8);
        $json=str_ends_with($raw,"\n")?substr($raw,0,-1):$raw;
        $d=json_decode($json,true,16,JSON_THROW_ON_ERROR);
        self::ck(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)===$json);
        self::shape($d,['schema','mode','currency','archive_ref','as_of','revision','head_sha256','config_sha256','evaluation_sha256','policy_ref','budget','rows','evidence_authenticated','spend_authorized','execution_authorized','woo_mutation']);
        self::ck($d['schema']==='bakata-operational-center-v1'&&$d['mode']==='offline-review'&&$d['currency']==='COP'&&self::ref($d['archive_ref'])&&self::ref($d['policy_ref'])&&self::date($d['as_of'])&&self::n($d['revision'],2000));
        foreach (['head_sha256','config_sha256','evaluation_sha256'] as $k) self::ck(self::sha($d[$k]));
        foreach (['evidence_authenticated','spend_authorized','execution_authorized','woo_mutation'] as $k) self::ck($d[$k]===false);
        $b=$d['budget'];
        self::shape($b,array_merge(['status','policy_ref','direct_cap_minor','loss_cap_minor','breach_count'],self::MONEY));
        self::ck(in_array($b['status'],['review-only-unbudgeted','budget-review-ready','frozen-for-review'],true)&&self::n($b['breach_count'],8000));
        $budgeted=$b['status']!=='review-only-unbudgeted';
        foreach (array_merge(['direct_cap_minor','loss_cap_minor'],self::MONEY) as $k) self::ck($budgeted?self::money($b[$k]):$b[$k]===null);
        self::ck($budgeted?self::ref($b['policy_ref']):$b['policy_ref']===null);
        self::ck(($b['status']==='frozen-for-review')===($b['breach_count']>0));
        if ($budgeted) {
            foreach (['spend'=>'direct','loss'=>'loss'] as $k=>$cap) {
                $balance=(int)$b[$cap.'_cap_minor']-(int)$b['reserved_'.$k.'_minor']-(int)$b['consumed_'.$k.'_minor'];
                self::ck((int)$b['available_'.$k.'_minor']===max(0,$balance)&&(int)$b[$k.'_deficit_minor']===max(0,-$balance));
                if ($b['status']==='budget-review-ready') self::ck($balance>=0);
            }
        }
        self::ck(is_array($d['rows'])&&array_is_list($d['rows'])&&count($d['rows'])>=1&&count($d['rows'])<=20);
        $products=[]; $experiments=[]; $sums=array_fill_keys(array_slice(self::MONEY,0,4),0);
        foreach ($d['rows'] as $r) {
            self::shape($r,['product_ref','state','decision_ref','state_on','state_revision','approval_current','recommendation','flags','demand','submitted','completed','orders','retained','net_minor','gross_loss_minor','plan_orders','plan_spend_minor','plan_loss_minor','experiments']);
            self::ck(self::ref($r['product_ref'])&&!isset($products[$r['product_ref']])&&is_string($r['state'])&&isset(self::STATES[$r['state']])&&is_string($r['recommendation'])&&isset(CommercialCenterSnapshot::ACTIONS[$r['recommendation']])&&is_bool($r['approval_current']));
            $products[$r['product_ref']]=true;
            $enrolled=$r['state']!=='not-enrolled';
            self::ck($enrolled?(self::ref($r['decision_ref'])&&self::date($r['state_on'])&&$r['state_on']<=$d['as_of']&&self::n($r['state_revision'],$d['revision'])&&$r['state_revision']>0):($r['decision_ref']===null&&$r['state_on']===null&&$r['state_revision']===null));
            if ($r['approval_current']) self::ck(in_array($r['state'],['test-review-ready','scale-review-ready'],true)&&$r['state_on']===$d['as_of']&&$r['state_revision']===$d['revision']&&$budgeted&&$b['status']==='budget-review-ready');
            self::ck($r['demand']===null||(is_string($r['demand'])&&isset(CommercialCenterSnapshot::DEMAND[$r['demand']])));
            self::ck(is_array($r['flags'])&&array_is_list($r['flags'])&&count($r['flags'])<=64);
            foreach ($r['flags'] as $flag) self::ck(self::match($flag,'/\A[a-z0-9:-]{1,128}\z/D'));
            self::ck(count(array_unique($r['flags']))===count($r['flags']));
            self::ck(self::n($r['submitted'],100)&&self::n($r['completed'],$r['submitted'])&&self::n($r['orders'],10000000)&&self::n($r['retained'],$r['orders']));
            self::ck($r['completed']===0?($r['orders']===0&&$r['net_minor']===null&&$r['gross_loss_minor']===null):(self::money($r['net_minor'],true)&&self::money($r['gross_loss_minor'])));
            self::ck($r['plan_orders']===null?($r['plan_spend_minor']===null&&$r['plan_loss_minor']===null):(self::n($r['plan_orders'],100000)&&$r['plan_orders']>0&&self::money($r['plan_spend_minor'])&&self::money($r['plan_loss_minor'])));
            self::ck(is_array($r['experiments'])&&array_is_list($r['experiments'])&&count($r['experiments'])===$r['submitted']);
            $complete=0; $net=0; $loss=0;
            foreach ($r['experiments'] as $x) {
                self::shape($x,['experiment_ref','product_ref','starts_on','ends_on','mature_on','linked','outcome','net_minor','baseline_sha256','reservation']);
                self::ck(self::ref($x['experiment_ref'])&&!isset($experiments[$x['experiment_ref']])&&$x['product_ref']===$r['product_ref']&&self::sha($x['baseline_sha256'])&&is_bool($x['linked'])&&in_array($x['outcome'],['pending','reviewed-sales','manual'],true));
                $experiments[$x['experiment_ref']]=true;
                self::ck(self::date($x['starts_on'])&&self::date($x['ends_on'])&&self::date($x['mature_on'])&&$x['starts_on']<$x['ends_on']&&$x['ends_on']<$x['mature_on']);
                $settled=$x['outcome']!=='pending';
                self::ck($settled?(self::money($x['net_minor'],true)&&$x['mature_on']<=$d['as_of']):$x['net_minor']===null);
                if ($settled) { ++$complete; $net+=(int)$x['net_minor']; $loss+=max(0,-(int)$x['net_minor']); }
                if ($budgeted) {
                    $q=$x['reservation']; self::shape($q,array_slice(self::MONEY,0,4));
                    foreach (array_slice(self::MONEY,0,4) as $k) {
                        $consumed=str_starts_with($k,'consumed_');
                        self::ck($consumed&&!$settled?$q[$k]===null:self::money($q[$k]));
                        if (($consumed&&$settled)||(!$consumed&&!$settled)) $sums[$k]+=(int)$q[$k];
                    }
                    if ($settled) self::ck((int)$q['consumed_loss_minor']===max(0,-(int)$x['net_minor']));
                } else self::ck($x['reservation']===null);
            }
            self::ck($complete===$r['completed']&&($complete===0||((string)$net===$r['net_minor']&&(string)$loss===$r['gross_loss_minor'])));
            if ($r['state']==='testing') self::ck($complete<$r['submitted']);
            if (in_array($r['state'],['discovered','review-pending','optimizing','test-review-ready','scale-review-ready','discarded'],true)) self::ck($complete===$r['submitted']);
        }
        if ($budgeted) foreach ($sums as $k=>$v) self::ck((string)$v===$b[$k]);
        return $d;
    }
    public static function filter(array $rows,string $state,string $query): array {
        return array_values(array_filter($rows,static fn(array $r):bool=>($state===''||$state===$r['state'])&&($query===''||stripos($r['product_ref'],$query)!==false)));
    }
}
