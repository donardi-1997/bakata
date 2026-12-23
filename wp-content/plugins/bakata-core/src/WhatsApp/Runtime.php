<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** WordPress runtime hooks for privacy, retention and operational health. */
final class Runtime
{
    public const RETENTION_HOOK='bakata_bcc_retention';
    public const HEALTH_HOOK='bakata_bcc_health';
    public const INTELLIGENCE_HOOK='bakata_bcc_intelligence_projection';
    public const CONTROL_EXPORT_HOOK='bakata_bcs_control_export';
    public const WORKER_HOOK='bakata_bcc_worker';
    public const WORKER_INTERVAL='bakata_bcc_minute';

    public static function register(): void
    {
        add_filter('wp_privacy_personal_data_exporters',[self::class,'exporters']);
        add_filter('wp_privacy_personal_data_erasers',[self::class,'erasers']);
        add_filter('cron_schedules',[self::class,'cronSchedules']);
        add_action(self::WORKER_HOOK,[self::class,'runWorker']);
        add_action('init',[self::class,'schedule']);
        add_action(self::RETENTION_HOOK,[self::class,'retention']);
        add_action(self::HEALTH_HOOK,[self::class,'checkHealth']);
        add_action(self::INTELLIGENCE_HOOK,[self::class,'publishIntelligence']);
        add_action(self::CONTROL_EXPORT_HOOK,[self::class,'exportControlProjection']);
    }

    private static function services(): array
    {
        $db=new WpdbDb($GLOBALS['wpdb']);$config=Config::fromWordPress();$store=new Store($db,new SystemClock(),$config);
        return [$store,$config];
    }

    /** Wires the inbound pipeline once; shared by the REST webhook and the queue worker. */
    public static function inboundProcessor(Store $store,Config $config,Policy $policy): InboundProcessor
    {
    $commerceAgent = new \Bakata\Core\WhatsApp\Agent(
        new \Bakata\Core\WhatsApp\CommerceAgent(
            new \Bakata\Core\WhatsApp\IntentEngine(),
            new \Bakata\Core\WhatsApp\CatalogResponder(
                new \Bakata\Core\WhatsApp\CompositeCatalogGateway(
                    new \Bakata\Core\WhatsApp\WooCatalogGateway($config),
                    new \Bakata\Core\WhatsApp\IntelligenceCatalogSource()
                ),
                new \Bakata\Core\WhatsApp\GroundedRecommender($config)
            ),
            \Bakata\Core\WhatsApp\FaqCatalog::fromWordPress()->responder(),
            new \Bakata\Core\WhatsApp\RuleBasedAgent(),
            new \Bakata\Core\WhatsApp\SecureOrderLookup(
                new \Bakata\Core\WhatsApp\OrderActions(new \Bakata\Core\WhatsApp\WooOrderGateway(), $store, $config)
            )
        ),
        $config,
        $store,
        new \Bakata\Core\WhatsApp\RuleBasedAgent()
    );
    $mediaIngestor = new \Bakata\Core\WhatsApp\CloudMediaIngestor(
        new \Bakata\Core\WhatsApp\CloudApi($config, new \Bakata\Core\WhatsApp\WpHttpTransport()),
        new \Bakata\Core\WhatsApp\MediaProcessor($config, new \Bakata\Core\WhatsApp\DisabledMediaInterpreter())
    );
        return new InboundProcessor($store,$config,$policy,$commerceAgent,$mediaIngestor,new Satisfaction($store));
    }

