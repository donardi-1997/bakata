<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Minimal JSON Schema subset validator (object/array/scalar, required, enum, const, bounds). */
final class ContractValidator
{
    /** @return list<string> */
    public static function validate(mixed $value,array $schema,string $path='$'): array
    {
        $errors=[];
        if(isset($schema['type'])){
            $types=(array)$schema['type'];$ok=false;
            foreach($types as $type)if(self::isType($value,(string)$type)){$ok=true;break;}
            if(!$ok)return [$path.': expected '.implode('|',$types)];
        }
        if(array_key_exists('const',$schema)&&$value!==$schema['const'])$errors[]=$path.': const mismatch';
        if(isset($schema['enum'])&&!in_array($value,$schema['enum'],true))$errors[]=$path.': not in enum';
        if(is_int($value)||is_float($value)){
            if(isset($schema['minimum'])&&$value<$schema['minimum'])$errors[]=$path.': below minimum';
            if(isset($schema['maximum'])&&$value>$schema['maximum'])$errors[]=$path.': above maximum';
        }
        if(is_string($value)){
            if(isset($schema['maxLength'])&&mb_strlen($value)>$schema['maxLength'])$errors[]=$path.': too long';
            if(isset($schema['pattern'])&&preg_match('/'.$schema['pattern'].'/u',$value)!==1)$errors[]=$path.': pattern mismatch';
        }
        if(is_array($value)){
            $isObject=!array_is_list($value)||$value===[];
            if($isObject&&(isset($schema['properties'])||($schema['type']??null)==='object')){
                foreach((array)($schema['required']??[]) as $key)if(!array_key_exists($key,$value))$errors[]=$path.'.'.$key.': required';
                foreach($value as $key=>$child){
                    if(isset($schema['properties'][$key]))$errors=array_merge($errors,self::validate($child,$schema['properties'][$key],$path.'.'.$key));
                    elseif(($schema['additionalProperties']??true)===false)$errors[]=$path.'.'.$key.': additional property';
                }
            }
            if(array_is_list($value)&&$value!==[]){
                if(isset($schema['items']))foreach($value as $index=>$child)$errors=array_merge($errors,self::validate($child,$schema['items'],$path.'['.$index.']'));
                if(($schema['uniqueItems']??false)&&count($value)!==count(array_unique($value,SORT_REGULAR)))$errors[]=$path.': items not unique';
            }
        }
        return $errors;
    }

    private static function isType(mixed $value,string $type): bool
    {
        return match($type){
            'object'=>is_array($value)&&($value===[]||!array_is_list($value)),
            'array'=>is_array($value)&&($value===[]||array_is_list($value)),
            'string'=>is_string($value),
            'integer'=>is_int($value),
            'number'=>is_int($value)||is_float($value),
            'boolean'=>is_bool($value),
            'null'=>$value===null,
            default=>false,
        };
    }

    /** Forbidden keys and value shapes for aggregate-only documents. @return list<string> */
    public static function piiFindings(array $document): array
    {
        $findings=[];
        $walk=static function(mixed $value,string $path)use(&$walk,&$findings):void{
            if(is_array($value)){
                foreach($value as $key=>$child){
                    if(is_string($key)&&preg_match('/(?:^|_)(?:phone|phone_number|bsuid|email|name|address|body|text|caption|wa_id|to|username)$/',strtolower($key))===1)$findings[]=$path.'.'.$key.': forbidden key';
                    $walk($child,$path.'.'.$key);
                }
                return;
            }
            if(!is_string($value))return;
            if(preg_match('/\A[^@\s]+@[^@\s]+\.[^@\s]+\z/',$value)===1)$findings[]=$path.': email';
            if(preg_match('/\A[A-Z]{2}\.(?:ENT\.)?[A-Za-z0-9]{1,128}\z/',$value)===1)$findings[]=$path.': bsuid';
            if(preg_match('/\A\+?\d{10,15}\z/',$value)===1)$findings[]=$path.': phone-like';
        };
        $walk($document,'$');
        return $findings;
    }
}

