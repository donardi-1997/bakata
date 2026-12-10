<?php
declare(strict_types=1);
namespace Bakata\Core\Observability;

use Bakata\Core\WhatsApp\Clock;
use Bakata\Core\WhatsApp\Db;

/**
 * Pure composition of the Action Scheduler observation contract
 * `bakata-action-scheduler-v1`.
 *
 * Semantics (proposed to A1/A3, pending ACK):
 * - total = pending + in-progress + failed (non-terminal actions). past_due is
 *   a subset of pending and is NOT added again. A null component makes total
 *   null: unknown is never reported as zero.
 * - runner/policy_hold are only reported when a fresh `bakata-scheduler-status-v1`
 *   document with a trusted timestamp is available. Otherwise they are
 *   `unknown`/null. `policy_hold` is true only for a fresh `policy-hold`
 *   decision, false for other fresh known decisions, null when unknown.
 */
final class ActionSchedulerSnapshot
{
    public const SCHEMA='bakata-action-scheduler-v1';
    public const RUNNER_STATES=['active','policy_hold','error','stale','unknown'];
    public const STATUS_SCHEMA='bakata-scheduler-status-v1';
    public const MAX_AGE=600;

    public static function total(?int $pending,?int $inProgress,?int $failed): ?int
    {
        return $pending===null||$inProgress===null||$failed===null?null:$pending+$inProgress+$failed;
    }

    /**
     * @param array<string,mixed>|null $input bare status document or {status,observed_at}
     * @return array{runner:string,policy_hold:?bool}
     */
    public static function runner(?array $input,int $captured,int $maxAge=self::MAX_AGE): array
    {
        if($input===null)return ['runner'=>'unknown','policy_hold'=>null];
        $document=$input['status']??$input;
        $observed=$input['observed_at']??null;
        if(!is_array($document)||($document['schema']??null)!==self::STATUS_SCHEMA)return ['runner'=>'unknown','policy_hold'=>null];
        $decision=$document['decision']??null;
        $known=['maintenance','maintenance-ran','policy-hold','skipped-lock-busy','error'];
        if(!is_string($decision)||!in_array($decision,$known,true))return ['runner'=>'unknown','policy_hold'=>null];
        $generated=$document['generated_at']??$observed;
        if(!is_int($generated)||$generated<=0)return ['runner'=>'unknown','policy_hold'=>null];
        if($generated>$captured+300||$captured-$generated>max(60,$maxAge))return ['runner'=>'stale','policy_hold'=>null];
        return match($decision){
            'policy-hold'=>['runner'=>'policy_hold','policy_hold'=>true],
            'error'=>['runner'=>'error','policy_hold'=>null],
            default=>['runner'=>'active','policy_hold'=>false],
        };
    }

    /**
     * @param array{pending?:mixed,in_progress?:mixed,failed?:mixed,past_due?:mixed,last_execution?:mixed} $counts
     * @param array<string,mixed>|null $runner
     * @return array<string,mixed>
     */
    public static function compose(array $counts,?array $runner,int $captured): array
    {
        $pending=self::count($counts['pending']??null);
        $inProgress=self::count($counts['in_progress']??null);
        $failed=self::count($counts['failed']??null);
        $pastDue=self::count($counts['past_due']??null);
        $last=$counts['last_execution']??null;
        $state=self::runner($runner,$captured);
        return [
            'schema'=>self::SCHEMA,
            'total'=>self::total($pending,$inProgress,$failed),
            'pending'=>$pending,
            'past_due'=>$pastDue,
            'failed'=>$failed,
            'runner'=>$state['runner'],
            'policy_hold'=>$state['policy_hold'],
            'last_execution'=>is_string($last)
                &&preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\z/',$last)===1?$last:null,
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
        $counts=['pending'=>null,'in_progress'=>null,'failed'=>null,'past_due'=>null,'last_execution'=>null];
        $exit=0;
        $this->deadline=microtime(true)+$this->timeoutSeconds;
        try{
            $table=$this->db->table('actionscheduler_actions');
            $hint='/*+ MAX_EXECUTION_TIME('.($this->timeoutSeconds*1000).') */ ';
            $now=gmdate('Y-m-d H:i:s',$captured);
            $counts['pending']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=?',['pending'])['n']??0);
            $counts['in_progress']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=?',['in-progress'])['n']??0);
            $counts['failed']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=?',['failed'])['n']??0);
            $counts['past_due']=(int)($this->one($hint.'SELECT COUNT(*) n FROM '.$table.' WHERE status=? AND scheduled_date_gmt<=?',['pending',$now])['n']??0);
            $last=(string)($this->one($hint.'SELECT MAX(last_attempt_gmt) last FROM '.$table
                .' WHERE last_attempt_gmt IS NOT NULL AND last_attempt_gmt>?',['0000-00-00 00:00:00'])['last']??'');
            $counts['last_execution']=preg_match('/\A\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\z/',$last)===1
                ?str_replace(' ','T',$last).'Z':null;
        }catch(\Throwable){
            $counts=['pending'=>null,'in_progress'=>null,'failed'=>null,'past_due'=>null,'last_execution'=>null];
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
