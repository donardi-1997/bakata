<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Local preliminary screening of latest visible observations, not scoring or approval. */
final class VisibleCatalogQuality
{
    public const LIMIT=10000;
    public const POLICY=['min_stock'=>20,'min_suggested'=>60000,'max_suggested'=>150000,'min_spread'=>30000,'max_age_seconds'=>86400,'shortlist_limit'=>50];

    private static function group(array &$groups,string $label,string $state,?int $stock): void
    {
        $label=trim($label);
        // Prefix the key to preserve numeric labels and distinguish missing values.
        $key=$label===''?'missing':'label:'.$label;
        if (!isset($groups[$key])) $groups[$key]=['label'=>$label,'products'=>0,'eligible'=>0,'needs_evidence'=>0,'below_filter'=>0,'stock_unknown'=>0,'stock_positive'=>0];
        ++$groups[$key]['products'];++$groups[$key][$state];
        if ($stock===null) ++$groups[$key]['stock_unknown'];
        elseif ($stock>0) ++$groups[$key]['stock_positive'];
    }

    private static function topGroups(array $groups): array
    {
        // Keep missing values visible even when outside the top ten.
        $missing=$groups['missing']??null;unset($groups['missing']);
        $rows=array_values($groups);
        usort($rows,static fn($a,$b)=>[-$a['eligible'],-$a['products'],$a['label']]<=>[-$b['eligible'],-$b['products'],$b['label']]);
        $top=array_slice($rows,0,10);
        $other=['label'=>'','products'=>0,'eligible'=>0,'needs_evidence'=>0,'below_filter'=>0,'stock_unknown'=>0,'stock_positive'=>0];
        foreach (array_slice($rows,10) as $r) foreach ($other as $k=>$v) if ($k!=='label') $other[$k]+=$r[$k];
        return ['top'=>$top,'other'=>$other,'missing'=>$missing,'distinct'=>count($rows)];
    }

