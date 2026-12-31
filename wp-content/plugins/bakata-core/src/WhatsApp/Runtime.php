<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** E-mails a team member. Only people who can already open the chats may receive a notice about one. */
final class WpWorkflowNotifier implements WorkflowNotifier
{
    public function notify(int $userId,string $subject,string $body,int $conversationId=0): bool
    {
        $user=get_userdata($userId);
        if(!$user||!user_can($user,Admin::CAP)||!is_email($user->user_email))return false;
        $link=admin_url('admin.php?page='.Admin::SLUG.($conversationId>0?'&conversation_id='.$conversationId:''));
        return (bool)wp_mail($user->user_email,$subject,$body."\n\nAbrir el chat: ".$link);
    }
}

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
        add_action('woocommerce_order_status_changed',[self::class,'orderStatusChanged'],20,4);
        add_action('woocommerce_new_order',[self::class,'shippingChanged'],20,1);add_action('woocommerce_update_order',[self::class,'shippingChanged'],20,1);Shipping::register();
        add_action('bakata_bcc_handoff',[self::class,'handoffNotice'],10,2);
        foreach(['save_post_product','woocommerce_update_product','woocommerce_new_product','woocommerce_trash_product','woocommerce_delete_product'] as $hook)add_action($hook,[WooShop::class,'forget'],10,0);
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
    public static function inboundProcessor(Store $store,Config $config,Policy $policy,?WorkflowEngine $workflows=null): InboundProcessor
    {
        $agent=new Agent(new Assistant(new WooShop(),new OrderActions(new WooOrderGateway(),$store,$config),$store,$config,FaqCatalog::fromWordPress()->entries()),$config,$store,new RuleBasedAgent());
    $mediaIngestor = new \Bakata\Core\WhatsApp\CloudMediaIngestor(
        new \Bakata\Core\WhatsApp\CloudApi($config, new \Bakata\Core\WhatsApp\WpHttpTransport()),
        new \Bakata\Core\WhatsApp\MediaProcessor($config, new \Bakata\Core\WhatsApp\DisabledMediaInterpreter())
    );
        return new InboundProcessor($store,$config,$policy,$agent,$mediaIngestor,new Satisfaction($store),$workflows??self::workflows($store,$config,$policy),self::campaigns($store,$config,$policy));
    }

    /** One e-mail when a chat starts waiting for a person. It says why, never who or what was written. The chat itself shows that it waits. */
    public static function handoffNotice(int $conversationId,string $why): void
    {
        $sent=false;
        try{$user=get_user_by('email',(string)get_option('admin_email'));$to=$user&&user_can($user,Admin::CAP)?(int)$user->ID:(int)array_key_first(AdminViews::operators());$sent=$to>0&&(new WpWorkflowNotifier())->notify($to,'Un cliente espera a una persona en WhatsApp','Motivo: '.(Assistant::REASONS[$why]??'necesita ayuda').'. El asistente ya no responde en ese chat.',$conversationId);}
        catch(\Throwable $e){error_log('Bakata WhatsApp handoff: '.get_class($e));}
        if(!$sent)try{self::services()[0]->audit('system','handoff.notice_failed','conversation',(string)$conversationId);}catch(\Throwable){}
    }

    /** The worker and what a customer's message starts share one engine, so both keep to the same turn and lease. */
    public static function worker(Store $store,Config $config,Policy $policy,Clock $clock,?Dispatcher $dispatcher=null,?WorkflowEngine $workflows=null): Worker
    {
        $workflows??=self::workflows($store,$config,$policy);
        return new Worker($store,self::inboundProcessor($store,$config,$policy,$workflows),$dispatcher,$clock,$workflows,self::campaigns($store,$config,$policy));
    }

    public static function campaigns(Store $store,Config $config,Policy $policy): Marketing
    { return new Marketing($store,$policy,$config,$store->clock,TemplateAllowlist::fromWordPress()); }

    public static function workflows(Store $store,Config $config,Policy $policy): WorkflowEngine
    { return new WorkflowEngine($store,$policy,$config,$store->clock,new WpWorkflowNotifier()); }

    /** Starts order automations for customers who already have a chat. An order change must never fail because of this. */
    public static function orderStatusChanged(mixed $orderId,mixed $from,mixed $to,mixed $order=null): void
    {
        try{
            [$store,$config]=self::services();
            if((new WorkflowStore($store))->active('trigger.order')===[])return;
            $order=is_object($order)?$order:wc_get_order((int)$orderId);
            $phone=$order?Phone::normalize((string)$order->get_billing_phone()):null;
            $contact=$phone===null?null:$store->contactByPhone($phone);
            if($contact===null)return;
            self::workflows($store,$config,new Policy($store,$config,$store->clock))->onOrder((int)$contact['id'],(int)$orderId,sanitize_key((string)$to),(int)round((float)$order->get_total()*100),Shipping::of($order));
        }catch(\Throwable){
            // Automations are optional: the store keeps working without them.
        }
    }

    /** An order was saved, by a person, by the shop or through its API: tells whoever is waiting for it if its shipment moved. */
    public static function shippingChanged(mixed $orderId): void
    {
        try{
            $order=wc_get_order((int)$orderId);if(!is_object($order)||$order->get_type()!=='shop_order')return;
            $news=Shipping::news($order);if($news===null)return;
            if($news['tell']){
                [$store,$config]=self::services();if($config->killSwitch())return; // still news when everything runs again
                $phone=Phone::normalize((string)$order->get_billing_phone());$contact=$phone===null?null:$store->contactByPhone($phone);
                if($contact!==null)self::workflows($store,$config,new Policy($store,$config,$store->clock))->onShipping((int)$contact['id'],(int)$orderId,$news,(int)round((float)$order->get_total()*100),(string)$order->get_status());
            }
            Shipping::told($order,$news);
        }catch(\Throwable $e){error_log('Bakata WhatsApp shipping: order '.(int)$orderId.' '.get_class($e));} // an order is always saved, with or without its notice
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
            $dispatcher=new Dispatcher($store,$policy,$config,$clock,new CloudSender(new CloudApi($config,new WpHttpTransport()),$config,MediaLibrary::fromWordPress($store)),
                new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config));
        }
        $result=self::worker($store,$config,$policy,$clock,$dispatcher)->run();
        if(($result['inbox_failed']??0)>0||($result['errors']??[])!==[]||(($result['recovered']['ambiguous']??0)>0))do_action('bakata_bcc_worker_attention',$result);
        return $result;
    }

    /**
     * Command-line entry point for received files: one bounded pass under its own lease, sending nothing. Store and
     * library are built once here. Without an access token files wait and no attempt is spent.
     */
    public static function runMedia(): array
    {
        if(!isset($GLOBALS['wpdb']))return ['skipped'=>'no_database'];
        $db=new WpdbDb($GLOBALS['wpdb']);$config=Config::fromWordPress();
        (new Migrator($db))->migrate();
        $store=new Store($db,new SystemClock(),$config);
        return MediaLibrary::fromWordPress($store)->run($config->hasSecret('ACCESS_TOKEN')?new CloudApi($config,new WpHttpTransport()):null);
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
    { [$store,$config]=self::services();$before=time()-((int)$config->get('retention_days')*DAY_IN_SECONDS);try{self::campaigns($store,$config,new Policy($store,$config,$store->clock))->keep($before);}catch(\Throwable $e){error_log('Bakata WhatsApp campaigns: '.get_class($e));} /* old personal data is deleted anyway */ $n=(new Privacy($store,$config))->purge($before);$store->audit('system','retention.purge','runtime','daily',['removed'=>$n]); }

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