/**
 * Aggregate-only bridge from BCS to Control Bakatá. Produces the versioned
 * document in services/contracts/bcs/control-projection-v1.schema.json and
 * publishes it as a WordPress option. Never includes identities or message bodies.
 */
final class ControlProjection
{
    public const OPTION='bakata_bcs_control_projection';
    public const SCHEMA='bakata-bcs-control-v1';

    public function __construct(private Store $store,private Config $config) {}

    public function schemaPath(): string
    {
        return dirname(__DIR__,5).'/services/contracts/bcs/control-projection-v1.schema.json';
    }

    public function schema(): ?array
    {
        $path=$this->schemaPath();
        if(!is_file($path))return null;
        $schema=json_decode((string)file_get_contents($path),true);
        return is_array($schema)?$schema:null;
    }

    /** @return array<string,mixed> */
    public function build(int $since,int $until): array
    {
        if($since<0||$until<$since)throw new \InvalidArgumentException('Invalid projection period.');
        $metrics=(new Metrics($this->store))->snapshot($since,$until);
        $now=$this->store->clock->now();
        $health=$this->health($now);
        $responseSeconds=null;$responses=0;$seconds=0;
        foreach(($metrics['agents']??[]) as $agent){
            $responses+=(int)($agent['responses']??0);
            $seconds+=(int)($agent['response_seconds']??0);
        }
        if($responses>0)$responseSeconds=(int)round($seconds/$responses);
        $messages=$this->messageCounts($since,$until);
        $conversations=$this->conversationCounts($since,$until);
        $satisfaction=(new Satisfaction($this->store))->aggregate($since,$until);
        $total=$conversations['total'];
        $closed=$conversations['closed'];
        return [
            'schema'=>self::SCHEMA,
            'generated_at'=>$now,
            'period'=>['since'=>$since,'until'=>$until],
            'activation'=>[
                'live_send'=>$this->config->liveSendAllowed(),
                'campaigns'=>$this->config->campaignsAllowed(),
                'order_writes'=>$this->config->orderWritesAllowed(),
                'ai_external'=>$this->config->externalAiAllowed(),
                'ai_provider'=>(string)$this->config->get('ai_provider'),
                'kill_switch'=>$this->config->killSwitch(),
                'meta_configured'=>$this->config->get('phone_number_id')!==''&&$this->config->hasSecret('ACCESS_TOKEN'),
                'webhook_configured'=>$this->config->hasSecret('VERIFY_TOKEN')&&$this->config->hasSecret('APP_SECRET'),
            ],
            'health'=>$health,
            'conversations'=>[
                'total'=>$conversations['total'],'open'=>$conversations['open'],'closed'=>$conversations['closed'],
                'ai'=>$conversations['ai'],'human'=>$conversations['human'],'paused'=>$conversations['paused'],
                'assigned'=>(int)($metrics['conversations']['assigned']??0),
                'handoffs'=>(int)($metrics['conversations']['handoffs']??0),
            ],
            'messages'=>$messages,
            'quality'=>[
                'avg_response_seconds'=>$responseSeconds,
                'unsupported_inbound'=>$this->count('SELECT COUNT(*) n FROM '.$this->store->db->table('messages')
                    .' WHERE direction=? AND type=? AND created_at>=? AND created_at<?',['in','unsupported',$since,$until]),
                'injection_blocked'=>$this->auditCount('ai.injection_blocked',$since,$until),
                'ai_fallbacks'=>$this->auditCount('ai.fallback',$since,$until),
                'satisfaction'=>$satisfaction,
            ],
            'commerce'=>[
                'conversions'=>(int)($metrics['conversions']??0),
                'revenue_minor'=>(int)($metrics['revenue_minor']??0),
                'recovered_revenue_minor'=>(int)($metrics['recovered_revenue_minor']??0),
                'cost_minor'=>(int)($metrics['cost_minor']??0),
                'contribution_minor'=>(int)($metrics['contribution_minor']??0),
                'profitability_minor'=>null,
            ],
            'metrics'=>[
                'resolution_rate'=>$total>0?round($closed/$total,4):null,
                'first_response_seconds'=>$responseSeconds,
                'csat_average'=>$satisfaction['average'],
                'cost_per_resolution_minor'=>$closed>0?(int)round(((int)($metrics['cost_minor']??0))/$closed):null,
                'messages_per_conversation'=>$total>0?round(((int)($messages['recorded']??0))/$total,2):null,
            ],
            'ai'=>[
                'provider'=>(string)$this->config->get('ai_provider'),
                'budget_micros_usd'=>(int)$this->config->get('ai_budget_micros_usd'),
                'spent_micros_usd'=>$this->store->counter(AiBudget::KEY),
            ],
            'unknown_inputs'=>array_values(array_intersect(['cogs','refunds','payment_fees','ad_spend'],
                (array)($metrics['unknown_inputs']??['cogs','refunds','payment_fees','ad_spend']))),
            'privacy'=>['aggregate_only'=>true,'contains_pii'=>false],
        ];
    }

