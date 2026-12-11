<?php
declare(strict_types=1);
namespace Bakata\Core\Commerce;

/**
 * Pure scheduling decision for the proposed two-product pilot.
 * Does not grant authority, acquire a lease, access WordPress or call Dropi.
 * A future authorized runner must reserve attempts durably under a lock.
 */
final class DropifyRefreshPlan
{
    public const INTERVAL=1800;
    public const MAX_PER_CYCLE=2;
    public const MAX_PER_DAY=96;

    /**
     * $candidates: verified local draft identities plus last observation Unix
     * timestamp (null = never observed). $attempts: complete rolling-day ledger
     * of reserved attempts, including failed/uncertain attempts.
     * Ledger must already be validated and loaded by an authorized caller.
     */
    public static function select(int $now,array $candidates,array $attempts): array
    {
        if ($now<86400 || !array_is_list($candidates) || !array_is_list($attempts)
            || count($candidates)>100 || count($attempts)>10000) {
            throw new \InvalidArgumentException('Invalid scheduling input');
        }
        $last=[];$daily=0;$uncertain=false;$seen=[];
        $identity=static function(array $row): string {
            foreach (['store_id','source_id'] as $field) {
                if (!is_int($row[$field]??null) || $row[$field]<1 || $row[$field]>999999999999) {
                    throw new \InvalidArgumentException('Invalid source identity');
                }
            }
            return $row['store_id'].':'.$row['source_id'];
        };
        foreach ($attempts as $row) {
            if (!is_array($row)) { throw new \InvalidArgumentException('Invalid attempt'); }
            $key=$identity($row);
            $at=$row['at']??null;
            $state=$row['state']??null;
            if (!is_int($at) || $at<0 || $at>$now || !in_array($state,['succeeded','failed','uncertain','reserved'],true)) {
                throw new \InvalidArgumentException('Invalid attempt');
            }
            if (in_array($state,['uncertain','reserved'],true)) { $uncertain=true; }
            if ($at>$now-86400) { ++$daily; }
            $last[$key]=max($last[$key]??0,$at);
        }
        $due=[];$local=[];
        foreach ($candidates as $row) {
            if (!is_array($row)) { throw new \InvalidArgumentException('Invalid candidate'); }
            $key=$identity($row);
            $id=$row['product_id']??null;
            $at=$row['observed_at']??null;
            if (!is_int($id) || $id<1 || isset($seen[$key]) || isset($local[$id])
                || !array_key_exists('observed_at',$row)
                || ($at!==null && (!is_int($at) || $at<0 || $at>$now))) {
                throw new \InvalidArgumentException('Invalid or duplicate candidate');
            }
            $seen[$key]=true;$local[$id]=true;
            $effective=max($at??0,$last[$key]??0);
            if ($effective<=$now-self::INTERVAL) {
                $due[]=['product_id'=>$id,'store_id'=>$row['store_id'],'source_id'=>$row['source_id'],'effective_at'=>$effective];
            }
        }
        if ($uncertain) { return ['decision'=>'hold_uncertain','products'=>[]]; }
        if ($daily>=self::MAX_PER_DAY) { return ['decision'=>'hold_budget','products'=>[]]; }
        usort($due,static fn(array $a,array $b): int => [$a['effective_at'],$a['product_id']] <=> [$b['effective_at'],$b['product_id']]);
        $selected=array_slice($due,0,min(self::MAX_PER_CYCLE,self::MAX_PER_DAY-$daily));
        return ['decision'=>$selected?'due':'idle','products'=>array_map(static function(array $row): array {
            unset($row['effective_at']);return $row;
        },$selected)];
    }
}
