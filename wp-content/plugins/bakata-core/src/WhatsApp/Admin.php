<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
use Bakata\Core\Intelligence\AdminCharts;

/** WhatsApp operator page: capability and nonce checks, form handlers and routing. The HTML lives in AdminViews. */
final class Admin
{
    public const SLUG='bakata-bcc-inbox'; public const CAP='manage_woocommerce';
    private const ACTIONS=['mode','assign','close','erase','settings','faq','tag','templates','reply','resolve','sync','media'];
    private const NOTICES=[
        'campaign_created'=>['success','Borrador creado. Complétalo y mira cómo queda.'],
        'campaign_saved'=>['success','Borrador guardado.'],
        'campaign_duplicated'=>['success','Copia creada como borrador, sin fechas.'],
        'campaign_deleted'=>['success','Borrador eliminado.'],
        'campaign_confirmed'=>['success','Campaña confirmada. Sale sola y nunca hace esperar a un cliente que te escribe.'],
        'campaign_stopped'=>['success','Campaña detenida. Lo que no había salido ya no sale.'],
        'campaign_template'=>['error','Ese mensaje no se puede usar ahora.'],
        'campaign_gone'=>['error','No se hizo nada: la campaña no existe o ya no permite ese cambio.'],
        'campaign_unconfirmed'=>['error','No se envió: marca la casilla para confirmar.'],
        'campaign_changed'=>['error','No se envió: la campaña cambió mientras la leías. Revísala de nuevo.'],
        'campaign_audience'=>['warning','No se envió: el número de personas cambió mientras la leías. Revísalo y confirma de nuevo.'],
        'campaign_incomplete'=>['error','No se envió: todavía falta algo. Mira la lista en Enviar.'],
        'campaign_off'=>['warning','No se envió: el envío está apagado. La campaña queda como borrador.'],
        'reply_sent'=>['success','Respuesta en cola. Sale en cuanto pase los controles de envío.'],
        'reply_invalid'=>['error','No se envió: el mensaje está vacío, supera los 4.096 caracteres o el chat ya no existe.'],
        'reply_not_in_human_mode'=>['error','No se envió: primero toma el chat.'],
        'reply_closed'=>['error','No se envió: este chat ya está cerrado.'],
        'reply_outside_service_window'=>['error','No se envió: pasaron más de 24 h desde el último mensaje del cliente. Meta solo permite una plantilla aprobada.'],
        'reply_gone'=>['error','No se envió: el chat ya no existe.'],
        'reply_file_too_big'=>['error','No se envió: el archivo es demasiado grande. Fotos hasta 5 MB y videos hasta 16 MB.'],
        'reply_image_too_large'=>['error','No se envió: la foto pesa más de 5 MB.'],
        'reply_video_too_large'=>['error','No se envió: el video pesa más de 16 MB.'],
        'reply_unsupported_type'=>['error','No se envió: ese archivo no sirve. Solo se aceptan fotos JPG o PNG y videos MP4; los MOV y las fotos HEIC del iPhone no.'],
        'reply_damaged_file'=>['error','No se envió: el archivo está incompleto o dañado. Vuelve a guardarlo o elige otro.'],
        'reply_empty_file'=>['error','No se envió: el archivo está vacío. Elige otro.'],
        'reply_caption_too_long'=>['error','No se envió: el texto que acompaña el archivo supera los 1.024 caracteres.'],
        'reply_caption_invalid'=>['error','No se envió: el texto que acompaña el archivo tiene caracteres que no se pueden leer. Escríbelo de nuevo.'],
        'reply_upload_partial'=>['error','No se envió: el archivo llegó incompleto. Revisa tu conexión e inténtalo de nuevo.'],
        'reply_upload_failed'=>['error','No se envió: el servidor no pudo recibir el archivo. Inténtalo de nuevo.'],
        'reply_no_space'=>['error','No se envió: no hay espacio para guardar el archivo. Avisa a quien administra la tienda.'],
        'reply_storage_failed'=>['error','No se envió: el servidor no pudo guardar el archivo. Inténtalo de nuevo y, si sigue igual, avisa a quien administra la tienda.'],
        'taken'=>['success','El chat quedó a tu cargo. La IA ya no responde aquí.'],
        'released'=>['success','La IA vuelve a atender este chat.'],
        'released_drafts'=>['success','El chat pasó a la IA, que solo prepara borradores: nadie le responde al cliente hasta que alguien lo tome.'],
        'paused'=>['success','Chat pausado. Ni la IA ni las respuestas automáticas intervienen.'],
        'closed'=>['success','Chat cerrado. Si el cliente vuelve a escribir, se abre uno nuevo.'],
        'assigned'=>['success','Responsable actualizado.'],
        'assign_invalid'=>['error','No se asignó: esa persona ya no puede atender chats. Todo sigue como estaba.'],
        'tagged'=>['success','Etiquetas actualizadas.'],
        'tag_invalid'=>['error','Escribe una etiqueta con letras o números.'],
        'resolved'=>['success','Listo, el envío quedó resuelto.'],
        'resolve_failed'=>['error','Ese envío ya se había resuelto.'],
        'templates_synced'=>['success','Plantillas actualizadas desde Meta.'],
        'sync_kill_switch'=>['error','El interruptor de emergencia está activo: no se consultó a Meta.'],
        'sync_failed'=>['error','No se pudieron traer las plantillas. Revisa los datos de Meta en Ajustes y el token en el servidor.'],
        'templates_saved'=>['success','Plantillas permitidas guardadas.'],
        'templates_none'=>['error','No se guardó: marca al menos una plantilla o elige «Todas las aprobadas».'],
        'faq_saved'=>['success','Respuestas guardadas.'],
        'faq_partial'=>['warning','Se guardó lo que estaba completo. Quedaron por fuera las filas sin palabras o sin respuesta.'],
        'settings_saved'=>['success','Ajustes guardados.'],
        'erased'=>['success','Se borraron los datos del cliente.'],
        'erase_unconfirmed'=>['error','No se borró nada: falta confirmar que no se puede recuperar.'],
        'workflow_deleted'=>['success','Automatización eliminada.'],
        'workflow_activated'=>['success','Automatización activa. Empieza a trabajar desde ahora.'],
        'workflow_paused'=>['success','Automatización en pausa. Se cancelaron sus ejecuciones pendientes.'],
        'workflow_duplicated'=>['success','Copia creada. Está en pausa hasta que la actives.'],
        'workflow_incomplete'=>['error','Todavía no se puede activar: falta información.'],
        'workflow_conflict'=>['error','No se activó: otra persona cambió esta automatización. Revísala y actívala desde aquí.'],
        'workflow_gone'=>['error','Esa automatización ya no existe.'],
    ];