    public static function report(iterable $rows,int $now,array $policy=self::POLICY): array
    {
        if ($now<=0 || array_keys($policy)!==array_keys(self::POLICY)) throw new \InvalidArgumentException('Policy');
        foreach ($policy as $v) if (!is_int($v)||$v<1||$v>10000000) throw new \InvalidArgumentException('Policy');
        if ($policy['min_suggested']>$policy['max_suggested']||$policy['shortlist_limit']>100||$policy['max_age_seconds']>604800) throw new \InvalidArgumentException('Policy');
        $quality=array_fill_keys(['sku_missing','category_missing','warehouse_missing','price_missing','price_zero','suggested_missing','suggested_zero','stock_unknown','stock_zero','stock_positive','suggested_below_price','stale','future','duplicate_sku_products'],0);
        $states=['eligible'=>0,'needs_evidence'=>0,'below_filter'=>0];
        $reasons=array_fill_keys(['stale_or_future','stock_unknown','price_unknown_or_zero','suggested_unknown_or_zero','stock_below_min','suggested_outside_range','spread_below_min'],0);
        $seen=[];$skus=[];$short=[];$n=0;$oldest=null;$latest=null;
        $categories=[];$warehouses=[];
        $bands=array_fill_keys(['unknown','zero','under_60000','60000_to_99999','100000_to_150000','over_150000'],0);
        foreach ($rows as $row) {
            if (++$n>self::LIMIT) throw new \RuntimeException('Catalog exceeds audit scope');
            if (!is_array($row)||!is_string($row['identity']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$row['identity'])
                ||isset($seen[$row['identity']])||!is_string($row['payload']??null)||strlen($row['payload'])>16384
                ||!is_string($row['digest']??null)||!hash_equals($row['digest'],hash('sha256',$row['payload']))
                ||!is_string($row['observed_at']??null)) throw new \RuntimeException('Invalid observation');
            $seen[$row['identity']]=true;
            $v=json_decode($row['payload'],true,12,JSON_THROW_ON_ERROR);
            if (!is_array($v)) throw new \RuntimeException('Invalid payload');
            // Rule A: media never enters the observation payload. Classify by the
            // exact v1/v2 key set and reject anything else (a v3/images payload is
            // never counted as v2).
            $keys=array_keys($v);sort($keys);
            $v1=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store'];sort($v1);
            $v2=array_merge($v1,['supplier_store_id']);sort($v2);
            if ($keys!==$v1&&$keys!==$v2) throw new \RuntimeException('Invalid payload schema');
            if ($keys===$v2&&(!is_string($v['supplier_store_id'])
                ||preg_match('/\A[1-9][0-9]{0,9}\z/D',$v['supplier_store_id'])!==1))
                throw new \RuntimeException('Invalid supplier store');
            foreach (['external_id','title','store','sku','category','warehouse'] as $k) {
                if (!is_string($v[$k]??null)||strlen($v[$k])>2048) throw new \RuntimeException('Invalid field');
            }
            if (!preg_match('/\A[1-9][0-9]{0,29}\z/D',$v['external_id'])||trim($v['title'])===''||trim($v['store'])===''
                ||!hash_equals($row['identity'],hash('sha256',json_encode([$v['store'],$v['external_id']],JSON_THROW_ON_ERROR)))) throw new \RuntimeException('Identity mismatch');
            foreach (['display_price'=>10000000000,'suggested_price'=>10000000000,'display_stock'=>10000000] as $k=>$max) {
                if (!array_key_exists($k,$v)||($v[$k]!==null&&(!is_int($v[$k])||$v[$k]<0||$v[$k]>$max))) throw new \RuntimeException('Invalid numeric observation');
            }
            $at=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$row['observed_at'],new \DateTimeZone('UTC'));
            if (!$at||$at->format('Y-m-d\TH:i:s.v\Z')!==$row['observed_at']) throw new \RuntimeException('Invalid observation time');
            $stamp=$at->getTimestamp();$oldest=$oldest===null?$stamp:min($oldest,$stamp);$latest=$latest===null?$stamp:max($latest,$stamp);
            foreach (['sku','category','warehouse'] as $k) if (trim($v[$k])==='') ++$quality[$k.'_missing'];
            if (trim($v['sku'])!=='') {
                $key=hash('sha256',json_encode([$v['store'],$v['sku']],JSON_THROW_ON_ERROR));
                $skus[$key]=($skus[$key]??0)+1;
            }
            $price=$v['display_price'];$suggested=$v['suggested_price'];$stock=$v['display_stock'];
            $spread=$price!==null&&$suggested!==null?$suggested-$price:null;
            if ($price===null) ++$quality['price_missing'];elseif ($price===0) ++$quality['price_zero'];
            if ($suggested===null) ++$quality['suggested_missing'];elseif ($suggested===0) ++$quality['suggested_zero'];
            ++$quality[$stock===null?'stock_unknown':($stock===0?'stock_zero':'stock_positive')];
            if ($spread!==null&&$spread<0) ++$quality['suggested_below_price'];
            $stale=$now-$stamp>$policy['max_age_seconds'];$future=$stamp>$now;
            if ($stale) ++$quality['stale'];if ($future) ++$quality['future'];
            $unknown=['stale_or_future'=>$stale||$future,'stock_unknown'=>$stock===null,'price_unknown_or_zero'=>$price===null||$price===0,'suggested_unknown_or_zero'=>$suggested===null||$suggested===0];
            $below=['stock_below_min'=>$stock!==null&&$stock<$policy['min_stock'],'suggested_outside_range'=>$suggested!==null&&$suggested>0&&($suggested<$policy['min_suggested']||$suggested>$policy['max_suggested']),'spread_below_min'=>$price!==null&&$price>0&&$suggested!==null&&$suggested>0&&$spread<$policy['min_spread']];
            foreach ($unknown+$below as $reason=>$flag) if ($flag) ++$reasons[$reason];
            // Stale/future observations cannot establish a current failed commercial filter.
            // Keep historical reasons visible, but require refreshed evidence first.
            $state=($stale||$future)?'needs_evidence':(in_array(true,$below,true)?'below_filter':(in_array(true,$unknown,true)?'needs_evidence':'eligible'));
            ++$states[$state];
            self::group($categories,$v['category'],$state,$stock);
            self::group($warehouses,$v['warehouse'],$state,$stock);
            $band=match(true) {
                $suggested===null=>'unknown',$suggested===0=>'zero',$suggested<60000=>'under_60000',
                $suggested<100000=>'60000_to_99999',$suggested<=150000=>'100000_to_150000',default=>'over_150000',
            };
            ++$bands[$band];
            if ($state!=='eligible') continue;
            $short[]=['identity'=>$row['identity'],'external_id'=>$v['external_id'],'title'=>$v['title'],'sku'=>$v['sku'],'price'=>$price,'suggested'=>$suggested,'stock'=>$stock,'spread'=>$spread,'observed_at'=>$row['observed_at'],'digest'=>$row['digest']];
            usort($short,static fn($a,$b)=>[-$a['spread'],-$a['stock'],$a['identity']]<=>[-$b['spread'],-$b['stock'],$b['identity']]);
            if (count($short)>$policy['shortlist_limit']) array_pop($short);
        }
        foreach ($skus as $count) if ($count>1) $quality['duplicate_sku_products']+=$count;
        return ['schema'=>'bakata-visible-catalog-quality-v1','products'=>$n,'quality'=>$quality,'states'=>$states,'reasons'=>$reasons,'shortlist'=>$short,'policy'=>$policy,'oldest_at'=>$oldest,'latest_at'=>$latest,
            'dashboard'=>['categories'=>self::topGroups($categories),'warehouses'=>self::topGroups($warehouses),'suggested_price_bands'=>$bands],
            'coverage_verified'=>false,'commercial_authorized'=>false,'basis'=>'latest-visible-observations','price_basis'=>'displayed-not-confirmed-cost'];
    }
}