    /** Cron entry point: one bounded worker pass. Live sending is only wired when every gate is open. */
    public static function runWorker(): array
    {
        if(!isset($GLOBALS['wpdb']))return ['skipped'=>'no_database'];
        $db=new WpdbDb($GLOBALS['wpdb']);$config=Config::fromWordPress();$clock=new SystemClock();
        (new Migrator($db))->migrate();
        $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
        $dispatcher=null;
        if($config->liveSendAllowed()){
            $dispatcher=new Dispatcher($store,$policy,$config,$clock,new CloudSender(new CloudApi($config,new WpHttpTransport()),$config),
                new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config));
        }
        $result=(new Worker($store,self::inboundProcessor($store,$config,$policy),$dispatcher,$clock))->run();
        if(($result['inbox_failed']??0)>0||($result['errors']??[])!==[]||(($result['recovered']['ambiguous']??0)>0))do_action('bakata_bcc_worker_attention',$result);
        return $result;
    }

    public static function cronSchedules(array $schedules): array
    { $schedules[self::WORKER_INTERVAL]=['interval'=>60,'display'=>'Cada minuto (Bakatá BCC)'];return $schedules; }

    public static function exporters(array $exporters): array
    { $exporters['bakata-bcc']=['exporter_friendly_name'=>'Bakatá Conversational Commerce','callback'=>[self::class,'exportPersonalData']];return $exporters; }
    public static function erasers(array $erasers): array
    { $erasers['bakata-bcc']=['eraser_friendly_name'=>'Bakatá Conversational Commerce','callback'=>[self::class,'erasePersonalData']];return $erasers; }

    public static function exportPersonalData(string $email,int $page=1): array
    {
        if($page>1)return ['data'=>[],'done'=>true];[$store,$config]=self::services();$user=get_user_by('email',sanitize_email($email));if(!$user)return ['data'=>[],'done'=>true];
        $contacts=$store->db->all('SELECT id FROM '.$store->db->table('contacts').' WHERE wp_user_id=?',[(int)$user->ID]);$data=[];$privacy=new Privacy($store,$config);
        foreach($contacts as $row){$export=$privacy->exportContact((int)$row['id']);$values=[];foreach($export['messages']??[] as $message)$values[]=['name'=>'Mensaje '.(int)$message['id'],'value'=>sprintf('%s · %s · %s',(string)$message['direction'],(string)$message['type'],(string)($message['body']??''))];foreach($export['consents']??[] as $consent)$values[]=['name'=>'Consentimiento '.$consent['purpose'],'value'=>((int)$consent['granted']===1?'otorgado':'revocado').' · '.$consent['source']];$data[]=['group_id'=>'bakata-bcc','group_label'=>'Bakatá Conversational Commerce','item_id'=>'bcc-contact-'.(int)$row['id'],'data'=>$values];}
        return ['data'=>$data,'done'=>true];
    }

    public static function erasePersonalData(string $email,int $page=1): array
    {
        if($page>1)return ['items_removed'=>false,'items_retained'=>false,'messages'=>[],'done'=>true];[$store,$config]=self::services();$user=get_user_by('email',sanitize_email($email));if(!$user)return ['items_removed'=>false,'items_retained'=>false,'messages'=>[],'done'=>true];
        $contacts=$store->db->all('SELECT id FROM '.$store->db->table('contacts').' WHERE wp_user_id=?',[(int)$user->ID]);$removed=false;$privacy=new Privacy($store,$config);foreach($contacts as $row){$privacy->eraseContact((int)$row['id'],'wp-privacy');$removed=true;}
        return ['items_removed'=>$removed,'items_retained'=>false,'messages'=>[],'done'=>true];
    }

    public static function schedule(): void
    {
        if(!wp_next_scheduled(self::WORKER_HOOK))wp_schedule_event(time()+60,self::WORKER_INTERVAL,self::WORKER_HOOK);
        if(!wp_next_scheduled(self::RETENTION_HOOK))wp_schedule_event(time()+300,'daily',self::RETENTION_HOOK);
        if(!wp_next_scheduled(self::HEALTH_HOOK))wp_schedule_event(time()+600,'hourly',self::HEALTH_HOOK);
        if(!wp_next_scheduled(self::INTELLIGENCE_HOOK))wp_schedule_event(time()+900,'hourly',self::INTELLIGENCE_HOOK);
        if(!wp_next_scheduled(self::CONTROL_EXPORT_HOOK))wp_schedule_event(time()+1200,'hourly',self::CONTROL_EXPORT_HOOK);
    }

    public static function retention(): void
    { [$store,$config]=self::services();$before=time()-((int)$config->get('retention_days')*DAY_IN_SECONDS);$n=(new Privacy($store,$config))->purge($before);$store->audit('system','retention.purge','runtime','daily',['removed'=>$n]); }

    public static function health(): array
    {
        [$store]=self::services();$inbox=(int)($store->db->one('SELECT COUNT(*) n FROM '.$store->db->table('inbox').' WHERE status=?',['dead'])['n']??0);$failed=(int)($store->db->one('SELECT COUNT(*) n FROM '.$store->db->table('outbox').' WHERE status IN (?,?)',['failed','ambiguous'])['n']??0);$breaker=$store->counter('breaker:open')>0;
        return ['ok'=>$inbox===0&&$failed===0&&!$breaker,'dead_inbox'=>$inbox,'failed_outbox'=>$failed,'breaker_open'=>$breaker];
    }

    public static function checkHealth(): void
    { $health=self::health();if(!$health['ok'])do_action('bakata_bcc_alert',$health); }
    public static function publishIntelligence(): array
    { [$store]=self::services();return (new IntelligenceProjection(new Metrics($store)))->publish(time()-30*86400,time()+1); }

    /** No-op unless BAKATA_BCS_EXPORT_DIR is explicitly configured. */
    public static function exportControlProjection(): void
    {
        $directory=(string)(getenv('BAKATA_BCS_EXPORT_DIR')?:'');
        if($directory==='')return;
        [$store,$config]=self::services();
        $until=time();$since=$until-30*86400;
        $result=(new ControlProjection($store,$config))->exportTo($since,$until,$directory);
        $store->audit('system','control.export.'.($result['ok']?'ok':'failed'),'control',(string)$result['bytes'],['reason'=>$result['reason']]);
    }
}