    public static function register(): void
    {
        add_action('admin_menu',[self::class,'menu']);
        add_action('admin_enqueue_scripts',[self::class,'assets']);
        foreach(self::ACTIONS as $action)add_action('admin_post_bakata_bcc_'.$action,[self::class,$action]);
        add_action('wp_ajax_bakata_bcc_live',[self::class,'live']);
        add_action('wp_ajax_bakata_bcc_read',[self::class,'read']);
        WorkflowAdmin::register();CampaignAdmin::register();
    }

    public static function menu(): void { add_submenu_page('bakata-intelligence','WhatsApp','WhatsApp',self::CAP,self::SLUG,[self::class,'render']); }

    /** Only on this page, after the shared Intelligence sheet. */
    public static function assets(): void
    {
        $page=isset($_GET['page'])&&is_string($_GET['page'])?sanitize_key(wp_unslash($_GET['page'])):'';
        if($page!==self::SLUG||!current_user_can(self::CAP))return;
        $root=dirname(__DIR__,2);$files=['whatsapp-admin'];
        if(self::view()==='automatizaciones')$files[]='whatsapp-workflows';
        if(self::view()==='campanas'){$files[]='whatsapp-campaigns';wp_enqueue_media();}
        foreach($files as $file){
            foreach(['css','js'] as $type){
                $path=$root.'/assets/'.$file.'.'.$type;if(!is_file($path))continue;
                $url=plugins_url('assets/'.$file.'.'.$type,$root.'/bakata-core.php');$version=(string)(filemtime($path)?:'1');
                if($type==='css')wp_enqueue_style('bakata-'.$file,$url,$file==='whatsapp-admin'?['bakata-intelligence-admin']:['bakata-whatsapp-admin'],$version);
                else wp_enqueue_script('bakata-'.$file,$url,[],$version,true);
            }
        }
    }

