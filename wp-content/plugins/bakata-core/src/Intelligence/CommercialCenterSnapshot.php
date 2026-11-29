<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class CommercialCenterSnapshot
{
    public const MAX_BYTES=262144;
    public const ACTIONS=['suspend'=>'Suspender','discard'=>'Descartar','optimize'=>'Optimizar','hold'=>'Mantener','scale'=>'Escalar'];
    public const PORTFOLIO=['not-reviewed'=>'Sin evaluar','selected-for-review'=>'Seleccionado para revisión','not-selected-by-policy'=>'No seleccionado','blocked-by-inputs'=>'Bloqueado'];
    public const DEMAND=['corroborated-rising'=>'Creciente','corroborated-stable'=>'Estable','corroborated-falling'=>'Decreciente','mixed'=>'Mixta','insufficient-evidence'=>'Insuficiente'];
    public const PRICE=['market-overlap-for-review'=>'Rango compatible','no-feasible-price'=>'Sin precio viable','no-sampled-range-overlap'=>'Fuera del rango observado'];
    private static function ck(bool $ok): void { if (!$ok) { throw new \InvalidArgumentException('Invalid commercial center export.'); } }
    private static function shape(mixed $v,array $keys): void { self::ck(is_array($v) && count($v)===count($keys) && array_diff($keys,array_keys($v))===[]); }
    private static function match(mixed $v,string $pattern): bool { return is_string($v) && preg_match($pattern,$v)===1; }
    private static function ref(mixed $v): bool { return self::match($v,'/\A[A-Za-z0-9._-]{1,128}\z/D'); }
    private static function countIn(mixed $v,int $min,int $max): bool { return is_int($v) && $v>=$min && $v<=$max; }
    private static function amount(mixed $v,bool $signed=false): bool {
        return self::match($v,$signed?'/\A(?:0|-?[1-9][0-9]{0,20})\z/D':'/\A(?:0|[1-9][0-9]{0,20})\z/D');
    }
    private static function codes(mixed $v): void {
        self::ck(is_array($v) && array_is_list($v) && count($v)<=64);
        foreach ($v as $code) { self::ck(self::match($code,'/\A[a-z0-9:-]{1,128}\z/D')); }
        self::ck(count(array_unique($v))===count($v));
    }
    private static function has(array $map,mixed $v): bool { return is_string($v) && isset($map[$v]); }
    private static function date(mixed $v): void {
        self::ck(self::match($v,'/\A20[0-9]{2}-[0-9]{2}-[0-9]{2}\z/D'));
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        self::ck($d!==false && $d->format('Y-m-d')===$v);
    }
    public static function decode(string $raw): array
    {
        self::ck(strlen($raw)>0 && strlen($raw)<=self::MAX_BYTES);
        $json=str_ends_with($raw,"\n")?substr($raw,0,-1):$raw;
        $d=json_decode($json,true,12,JSON_THROW_ON_ERROR);
        self::ck(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)===$json);
        self::shape($d,['schema','mode','currency','as_of','review_ref','rows','counts','portfolio','evidence_authenticated','spend_authorized','execution_authorized','woo_mutation']);
        self::ck($d['schema']==='bakata-commercial-center-v1' && $d['mode']==='offline-review' && $d['currency']==='COP' && self::ref($d['review_ref']));
        foreach (['evidence_authenticated','spend_authorized','execution_authorized','woo_mutation'] as $key) { self::ck($d[$key]===false); }
        self::date($d['as_of']);
        self::ck(is_array($d['rows']) && array_is_list($d['rows']) && count($d['rows'])>=1 && count($d['rows'])<=20);
        self::shape($d['counts'],array_keys(self::ACTIONS));
        $counts=array_fill_keys(array_keys(self::ACTIONS),0); $seen=[]; $selected=0; $spend=0; $loss=0;
        foreach ($d['rows'] as $r) {
            self::shape($r,['product_ref','action','policy_ref','flags','demand','completed','submitted','orders','retained','actual_net_minor','gross_loss_minor','plan_orders','plan_spend_minor','plan_loss_minor','plan_price_minor','base_net_floor_minor','stress_net_floor_minor','pricing','portfolio_status','portfolio_reasons','selection_conflict']);
            self::ck(self::ref($r['product_ref']) && !isset($seen[$r['product_ref']]) && self::ref($r['policy_ref']) && self::has(self::ACTIONS,$r['action']) && self::has(self::PORTFOLIO,$r['portfolio_status']));
            $seen[$r['product_ref']]=true; ++$counts[$r['action']];
            self::codes($r['flags']); self::codes($r['portfolio_reasons']);
            self::ck($r['demand']===null || self::has(self::DEMAND,$r['demand']));
            self::ck(self::countIn($r['submitted'],0,100) && self::countIn($r['completed'],0,$r['submitted'])
                && self::countIn($r['orders'],0,10000000) && self::countIn($r['retained'],0,$r['orders']));
            self::ck($r['completed']===0?($r['actual_net_minor']===null && $r['gross_loss_minor']===null && $r['orders']===0):
                (self::amount($r['actual_net_minor'],true) && self::amount($r['gross_loss_minor'])));
            $plan=$r['plan_orders']!==null;
            self::ck(!$plan || self::countIn($r['plan_orders'],1,100000));
            foreach (['plan_spend_minor','plan_loss_minor','plan_price_minor','base_net_floor_minor','stress_net_floor_minor'] as $key) {
                self::ck($plan?self::amount($r[$key],str_ends_with($key,'net_floor_minor')):$r[$key]===null);
            }
            if ($r['pricing']!==null) {
                self::ck($plan); $p=$r['pricing'];
                self::shape($p,['status','sample_count','minimum_minor','sample_min_minor','sample_max_minor','proposed_compatible','policy_ref']);
                self::ck(self::has(self::PRICE,$p['status']) && self::countIn($p['sample_count'],2,50) && self::ref($p['policy_ref'])
                    && self::amount($p['sample_min_minor']) && self::amount($p['sample_max_minor'])
                    && strlen($p['sample_min_minor'])<=13 && strlen($p['sample_max_minor'])<=13
                    && (int)$p['sample_min_minor']>0 && (int)$p['sample_max_minor']>=(int)$p['sample_min_minor']
                    && ($p['minimum_minor']===null || (self::amount($p['minimum_minor']) && strlen($p['minimum_minor'])<=13))
                    && is_bool($p['proposed_compatible']));
                self::ck(($p['status']==='no-feasible-price')===($p['minimum_minor']===null));
                if ($p['proposed_compatible']) {
                    self::ck($p['status']==='market-overlap-for-review' && strlen($r['plan_price_minor'])<=13 &&
                        (int)$r['plan_price_minor']>=max((int)$p['minimum_minor'],(int)$p['sample_min_minor']) &&
                        (int)$r['plan_price_minor']<=(int)$p['sample_max_minor']);
                }
            }
            $chosen=$r['portfolio_status']==='selected-for-review';
            $clean=in_array($r['flags'],[['maintain-or-reduce-proposed-volume'],['observed-performance-and-next-plan-pass']],true);
            $conflict=$chosen && (!in_array($r['action'],['scale','hold'],true) || !$clean || $r['pricing']===null || !$r['pricing']['proposed_compatible']);
            self::ck($r['selection_conflict']===$conflict);
            if ($r['portfolio_status']!=='not-reviewed') { self::ck($d['portfolio']!==null && $plan); }
            if ($chosen) {
                self::ck($r['portfolio_reasons']===[] && strlen($r['plan_spend_minor'])<=13 && strlen($r['plan_loss_minor'])<=13);
                ++$selected; $spend+=(int)$r['plan_spend_minor']; $loss+=(int)$r['plan_loss_minor'];
            }
        }
        foreach ($counts as $k=>$v) { self::ck($d['counts'][$k]===$v); }
        if ($d['portfolio']!==null) {
            $p=$d['portfolio']; self::shape($p,['policy_ref','selected_count','direct_spend_minor','loss_minor','remaining_spend_minor','remaining_loss_minor']);
            self::ck(self::ref($p['policy_ref']) && $p['selected_count']===$selected && $p['direct_spend_minor']===(string)$spend && $p['loss_minor']===(string)$loss);
            foreach (['direct_spend_minor','loss_minor','remaining_spend_minor','remaining_loss_minor'] as $k) {
                self::ck(self::amount($p[$k]) && strlen($p[$k])<=13 && (int)$p[$k]<=1000000000000);
            }
            self::ck($spend+(int)$p['remaining_spend_minor']<=1000000000000 && $loss+(int)$p['remaining_loss_minor']<=1000000000000);
        }
        return $d;
    }
    public static function filter(array $rows,string $action,string $query): array {
        return array_values(array_filter($rows,static fn(array $r): bool =>
            ($action==='' || $r['action']===$action) && ($query==='' || stripos($r['product_ref'],$query)!==false)));
    }
    public static function money(?string $v): string {
        if ($v===null) { return 'Sin datos'; }
        $neg=str_starts_with($v,'-'); $digits=str_pad($neg?substr($v,1):$v,3,'0',STR_PAD_LEFT);
        $whole=preg_replace('/\B(?=(\d{3})+(?!\d))/','.',substr($digits,0,-2));
        return 'COP '.($neg?'−':'').$whole.','.substr($digits,-2);
    }
}
