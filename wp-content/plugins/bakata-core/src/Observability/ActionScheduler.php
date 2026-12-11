<?php
declare(strict_types=1);
namespace Bakata\Core\Observability;

use Bakata\Core\WhatsApp\Clock;
use Bakata\Core\WhatsApp\Db;

/**
 * Pure composition of the Action Scheduler observation contract
 * `bakata-action-scheduler-v1`, aligned with A1's consumer
 * (infra/ops-control/action_scheduler.py) and its published schema.
 *
 * Semantics:
 * - total = all rows observed in the actions table (A1 schema). It bounds the
 *   other counts; past_due is a subset of pending.
 * - Unknown is never zero: unavailable counts are null and the consumer maps
 *   the whole document to UNKNOWN.
 * - runner is only "active" with fresh runner-status evidence; "disabled"
 *   cannot be proven from inside the container and is never invented.
 * - policy_hold is the count of held hooks (unknown + review-required) from a
 *   fresh runner status: a documented lower bound, never a promise of exact
 *   held actions. It is null when no evidence exists.
 */
final class ActionSchedulerSnapshot
{
    public const SCHEMA='bakata-action-scheduler-v1';
    public const RUNNER_STATES=['active','disabled','unknown'];
    public const STATUS_SCHEMA='bakata-scheduler-status-v1';
    public const MAX_AGE=900;

    /**
     * policy_hold is a LOWER BOUND of held actions: the runner status exposes
     * held hooks, not action rows. policy_hold_exact is therefore false except
     * for a fresh non-hold decision, where zero is exact.
     * @param array<string,mixed>|null $input bare status document or {status,observed_at}
     * @return array{runner:string,policy_hold:?int,policy_hold_exact:bool}
     */
    public static function runner(?array $input,int $captured,int $maxAge=self::MAX_AGE): array
    {
        $unknown=['runner'=>'unknown','policy_hold'=>null,'policy_hold_exact'=>false];
        if($input===null)return $unknown;
        $document=$input['status']??$input;
        $observed=$input['observed_at']??null;
        if(!is_array($document)||($document['schema']??null)!==self::STATUS_SCHEMA)return $unknown;
        $decision=$document['decision']??null;
        $known=['maintenance','maintenance-ran','policy-hold','skipped-lock-busy','error'];
        if(!is_string($decision)||!in_array($decision,$known,true))return $unknown;
        $generated=$document['generated_at']??$observed;
        if(!is_int($generated)||$generated<=0)return $unknown;
        if($generated>$captured+300||$captured-$generated>max(60,$maxAge))return $unknown;
        if($decision==='error')return ['runner'=>'active','policy_hold'=>null,'policy_hold_exact'=>false];
        if($decision==='policy-hold'){
            $held=max(0,(int)($document['unknown_hooks']??0))+max(0,(int)($document['review_required_hooks']??0));
            return ['runner'=>'active','policy_hold'=>$held>0?$held:null,'policy_hold_exact'=>false];
        }
        return ['runner'=>'active','policy_hold'=>0,'policy_hold_exact'=>true];
    }

    /**
     * @param array{all?:mixed,pending?:mixed,failed?:mixed,past_due?:mixed,last_execution?:mixed} $counts
     * @param array<string,mixed>|null $runner
     * @return array<string,mixed>
     */
    public static function compose(array $counts,?array $runner,int $captured): array
    {
        $state=self::runner($runner,$captured);
        $last=$counts['last_execution']??null;
        return [
            'schema'=>self::SCHEMA,
            'generated_at'=>$captured,
            'total'=>self::count($counts['all']??null),
            'pending'=>self::count($counts['pending']??null),
            'past_due'=>self::count($counts['past_due']??null),
            'failed'=>self::count($counts['failed']??null),
            'runner'=>$state['runner'],
            'policy_hold'=>$state['policy_hold'],
            'policy_hold_exact'=>$state['policy_hold_exact'],
            'last_execution'=>is_int($last)&&$last>0?$last:null,
            'captured'=>$captured,
        ];
    }

    private static function count(mixed $value): ?int
    {
        return is_int($value)&&$value>=0?$value:null;
    }
}

/**
 * Bounded, read-only reader over the Action Scheduler actions table. It never
 * selects hooks, arguments, logs or claims, and a missing table or query error
 * yields null counts plus exit 3 instead of fake zeros.
 */
final class ActionSchedulerReader
{
    private float $deadline=0.0;

    public function __construct(private Db $db,private Clock $clock,private int $timeoutSeconds=8)
    {
        $this->timeoutSeconds=max(1,min(30,$timeoutSeconds));
    }

    /** @return array{exit:int,document:array<string,mixed>} */
    public function capture(?string $runnerJson=null): array
    {
        $captured=$this->clock->now();
        $runner=null;
        if(is_string($runnerJson)&&trim($runnerJson)!==''){
            $decoded=json_decode(mb_substr($runnerJson,0,65536),true);
            if(is_array($decoded))$runner=$decoded;
        }
        $counts=['all'=>null,'pending'=>null,'failed'=>null,'past_due'=>null,'last_execution'=>null];
        $exit=0;
        $this->deadline=microtime(true)+$this->timeoutSeconds;
        try{
            $table=$this->db->table('actionscheduler_actions');
            $hint='/*+ MAX_EXECUTION_TIME('.($this->timeoutSeconds*1000).') */ ';
            $now=gmdate('Y-m-d H:i:s',$captured);
            $counts['all']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table,[])['n']??0);
            $counts['pending']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=?',['pending'])['n']??0);
            $counts['failed']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=?',['failed'])['n']??0);
            $counts['past_due']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=? AND scheduled_date_gmt<=?',['pending',$now])['n']??0);
            $last=(string)($this->one($hint.'SELECT MAX(last_attempt_gmt) last FROM '.$table
                .' WHERE last_attempt_gmt IS NOT NULL AND last_attempt_gmt>?',['0000-00-00 00:00:00'])['last']??'');
            $counts['last_execution']=preg_match('/\A\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\z/',$last)===1
                ?(int)strtotime($last.' UTC'):null;
        }catch(\Throwable){
            $counts=['all'=>null,'pending'=>null,'failed'=>null,'past_due'=>null,'last_execution'=>null];
            $exit=3;
        }
        return ['exit'=>$exit,'document'=>ActionSchedulerSnapshot::compose($counts,$runner,$captured)];
    }

    private function one(string $sql,array $params): ?array
    {
        if(microtime(true)>$this->deadline)throw new \RuntimeException('observability deadline exceeded');
        return $this->db->one($sql,$params);
    }
}