    public static function guard(): void { if(!current_user_can(self::CAP))wp_die('Acceso no autorizado.','',['response'=>403]); }
    public static function store(): Store { $db=new WpdbDb($GLOBALS['wpdb']);$config=Config::fromWordPress();(new Migrator($db))->migrate();return new Store($db,new SystemClock(),$config); }
    public static function actor(): string { return 'wp:'.get_current_user_id(); }

    private static function begin(string $action): void { self::guard();check_admin_referer('bcc_'.$action); }
    private static function post(string $key): string { return isset($_POST[$key])&&is_string($_POST[$key])?(string)wp_unslash($_POST[$key]):''; }

    /** Returns to where the operator was, keeping the list filters. The notice is a fixed code, never free text. */
    public static function back(string $code,array $args=[]): never
    {
        parse_str(self::post('wa_filters'),$query);
        wp_safe_redirect(AdminViews::url($args+self::filters($query)+['bcc_notice'=>$code]));
        exit;
    }

    /** Flash notice, only for the given fixed codes; an unknown code prints nothing. */
    public static function notice(array $accept): string
    {
        $code=isset($_GET['bcc_notice'])&&is_string($_GET['bcc_notice'])?sanitize_key($_GET['bcc_notice']):'';
        if($code===''||!in_array($code,$accept,true)||!isset(self::NOTICES[$code]))return '';
        [$tone,$text]=self::NOTICES[$code];
        // When the server takes less than WhatsApp does, that is the limit the operator ran into.
        if($code==='reply_file_too_big'&&($limit=self::serverLimit())>0)$text='No se envió: el archivo supera lo que el servidor acepta hoy ('.self::megabytes($limit).').';
        return '<div class="notice notice-'.esc_attr($tone).' inline" role="'.($tone==='success'?'status':'alert').'" data-wa-notice="'.esc_attr($code).'"><p>'.esc_html($text).'</p></div>';
    }

    /** The most this server takes in one upload, only when it is less than the biggest file that can be sent; otherwise 0. */
    public static function serverLimit(): int
    {
        $limit=function_exists('wp_max_upload_size')?(int)wp_max_upload_size():0;
        return $limit<Operator::MAX_VIDEO?max(0,$limit):0;
    }

    public static function megabytes(int $bytes): string { return str_replace('.',',',(string)(intdiv($bytes*10,1048576)/10)).' MB'; }

    /** @return array{segment:string,status:string,mode:string,tag:string,q:string,n:int,desde:string} */
    public static function filters(array $source): array
    {
        $text=static fn(string $key):string=>isset($source[$key])&&is_string($source[$key])?$source[$key]:'';$one=static fn(string $key,array $allowed):string=>in_array($text($key),$allowed,true)?$text($key):'';
        return ['segment'=>$one('segment',Inbox::SEGMENTS),'status'=>$one('status',['open','closed']),'mode'=>$one('mode',['ai','human','paused']),
            'tag'=>Tags::normalize($text('tag'))[0]??'','q'=>mb_substr(trim(sanitize_text_field(wp_unslash($text('q')))),0,80),'n'=>max(0,min(Inbox::LONGEST,(int)$text('n'))),
            'desde'=>preg_match('/\A\d{1,12}-\d{1,12}\z/',$text('desde'))===1?$text('desde'):''];
    }

    private static function view(): string
    { $view=isset($_GET['view'])&&is_string($_GET['view'])?sanitize_key($_GET['view']):'';return isset(AdminViews::TABS[$view])?$view:'bandeja'; }

    // ---------------------------------------------------------------- Chat actions

    public static function mode(): void
    {
        self::begin('mode');$id=absint(self::post('conversation_id'));$mode=sanitize_key(self::post('mode'));$store=self::store();$conversation=$store->conversationById($id);
        if($conversation===null||!in_array($mode,['ai','human','paused'],true))self::back('');
        // Taking a chat assigns it to who takes it; the AI has no owner; a pause keeps the current one.
        $store->setMode($id,$mode,match($mode){'human'=>get_current_user_id(),'ai'=>null,'paused'=>$conversation['assigned_to']===null?null:(int)$conversation['assigned_to']},self::actor());
        self::back(['human'=>'taken','ai'=>self::aiAnswers($store->config)?'released':'released_drafts','paused'=>'paused'][$mode],['conversation_id'=>$id]);
    }