    /**
     * The PII scan always runs. Schema validation runs when the versioned schema
     * is available (it lives in services/contracts, outside the plugin directory).
     * PII findings name paths only, never the offending values.
     */
    public static function assertContract(array $projection,?array $schema): void
    {
        $errors=$schema!==null?ContractValidator::validate($projection,$schema):[];
        $findings=ContractValidator::piiFindings($projection);
        if($errors!==[]||$findings!==[])throw new \DomainException('Control projection violates its contract: '.implode('; ',array_merge($errors,$findings)));
    }

    private function validated(int $since,int $until): array
    {
        $projection=$this->build($since,$until);
        self::assertContract($projection,$this->schema());
        return $projection;
    }

    public function publish(int $since,int $until): array
    {
        $projection=$this->validated($since,$until);
        if(function_exists('update_option'))update_option(self::OPTION,$projection,false);
        return $projection;
    }

    /**
     * Atomic private export for Control's read_export transport: no wp-cli,
     * no public endpoint, no database access by the consumer.
     * @return array{ok:bool,reason:string,bytes:int,path:string}
     */
    public function exportTo(int $since,int $until,string $directory): array
    {
        $directory=rtrim($directory,'/\\');
        if($directory===''||!is_dir($directory)||is_link($directory))
            return ['ok'=>false,'reason'=>'export_dir_unavailable','bytes'=>0,'path'=>''];
        $projection=$this->validated($since,$until);
        $json=json_encode($projection,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
        if(strlen($json)>self::MAX_TRANSPORT_BYTES)
            return ['ok'=>false,'reason'=>'too_large','bytes'=>strlen($json),'path'=>''];
        $path=$directory.DIRECTORY_SEPARATOR.'control-projection.json';
        if(is_link($path))return ['ok'=>false,'reason'=>'target_is_symlink','bytes'=>0,'path'=>$path];
        $temp=tempnam($directory,'.bcs-');
        if($temp===false||dirname($temp)!==realpath($directory)){
            if(is_string($temp))@unlink($temp);
            return ['ok'=>false,'reason'=>'export_write_failed','bytes'=>0,'path'=>$path];
        }
        try{
            if(file_put_contents($temp,$json,LOCK_EX)!==strlen($json))throw new \RuntimeException('write');
            @chmod($temp,0640);
            if(!rename($temp,$path))throw new \RuntimeException('rename');
        }catch(\Throwable){
            @unlink($temp);
            return ['ok'=>false,'reason'=>'export_write_failed','bytes'=>0,'path'=>$path];
        }
        return ['ok'=>true,'reason'=>'exported','bytes'=>strlen($json),'path'=>$path];
    }

    public function export(int $since,int $until): string
    {
        return json_encode($this->build($since,$until),JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
    }

    public const MAX_TRANSPORT_BYTES=65536;

    /**
     * Pure payload for the read-only CLI transport; it never reads WordPress.
     * Exit codes: 0 ok, 3 unavailable, 4 too large, 5 invalid contract.
     * @return array{exit:int,json:?string,error:?string}
     */
    public static function cliPayload(?array $stored,int $maxBytes=self::MAX_TRANSPORT_BYTES): array
    {
        if($stored===null)return ['exit'=>3,'json'=>null,'error'=>'projection-unavailable'];
        if(($stored['schema']??null)!==self::SCHEMA)return ['exit'=>5,'json'=>null,'error'=>'projection-schema-unsupported'];
        if(($stored['privacy']['aggregate_only']??null)!==true||($stored['privacy']['contains_pii']??null)!==false)
            return ['exit'=>5,'json'=>null,'error'=>'projection-privacy-invalid'];
        try{$json=json_encode($stored,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);}
        catch(\JsonException){return ['exit'=>5,'json'=>null,'error'=>'projection-encoding-invalid'];}
        if(strlen($json)>max(1024,min(1_048_576,$maxBytes)))return ['exit'=>4,'json'=>null,'error'=>'projection-too-large'];
        return ['exit'=>0,'json'=>$json,'error'=>null];
    }

    /** @return array<string,mixed> */
    private function health(int $now): array
    {
        $dead=$this->count('SELECT COUNT(*) n FROM '.$this->store->db->table('inbox').' WHERE status=?',['dead']);
        $failed=$this->count('SELECT COUNT(*) n FROM '.$this->store->db->table('outbox').' WHERE status=?',['failed']);
        $ambiguous=$this->count('SELECT COUNT(*) n FROM '.$this->store->db->table('outbox').' WHERE status=?',['ambiguous']);
        $locked=$this->count('SELECT COUNT(*) n FROM '.$this->store->db->table('counters')
            .' WHERE k LIKE ? AND n>=? AND expires_at>?',['identity:fail:%',IdentityVerifier::MAX_FAILURES,$now]);
        $breaker=$this->store->counter('breaker:open')>0;
        return ['ok'=>$dead===0&&$failed===0&&$ambiguous===0&&!$breaker,'dead_inbox'=>$dead,
            'failed_outbox'=>$failed,'ambiguous_outbox'=>$ambiguous,'breaker_open'=>$breaker,'identity_locked'=>$locked];
    }

    /** @return array<string,int> */
    private function messageCounts(int $since,int $until): array
    {
        $counts=['recorded'=>0,'inbound'=>0,'outbound'=>0,'sent'=>0,'delivered'=>0,'read'=>0,'failed'=>0,'ambiguous'=>0];
        $rows=$this->store->db->all('SELECT direction,status,COUNT(*) n FROM '.$this->store->db->table('messages')
            .' WHERE created_at>=? AND created_at<? GROUP BY direction,status',[$since,$until]);
        foreach($rows as $row){
            $n=(int)$row['n'];$direction=(string)$row['direction'];$status=(string)$row['status'];
            $counts['recorded']+=$n;
            if($direction==='in')$counts['inbound']+=$n;else $counts['outbound']+=$n;
            if(in_array($status,['sent','delivered','read','failed','ambiguous'],true))$counts[$status]+=$n;
        }
        return $counts;
    }

    /** @return array<string,int> */
    private function conversationCounts(int $since,int $until): array
    {
        $out=['total'=>0,'open'=>0,'closed'=>0,'ai'=>0,'human'=>0,'paused'=>0];
        foreach($this->store->db->all('SELECT status,mode,COUNT(*) n FROM '.$this->store->db->table('conversations')
            .' WHERE created_at>=? AND created_at<? GROUP BY status,mode',[$since,$until]) as $row){
            $n=(int)$row['n'];$out['total']+=$n;
            if(($row['status']??'')==='open')$out['open']+=$n;else $out['closed']+=$n;
            $mode=(string)($row['mode']??'');
            if(in_array($mode,['ai','human','paused'],true))$out[$mode]+=$n;
        }
        return $out;
    }

    private function count(string $sql,array $params): int
    {
        return (int)($this->store->db->one($sql,$params)['n']??0);
    }

    private function auditCount(string $action,int $since,int $until): int
    {
        return $this->count('SELECT COUNT(*) n FROM '.$this->store->db->table('audit')
            .' WHERE action=? AND at>=? AND at<?',[$action,$since,$until]);
    }
}