    /** Whether the AI really answers customers. Otherwise it only prepares drafts, and the panel must say so. */
    public static function aiAnswers(Config $config): bool { return $config->get('auto_reply')===true&&$config->liveSendAllowed(); }

    public static function assign(): void
    {
        self::begin('assign');$id=absint(self::post('conversation_id'));$assignee=absint(self::post('assigned_to'));$store=self::store();
        $valid=$assignee===0||(($operator=get_user_by('id',$assignee)) instanceof \WP_User&&user_can($operator,self::CAP));
        $done=$valid&&$store->conversationById($id)!==null;
        if($done)$store->setMode($id,'human',$assignee?:null,self::actor());
        self::back($done?'assigned':'assign_invalid',['conversation_id'=>$id]);
    }

    public static function close(): void
    {
        self::begin('close');$id=absint(self::post('conversation_id'));$store=self::store();
        if($store->conversationById($id)!==null)$store->closeConversation($id,self::actor());
        self::back('closed',['conversation_id'=>$id]);
    }

    /** A text reply, or a photo or video with the text as its caption. */
    public static function reply(): void
    {
        self::begin('reply');
        // A body over post_max_size arrives empty. The form's address still carries the action, the nonce and the chat.
        if(($_SERVER['REQUEST_METHOD']??'')==='POST'&&$_POST===[]&&$_FILES===[]&&(int)($_SERVER['CONTENT_LENGTH']??0)>0)
            self::back('reply_file_too_big',['conversation_id'=>isset($_GET['conversation_id'])&&is_string($_GET['conversation_id'])?absint($_GET['conversation_id']):0]);
        $id=absint(self::post('conversation_id'));$store=self::store();$code='reply_sent';$media=false;
        try{
            $file=self::attachment();$media=$file!==null;$submission=sanitize_key(self::post('submission_id'));
            if($media)Operator::sendMedia($store,$id,$file,self::post('body'),self::actor(),$submission,MediaLibrary::fromWordPress($store));
            else Operator::reply($store,$id,self::post('body'),self::actor(),$submission);
            // Only up to what was on screen: a message that arrived while writing has not been read.
            if(($seen=absint(self::post('last_seen')))>0)(new Inbox($store))->markRead($id,$seen);
        }
        catch(\DomainException $e){$code='reply_'.$e->getMessage();}
        catch(\InvalidArgumentException $e){$code=!$media?'reply_invalid':match($e->getMessage()){'conversation_not_found','contact_not_found'=>'reply_gone','invalid_text'=>'reply_caption_invalid',default=>'reply_'.$e->getMessage()};}
        self::back(isset(self::NOTICES[$code])?$code:'reply_invalid',['conversation_id'=>$id]);
    }

    /**
     * The bytes of the attached file, or null when none was chosen. Only a file PHP itself received is read.
     *
     * @throws \DomainException file_too_big, upload_partial or upload_failed
     */
    private static function attachment(): ?string
    {
        $file=$_FILES['attachment']??null;
        if($file===null)return null;
        $error=is_array($file)&&is_int($file['error']??null)?$file['error']:-1;
        if($error===UPLOAD_ERR_NO_FILE)return null;
        if($error===UPLOAD_ERR_INI_SIZE||$error===UPLOAD_ERR_FORM_SIZE)throw new \DomainException('file_too_big');
        if($error===UPLOAD_ERR_PARTIAL)throw new \DomainException('upload_partial');
        $path=$error===UPLOAD_ERR_OK&&is_string($file['tmp_name']??null)?$file['tmp_name']:'';
        if($path===''||!is_uploaded_file($path))throw new \DomainException('upload_failed');
        if((int)filesize($path)>Operator::MAX_VIDEO)throw new \DomainException('file_too_big'); // never read more than can be sent
        $bytes=file_get_contents($path);
        if($bytes===false)throw new \DomainException('upload_failed');
        return $bytes;
    }

    public static function tag(): void
    {
        self::begin('tag');$store=self::store();$contactId=absint(self::post('contact_id'));$chat=['conversation_id'=>absint(self::post('conversation_id'))];
        $tag=Tags::normalize(self::post('tag'))[0]??'';$operation=self::post('operation')==='remove'?'remove':'add';$contact=$contactId>0?$store->contactById($contactId):null;
        if($contact===null||$tag==='')self::back('tag_invalid',$chat);
        $before=Tags::normalize((string)($contact['tags']??''));$tags=$operation==='remove'?Tags::remove($before,$tag):Tags::add($before,$tag);
        if($tags!==$before){
            $store->db->update('contacts',['tags'=>implode(',',$tags),'updated_at'=>time()],['id'=>$contactId]);
            $store->audit(self::actor(),'contact.tag.'.$operation,'contact',(string)$contactId,['tag'=>$tag]);
            if($operation==='add')Runtime::workflows($store,$store->config,new Policy($store,$store->config,$store->clock))->onTag($contactId,$tag);
        }
        self::back('tagged',$chat);
    }

    public static function resolve(): void
    {
        self::begin('resolve');
        try{$ok=Operator::resolveAmbiguous(self::store(),absint(self::post('outbox_id')),sanitize_key(self::post('resolution')),self::actor());}
        catch(\InvalidArgumentException){$ok=false;}
        self::back($ok?'resolved':'resolve_failed',['view'=>'estado']);
    }

    public static function erase(): void
    {
        self::begin('erase');$id=absint(self::post('contact_id'));
        if(self::post('confirm_erase')!=='1')self::back('erase_unconfirmed',['view'=>'ajustes']);
        if($id>0)(new Privacy(self::store(),Config::fromWordPress()))->eraseContact($id,self::actor());
        self::back('erased',['view'=>'ajustes']);
    }

    // ---------------------------------------------------------------- Received files

    /** Serves one stored file to someone who can open the panel. The request names a local message, nothing of Meta's. */
    public static function media(): void
    {
        self::begin('media');$id=isset($_GET['id'])&&is_string($_GET['id'])&&preg_match('/\A[1-9][0-9]{0,17}\z/D',$_GET['id'])===1?(int)$_GET['id']:0; // never cast into an id
        $file=$id===0?null:MediaLibrary::fromWordPress(self::store())->response($id,isset($_SERVER['HTTP_RANGE'])&&is_string($_SERVER['HTTP_RANGE'])?$_SERVER['HTTP_RANGE']:'');
        if($file===null)wp_die('El archivo no está disponible.','',['response'=>404]);
        while(ob_get_level()>0)ob_end_clean(); // nothing may be added around the bytes
        self::stream($file);
        exit;
    }

    /** @param array{status:int,headers:array<string,string>,path:string,offset:int,length:int} $file */
    public static function stream(array $file): void
    {
        if(!headers_sent()){http_response_code($file['status']);foreach($file['headers'] as $name=>$value)header($name.': '.$value);}
        $handle=$file['length']>0?fopen($file['path'],'rb'):false;
        if($handle===false)return;
        fseek($handle,$file['offset']);
        for($left=$file['length'];$left>0&&!feof($handle);$left-=strlen($chunk)){$chunk=(string)fread($handle,min(65536,$left));echo $chunk;}
        fclose($handle);
    }

    // ---------------------------------------------------------------- Configuration

    public static function sync(): void
    {
        self::begin('sync');
        try{
            $config=Config::fromWordPress();$api=new CloudApi($config,new WpHttpTransport());(new TemplateCatalog(self::store(),$config))->sync($api);$code='templates_synced';
            try{AccountLimit::save($api->messagingLimit());}catch(\Throwable){} // campaigns go on with the last known limit
        }
        catch(\DomainException){$code='sync_kill_switch';}
        catch(\Throwable){$code='sync_failed';}
        self::back($code,['view'=>'plantillas']);
    }

    /** Only the submitted fields change; everything else keeps its value. */
    public static function settings(): void
    {
        self::begin('settings');$input=[];
        foreach(['marketing_per_contact_days','retention_days','phone_number_id','waba_id','faq_auto_handoff_after'] as $key)if(isset($_POST[$key]))$input[$key]=in_array($key,['phone_number_id','waba_id'],true)?preg_replace('/\D/','',self::post($key)):absint(self::post($key));
        foreach(['tone','attention_window','attention_start','attention_end','attention_saturday_start','attention_saturday_end'] as $key)if(isset($_POST[$key]))$input[$key]=sanitize_text_field(self::post($key));
        foreach(['seller_name','seller_nit','seller_contact'] as $key)if(isset($_POST[$key]))$input[$key]=sanitize_text_field(self::post($key));
        foreach(['policy_shipping','policy_payment','policy_returns'] as $key)if(isset($_POST[$key]))$input[$key]=sanitize_textarea_field(self::post($key));
        if(isset($_POST['ask_permission']))$input['ask_permission']=self::post('ask_permission')==='1';
        // The amount is shown in whole pesos: if it was not changed, what was stored stays exactly as it was. Empty always means none.
        $pesos=absint(self::post('monthly_budget_cop'));
        if(isset($_POST['monthly_budget_cop'])&&($pesos===0||$pesos!==intdiv((int)Config::fromWordPress()->get('monthly_budget_minor'),100)))$input['monthly_budget_minor']=$pesos*100;
        update_option(Config::OPTION,Config::sanitize(['settings_version'=>Config::SETTINGS_VERSION]+$input+Config::fromWordPress()->all()),false);
        self::back('settings_saved',['view'=>'ajustes']);
    }

    public static function faq(): void
    {
        self::begin('faq');$entries=[];$used=[];$skipped=0;
        foreach(array_slice(isset($_POST['faq_rows'])&&is_array($_POST['faq_rows'])?wp_unslash($_POST['faq_rows']):[],0,200) as $row){
            if(!is_array($row))continue;
            $keywords=array_values(array_filter(array_map('trim',explode(',',is_string($row['keywords']??null)?$row['keywords']:'')),static fn(string $k):bool=>$k!==''));$answer=trim(is_string($row['answer']??null)?$row['answer']:'');
            if($keywords===[]&&$answer==='')continue;
            if($keywords===[]||$answer===''){$skipped++;continue;}
            $id=sanitize_key(is_string($row['id']??null)?$row['id']:'')?:(sanitize_key(sanitize_title($keywords[0]))?:'respuesta');
            for($base=$id,$n=2;isset($used[$id]);$n++)$id=$base.'-'.$n;
            $used[$id]=true;$entries[]=['id'=>$id,'keywords'=>$keywords,'answer'=>$answer];
        }
        $catalog=new FaqCatalog($entries);$skipped+=count($entries)-count($catalog->entries());$catalog->save();
        self::back($skipped>0?'faq_partial':'faq_saved',['view'=>'respuestas']);
    }

    public static function templates(): void
    {
        self::begin('templates');$allowed=isset($_POST['allowed'])&&is_array($_POST['allowed'])?array_filter(wp_unslash($_POST['allowed']),'is_string'):[];$list=new TemplateAllowlist($allowed);
        if(self::post('templates_mode')==='all')(new TemplateAllowlist())->save();
        elseif($list->entries()===[])self::back('templates_none',['view'=>'plantillas']); // an empty list would mean "all of them"
        else $list->save();
        self::back('templates_saved',['view'=>'plantillas']);
    }

    // ---------------------------------------------------------------- Live updates (same capability, own nonce, no provider call)

    public static function beginAjax(string $nonce='bcc_live'): void
    { self::guard();if(!check_ajax_referer($nonce,'nonce',false))wp_send_json_error(['code'=>'expired'],403); }

    /** Sends only what changed since the signatures the browser already has. */
    public static function live(): void
    {
        self::beginAjax();$store=self::store();$config=$store->config;parse_str(self::post('query'),$query);$filters=self::filters($query);$chatId=absint(self::post('chat'));$user=get_current_user_id();
        $inbox=new Inbox($store);$p=Presenter::fromConfig($config,$store->clock->now());$counts=$inbox->counts($user);$data=['counts'=>$counts];
        $rows=AdminViews::rows($inbox->rows($filters,$user,$filters['n']?:Inbox::PAGE,$filters['desde']?:null),$filters,$chatId,$p,AdminViews::operators(),$counts['all']>0);
        if(md5($rows)!==self::post('rows_sig'))$data+=['rows'=>$rows,'rowsSig'=>md5($rows)];
        if($chatId>0){
            $conversation=$store->conversationById($chatId);$contact=$conversation===null?null:$store->contactById((int)$conversation['contact_id']);
            if($contact===null)$data['gone']=true;
            else{
                $thread=$inbox->thread($chatId);$html=AdminViews::messages($thread,$p,$config->liveSendAllowed(),$chatId,$filters);$window=$p->window((int)$contact['last_inbound_at']?:null);$ids=array_column($thread['messages'],'id');
                $data+=['mode'=>$conversation['mode'],'open'=>$conversation['status']==='open','unread'=>(int)$conversation['unread'],'last'=>(int)($ids===[]?0:max($ids)),'window'=>['open'=>$window['open'],'tone'=>$window['tone'],'text'=>$window['text']]];
                if(md5($html)!==self::post('thread_sig'))$data+=['thread'=>$html,'threadSig'=>md5($html)];
            }
        }
        wp_send_json_success($data);
    }

    public static function read(): void
    {
        self::beginAjax();$store=self::store();$chatId=absint(self::post('chat'));
        if($chatId>0)(new Inbox($store))->markRead($chatId,absint(self::post('last')));
        wp_send_json_success(['counts'=>(new Inbox($store))->counts(get_current_user_id())]);
    }

    // ---------------------------------------------------------------- Page

    /** Display state is not a claim that the AI runtime or live delivery is enabled. */
    public static function modePresentation(string $mode): array
    {
        return match($mode) {
            'ai'=>['label'=>'IA','tone'=>'primary','description'=>'Lo atiende la IA, según las políticas y los controles de envío.'],
            'human'=>['label'=>'Humano','tone'=>'accent','description'=>'Lo atiende una persona; la IA no responde.'],
            'paused'=>['label'=>'Pausada','tone'=>'warning','description'=>'Chat pausado: nadie responde.'],
            default=>['label'=>'Desconocido','tone'=>'muted','description'=>'Estado no reconocido; requiere revisión.'],
        };
    }

    public static function render(): void
    {
        self::guard();$view=self::view();$chatId=isset($_GET['conversation_id'])&&is_string($_GET['conversation_id'])?absint($_GET['conversation_id']):0;
        try{
            $store=self::store();$config=$store->config;$health=Runtime::health();$waiting=(new Inbox($store))->counts(get_current_user_id())['waiting'];
            $issues=count($store->ambiguousOutbox(200))+(int)$health['dead_inbox']+($health['breaker_open']?1:0);
            $live=$config->liveSendAllowed();$filters=self::filters($_GET);$before=isset($_GET['before'])&&is_string($_GET['before'])?absint($_GET['before']):0;
            $body=match($view){
                'automatizaciones'=>WorkflowAdmin::view($store,$config),'campanas'=>CampaignAdmin::view($store,$config),'respuestas'=>AdminViews::faq(),'plantillas'=>AdminViews::templates($store,$config),
                'estado'=>AdminViews::status($store,$config,$health),'ajustes'=>AdminViews::settings($config),
                default=>AdminViews::inbox($store,$config,$filters,$chatId,get_current_user_id(),$before>0?$before:null),
            };
            $status='<a class="bk-wa-live is-'.($live?'on':'off').'" href="'.esc_url(AdminViews::url(['view'=>'estado'])).'">'.($live?'Envío real encendido':'Envío real apagado').'</a>';
        }catch(\Throwable $e){
            error_log('Bakata WhatsApp admin: '.get_class($e));
            $waiting=$issues=0;$status='';$body='<section class="bk-card" role="alert"><h2>No se pudieron cargar los chats</h2><p>La base de datos no respondió. No se perdió ningún mensaje. Recarga la página en un momento.</p></section>';
        }
        echo '<div class="wrap bk-intel bk-bcc-app is-'.esc_attr($view).($view==='bandeja'&&$chatId>0?' has-chat':'').($view==='automatizaciones'&&WorkflowAdmin::editing()&&str_contains($body,'data-wf ')?' has-editor':'').'" data-wa-app>'.AdminViews::sprite()
            .AdminCharts::header('WhatsApp','Atiende a tus clientes, supervisa la IA y automatiza lo repetitivo.',$status).AdminViews::tabs($view,['bandeja'=>$waiting,'estado'=>$issues]).$body.'</div>';
    }
}
