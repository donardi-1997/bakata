<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
use Bakata\Core\Intelligence\AdminCharts;

final class Admin
{
    public const SLUG='bakata-bcc-inbox'; public const CAP='manage_woocommerce';
    public static function register(): void
    { add_action('admin_menu',[self::class,'menu']);foreach(['mode','assign','erase','settings','faq','tag','templates','reply','resolve','sync'] as $action)add_action('admin_post_bakata_bcc_'.$action,[self::class,$action]); }
    public static function menu(): void { add_submenu_page('bakata-intelligence','BCC WhatsApp','BCC WhatsApp',self::CAP,self::SLUG,[self::class,'render']); }
    private static function guard(): void { if(!current_user_can(self::CAP))wp_die('Acceso no autorizado.','',['response'=>403]); }
    private static function store(): Store { $db=new WpdbDb($GLOBALS['wpdb']);$cfg=Config::fromWordPress();(new Migrator($db))->migrate();return new Store($db,new SystemClock(),$cfg); }
    private static function redirect(int $conversationId=0): never { $url=admin_url('admin.php?page='.self::SLUG.($conversationId?'&conversation_id='.$conversationId:''));wp_safe_redirect($url);exit; }
    public static function mode(): void { self::guard();check_admin_referer('bcc_mode');$id=absint($_POST['conversation_id']??0);$mode=sanitize_key($_POST['mode']??'');if($id&&in_array($mode,['ai','human','paused'],true))self::store()->setMode($id,$mode,get_current_user_id(),'wp:'.get_current_user_id());self::redirect($id); }
    public static function assign(): void { self::guard();check_admin_referer('bcc_assign');$id=absint($_POST['conversation_id']??0);$assignee=absint($_POST['assigned_to']??0);$valid=$assignee===0||(($operator=get_user_by('id',$assignee)) instanceof \WP_User&&user_can($operator,self::CAP));if($id&&$valid)self::store()->setMode($id,'human',$assignee?:null,'wp:'.get_current_user_id());self::redirect($id); }
    private const NOTICES=[
        'reply_sent'=>['success','Respuesta encolada: sale cuando pasen todos los controles de envío.'],
        'reply_invalid'=>['error','La respuesta está vacía, es demasiado larga o la conversación no existe.'],
        'reply_not_in_human_mode'=>['error','Pasá la conversación a modo humano antes de responder.'],
        'reply_outside_service_window'=>['error','Pasaron más de 24 h desde el último mensaje del cliente: Meta solo permite una plantilla aprobada.'],
        'resolved'=>['success','Envío ambiguo resuelto.'],
        'resolve_failed'=>['error','Ese envío ya no estaba ambiguo o la resolución no es válida.'],
        'templates_synced'=>['success','Plantillas sincronizadas desde Meta.'],
        'sync_kill_switch'=>['error','El interruptor de emergencia está activo: no se consultó a Meta.'],
        'sync_failed'=>['error','No se pudieron sincronizar las plantillas: revisá WABA id, token y el interruptor de emergencia.'],
    ];
    /** Renders a flash notice only when its code is one of the given fixed keys; the code is never echoed. */
    private static function notice(array $accept): void
    {
        $code=isset($_GET['bcc_notice'])&&is_string($_GET['bcc_notice'])?sanitize_key($_GET['bcc_notice']):'';
        if($code===''||!in_array($code,$accept,true)||!isset(self::NOTICES[$code]))return;
        echo '<div class="notice notice-'.esc_attr(self::NOTICES[$code][0]).' inline" role="status"><p>'.esc_html(self::NOTICES[$code][1]).'</p></div>';
    }
    private static function back(string $code,int $conversationId=0): never
    {
        wp_safe_redirect(admin_url('admin.php?page='.self::SLUG.($conversationId?'&conversation_id='.$conversationId:'').'&bcc_notice='.$code));exit;
    }
    public static function reply(): void
    {
        self::guard();check_admin_referer('bcc_reply');$id=absint($_POST['conversation_id']??0);$code='reply_sent';
        try{Operator::reply(self::store(),$id,(string)wp_unslash($_POST['body']??''),'wp:'.get_current_user_id(),sanitize_key((string)($_POST['submission_id']??'')));}
        catch(\DomainException $e){$code='reply_'.$e->getMessage();}
        catch(\InvalidArgumentException $e){$code='reply_invalid';}
        self::back(isset(self::NOTICES[$code])?$code:'reply_invalid',$id);
    }
    public static function resolve(): void
    {
        self::guard();check_admin_referer('bcc_resolve');
        try{$ok=Operator::resolveAmbiguous(self::store(),absint($_POST['outbox_id']??0),sanitize_key((string)($_POST['resolution']??'')),'wp:'.get_current_user_id());}
        catch(\InvalidArgumentException $e){$ok=false;}
        self::back($ok?'resolved':'resolve_failed');
    }
    public static function sync(): void
    {
        self::guard();check_admin_referer('bcc_sync');
        try{$config=Config::fromWordPress();$store=self::store();(new TemplateCatalog($store,$config))->sync(new CloudApi($config,new WpHttpTransport()));$code='templates_synced';}
        catch(\DomainException $e){$code='sync_kill_switch';}
        catch(\Throwable $e){$code='sync_failed';}
        self::back($code);
    }
    public static function erase(): void { self::guard();check_admin_referer('bcc_erase');$id=absint($_POST['contact_id']??0);if($id)(new Privacy(self::store(),Config::fromWordPress()))->eraseContact($id,'wp:'.get_current_user_id());self::redirect(); }
    public static function settings(): void
    {
        self::guard();check_admin_referer('bcc_settings');$input=[];
        foreach(['daily_message_cap','marketing_per_contact_days','retention_days','monthly_budget_minor','phone_number_id','waba_id','faq_auto_handoff_after'] as $key)$input[$key]=absint($_POST[$key]??Config::DEFAULTS[$key]);
        foreach(['tone','attention_window','attention_start','attention_end','attention_saturday_start','attention_saturday_end'] as $key)$input[$key]=sanitize_text_field(wp_unslash((string)($_POST[$key]??Config::DEFAULTS[$key])));
        $current=get_option(Config::OPTION,[]);update_option(Config::OPTION,Config::sanitize(array_merge(is_array($current)?$current:[],$input)),false);self::redirect();
    }
    public static function faq(): void
    {
        self::guard();check_admin_referer('bcc_faq');
        $parsed=FaqCatalog::parseLines((string)wp_unslash($_POST['faq']??''));
        (new FaqCatalog($parsed['entries']))->save();
        $url=admin_url('admin.php?page='.self::SLUG.'&faq_saved=1'.($parsed['errors']!==[]?'&faq_errors='.count($parsed['errors']):''));
        wp_safe_redirect($url);exit;
    }
    public static function templates(): void
    {
        self::guard();check_admin_referer('bcc_templates');
        $lines=preg_split('/\R/u',(string)wp_unslash($_POST['templates']??''))?:[];
        (new TemplateAllowlist($lines))->save();
        wp_safe_redirect(admin_url('admin.php?page='.self::SLUG.'&templates_saved=1'));exit;
    }

    public static function tag(): void
    {
        self::guard();check_admin_referer('bcc_tag');
        $contactId=absint($_POST['contact_id']??0);
        $tag=Tags::normalize((string)($_POST['tag']??''))[0]??'';
        $operation=($_POST['operation']??'add')==='remove'?'remove':'add';
        if($contactId>0&&$tag!==''){
            $store=self::store();$contact=$store->contactById($contactId);
            if($contact!==null){
                $tags=Tags::normalize((string)($contact['tags']??''));
                $tags=$operation==='remove'?Tags::remove($tags,$tag):Tags::add($tags,$tag);
                $store->db->update('contacts',['tags'=>implode(',',$tags),'updated_at'=>time()],['id'=>$contactId]);
                $store->audit('wp:'.get_current_user_id(),'contact.tag.'.$operation,'contact',(string)$contactId,['tag'=>$tag]);
            }
        }
        self::redirect();
    }

    /** Guided WhatsApp connection checklist; names, counts and URLs only. */
    private static function renderOnboarding(Config $config): void
    {
        $webhook=function_exists('rest_url')?rest_url('bakata-bcc/v1/webhook'):'';
        $report=(new MetaOnboarding($config,$webhook))->report();
        echo '<section class="bk-card" id="bk-bcc-onboarding"><h2>Conexión con WhatsApp <span class="bk-count">'.(int)$report['completed'].'/'.(int)$report['total'].'</span></h2>'
            .'<p class="bk-muted">Pasos guiados para el sandbox. Los pasos manuales requieren acción en Meta; ningún valor secreto se muestra aquí.</p><ol class="bk-bcc-onboarding">';
        foreach($report['steps'] as $step){
            echo '<li><strong>'.esc_html($step['title']).'</strong> '
                .AdminCharts::badge($step['done']?'Hecho':($step['manual']?'Manual':'Pendiente'),$step['done']?'success':($step['manual']?'muted':'warning'))
                .'<p>'.esc_html($step['detail']).'</p></li>';
        }
        echo '</ol></section>';
    }

    /** Operator-maintained FAQ text. It never enables sending or AI by itself. */
    private static function renderFaq(): void
    {
        $catalog=FaqCatalog::fromWordPress();
        $saved=isset($_GET['faq_saved']);
        $errors=isset($_GET['faq_errors'])?absint($_GET['faq_errors']):0;
        echo '<section class="bk-card"><h2>Respuestas frecuentes</h2>';
        if($saved)echo '<p role="status">'.esc_html($errors>0?'Guardado con correcciones: '.$errors.' línea(s) inválidas fueron descartadas.':'Respuestas guardadas.').'</p>';
        echo '<p class="bk-muted">Una por línea: <code>id | palabra1, palabra2 | respuesta</code>. Solo se responde el texto configurado; sin coincidencia se escala al operador. Máximo '.FaqCatalog::MAX_ENTRIES.' respuestas y 1.000 caracteres por respuesta.</p>';
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_faq','_wpnonce',true,false)
            .'<input type="hidden" name="action" value="bakata_bcc_faq"/>'
            .'<textarea name="faq" rows="8" class="large-text code" aria-label="Respuestas frecuentes">'.esc_textarea(implode("\n",$catalog->lines())).'</textarea>'
            .get_submit_button('Guardar respuestas','secondary','',false).'</form>';
        echo '<p class="description">Esta configuración no habilita envíos ni IA; los borradores siguen requiriendo revisión.</p></section>';
    }

    /** Read-only template inventory plus the optional usage allowlist. */
    private static function renderTemplates(): void
    {
        $store=self::store();
        $allowlist=TemplateAllowlist::fromWordPress();
        $rows=$store->db->all('SELECT name,language,category,status,purpose,quality FROM '.$store->db->table('templates')
            .' ORDER BY status,name LIMIT 100');
        echo '<section class="bk-card" id="bk-bcc-templates"><h2>Plantillas</h2>';
        self::notice(['templates_synced','sync_failed','sync_kill_switch']);
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_sync','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_sync"/><button type="submit" class="button">Sincronizar con Meta</button> <span class="description">Lee el inventario y el estado de aprobación; no envía mensajes.</span></form>';
        if(isset($_GET['templates_saved']))echo '<p role="status">Allowlist guardada.</p>';
        echo '<p class="bk-muted">Inventario sincronizado desde Meta (solo lectura). La allowlist restringe qué plantillas pueden encolarse; vacía = sin restricción adicional. Desde aquí nunca se envían mensajes.</p>';
        echo '<table class="widefat striped"><thead><tr><th>Nombre</th><th>Idioma</th><th>Categoría</th><th>Estado</th><th>Propósito</th><th>Calidad</th></tr></thead><tbody>';
        if($rows===[])echo '<tr><td colspan="6">Sin plantillas sincronizadas.</td></tr>';
        foreach($rows as $row)echo '<tr><td>'.esc_html((string)$row['name']).'</td><td>'.esc_html((string)$row['language']).'</td><td>'
            .esc_html((string)$row['category']).'</td><td>'.esc_html((string)$row['status']).'</td><td>'
            .esc_html((string)$row['purpose']).'</td><td>'.esc_html((string)$row['quality']).'</td></tr>';
        echo '</tbody></table>';
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_templates','_wpnonce',true,false)
            .'<input type="hidden" name="action" value="bakata_bcc_templates"/>'
            .'<p><label>Allowlist (una por línea, <code>nombre:idioma</code>)<textarea name="templates" rows="4" class="large-text code">'
            .esc_textarea(implode("\n",$allowlist->entries())).'</textarea></label></p>'
            .get_submit_button('Guardar allowlist','secondary','',false).'</form></section>';
    }

    /** Display state is not a claim that the AI runtime or live delivery is enabled. */
    public static function modePresentation(string $mode): array
    {
        return match($mode) {
            'ai'=>['label'=>'IA','tone'=>'primary','description'=>'Modo IA configurado; sujeto a políticas y controles de ejecución.'],
            'human'=>['label'=>'Humano','tone'=>'accent','description'=>'Atención humana; la IA no está a cargo.'],
            'paused'=>['label'=>'Pausada','tone'=>'warning','description'=>'Conversación pausada; la IA no está a cargo.'],
            default=>['label'=>'Desconocido','tone'=>'muted','description'=>'Estado no reconocido; requiere revisión.'],
        };
    }
    private static function filterUrl(array $filters,int $detailId=0): string
    {
        $args=['page'=>self::SLUG]+$filters;
        if($detailId>0)$args['conversation_id']=$detailId;
        return add_query_arg($args,admin_url('admin.php'));
    }
    /** Portable search over preview, name, BSUID, tags, last4 and exact numeric ids. */
    private static function searchClause(string $query,array &$params): ?string
    {
        if($query==='')return null;
        $like='%'.$query.'%';
        foreach([$like,$like,$like,$like,$like] as $value)$params[]=$value;
        $clause='(c.last_preview LIKE ? OR ct.name LIKE ? OR ct.bsuid LIKE ? OR ct.tags LIKE ? OR ct.phone_last4 LIKE ?';
        if(ctype_digit($query)){$clause.=' OR c.id = ? OR c.contact_id = ?';$params[]=(int)$query;$params[]=(int)$query;}
        return $clause.')';
    }

    public static function render(): void
    {
        self::guard();$store=self::store();$config=Config::fromWordPress();$status=isset($_GET['status'])&&is_string($_GET['status'])?sanitize_key($_GET['status']):'';$mode=isset($_GET['mode'])&&is_string($_GET['mode'])?sanitize_key($_GET['mode']):'';$query=isset($_GET['q'])&&is_string($_GET['q'])?mb_substr(sanitize_text_field(wp_unslash($_GET['q'])),0,80):'';$detailId=isset($_GET['conversation_id'])&&is_string($_GET['conversation_id'])?absint($_GET['conversation_id']):0;
        if(!in_array($status,['open','closed'],true))$status='';
        if(!in_array($mode,['ai','human','paused'],true))$mode='';
        $tag=isset($_GET['tag'])&&is_string($_GET['tag'])?(Tags::normalize(sanitize_key($_GET['tag']))[0]??''):'';
        $filters=['status'=>$status,'mode'=>$mode,'q'=>$query,'tag'=>$tag];
        $where=[];$params=[];if(in_array($status,['open','closed'],true)){$where[]='c.status=?';$params[]=$status;}if(in_array($mode,['ai','human','paused'],true)){$where[]='c.mode=?';$params[]=$mode;}
        if($tag!==''){$where[]='(ct.tags = ? OR ct.tags LIKE ? OR ct.tags LIKE ? OR ct.tags LIKE ?)';array_push($params,$tag,$tag.',%','%,'.$tag,'%,'.$tag.',%');}
        if(($clause=self::searchClause($query,$params))!==null)$where[]=$clause;
        $sql='SELECT c.*,ct.name contact_name,ct.bsuid contact_bsuid,ct.phone_last4,ct.tags contact_tags FROM '.$store->db->table('conversations').' c JOIN '.$store->db->table('contacts').' ct ON ct.id=c.contact_id'.($where?' WHERE '.implode(' AND ',$where):'').' ORDER BY c.last_message_at DESC LIMIT 100';
        try{$rows=$store->db->all($sql,$params);$operational=true;}catch(\Throwable){$rows=[];$operational=false;}
        $health=Runtime::health();$secretStatus=$config->secretStatus();
        // The takeover queue is independent from the table filter: an operator must not
        // lose AI conversations just because they are browsing human/paused chats.
        $aiWhere=['c.mode=?'];$aiParams=['ai'];if(in_array($status,['open','closed'],true)){$aiWhere[]='c.status=?';$aiParams[]=$status;}if(($clause=self::searchClause($query,$aiParams))!==null)$aiWhere[]=$clause;
        try{$aiRows=$store->db->all('SELECT c.*,ct.name contact_name,ct.bsuid contact_bsuid,ct.phone_last4,ct.tags contact_tags FROM '.$store->db->table('conversations').' c JOIN '.$store->db->table('contacts').' ct ON ct.id=c.contact_id WHERE '.implode(' AND ',$aiWhere).' ORDER BY c.last_message_at DESC LIMIT 50',$aiParams);$aiAvailable=true;}catch(\Throwable){$aiRows=[];$aiAvailable=false;}
        echo '<div class="wrap bk-intel bk-bcc-app">'.AdminCharts::header('BCC WhatsApp','Centro de conversaciones · supervisa la IA, toma el control cuando lo necesites y protege la privacidad.',AdminCharts::badge($operational&&$health['ok']?'Operativo':'Requiere revisión',$operational&&$health['ok']?'success':'warning'));
        $metric=(new Metrics($store))->snapshot(time()-86400,time()+1);echo AdminCharts::kpis([['label'=>'Mensajes 24h','value'=>(string)$metric['messages'],'hint'=>'salientes registrados','tone'=>'primary'],['label'=>'Enviados','value'=>(string)$metric['sent'],'hint'=>'estado confirmado','tone'=>'success'],['label'=>'Fallidos','value'=>(string)$metric['failed'],'hint'=>'requieren revisión','tone'=>$metric['failed']?'error':'muted'],['label'=>'Costo Meta','value'=>AdminCharts::money($metric['cost_minor']),'hint'=>'estimado; no gasto real','tone'=>'accent'],['label'=>'Conversiones','value'=>(string)$metric['conversions'],'hint'=>'atribución disponible','tone'=>'warning']]);
        if(current_user_can('manage_options'))echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-intelligence')).'">Volver a Intelligence</a></p>';
        echo '<nav class="bk-detail-nav" aria-label="Secciones de conversaciones"><a href="#bk-bcc-inbox">Bandeja</a><a href="#bk-bcc-supervision">Supervisión IA</a><a href="#bk-bcc-operations">Configuración y estado</a><a href="#bk-bcc-privacy">Privacidad</a></nav>';
        echo '<div class="bk-bcc-workspace'.($detailId?' has-detail':'').'"><section id="bk-bcc-inbox" aria-label="Bandeja de conversaciones">';
        echo '<form method="get" class="bk-card bk-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"/><label>Buscar <input type="search" name="q" value="'.esc_attr($query).'" maxlength="80"/></label><label>Etiqueta <input type="text" name="tag" value="'.esc_attr($tag).'" maxlength="40" pattern="[a-zA-Z0-9_-]+"/></label><label>Estado <select name="status"><option value="">Todos</option><option value="open"'.selected($status,'open',false).'>Abierta</option><option value="closed"'.selected($status,'closed',false).'>Cerrada</option></select></label><label>Modo <select name="mode"><option value="">Todos</option><option value="ai"'.selected($mode,'ai',false).'>IA</option><option value="human"'.selected($mode,'human',false).'>Humano</option><option value="paused"'.selected($mode,'paused',false).'>Pausada</option></select></label> '.get_submit_button('Filtrar','secondary','',false).' <a class="button" href="'.esc_url(self::filterUrl([])).'">Limpiar filtros</a></form>';
        echo '<section class="bk-card"><h2>Bandeja <span class="bk-muted">('.count($rows).')</span></h2><p class="bk-muted">Hasta 100 conversaciones recientes según los filtros. No es el total global.</p>';
        if(!$operational)echo '<p role="status">Bandeja no disponible. No se pudo confirmar el listado.</p>';
        elseif(!$rows)echo '<div class="bk-empty-state"><strong>No hay conversaciones para estos filtros.</strong><span>Prueba con otros criterios.</span></div>';
        else {
            echo '<div class="bk-bcc-thread-list">';
            foreach($rows as $row)self::renderRow($row,$filters,$detailId);
            echo '</div>';
        }
        echo '</section></section>';
        if($detailId){echo '<div class="bk-bcc-selected" aria-label="Conversación seleccionada">';self::renderDetail($store,$detailId);echo '</div>';}
        echo '</div><div id="bk-bcc-supervision">';
        self::renderAiQueue($aiRows,$filters,$aiAvailable);
        echo '</div><div id="bk-bcc-operations">';
        self::renderStatus($config,$health,$secretStatus,$metric);
        self::renderAmbiguous($store);
        self::renderOnboarding($config);
        self::renderFaq();
        self::renderTemplates();
        echo '</div><section class="bk-card" id="bk-bcc-privacy"><h2>Privacidad</h2><p>WordPress también integra BCC en Herramientas → Exportar/Borrar datos personales.</p><form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_erase','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_erase"/><label>ID de contacto <input type="number" name="contact_id" min="1" required/></label> '.get_submit_button('Anonimizar contacto','delete','',false).'</form></section></div>';
    }

    /** Dedicated takeover queue: only AI conversations appear here. */
    private static function renderAiQueue(array $rows,array $filters,bool $available): void
    {
        echo '<section class="bk-card bk-bcc-ai-queue"><div class="bk-section-heading"><div><p class="bk-intel__eyebrow bk-eyebrow-dark">CONTROL HUMANO</p><h2>Chats orquestados por IA <span class="bk-count">'.count($rows).'</span></h2><p class="bk-muted">Selecciona «Tomar chat» para cambiar a atención humana y asignarte la conversación. Hasta 50 resultados; esta cola no aplica el filtro de modo.</p></div><span class="bk-ai-pulse">Modo IA configurado</span></div>';
        if(!$available){echo '<p role="status">Cola de supervisión no disponible.</p></section>';return;}
        if(!$rows){echo '<div class="bk-empty-state"><strong>No hay chats esperando supervisión</strong><span>Las conversaciones gestionadas por IA aparecerán aquí.</span></div></section>';return;}
        echo '<div class="bk-ai-queue-grid">';foreach($rows as $row){$id=(int)$row['id'];$name=$row['contact_name']?:'Contacto sin nombre';$identity=$row['contact_bsuid']?substr((string)$row['contact_bsuid'],0,4).'…':($row['phone_last4']?'•••• '.(string)$row['phone_last4']:'identidad pendiente');$detail=self::filterUrl($filters,$id);echo '<article class="bk-ai-chat"><div class="bk-ai-chat__top"><div class="bk-avatar" aria-hidden="true">'.esc_html(mb_strtoupper(mb_substr($name,0,1))).'</div><div><h3>'.esc_html($name).'</h3><p>'.esc_html($identity).' · '.esc_html(gmdate('H:i',(int)$row['last_message_at'])).'</p></div>'.AdminCharts::badge('Modo IA','primary').'</div><p class="bk-ai-chat__preview">'.esc_html((string)($row['last_preview']??'Sin mensajes')).'</p><div class="bk-ai-chat__bottom"><a href="'.esc_url($detail).'">Abrir chat</a><form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_mode','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_mode"/><input type="hidden" name="conversation_id" value="'.$id.'"/><input type="hidden" name="mode" value="human"/><button type="submit" class="button button-primary" aria-label="Tomar chat de '.esc_attr($name).'">Tomar chat</button></form></div></article>';}
        echo '</div></section>';
    }

    private static function renderStatus(Config $config,array $health,array $secrets,array $metric): void
    {
        $sandbox=new MetaSandboxReadiness($config);
        $readiness=$sandbox->report();
        $readinessSummary=$sandbox->summary();
        echo '<div class="bk-grid"><section class="bk-card"><h2>Estado operativo</h2><ul><li>Kill switch: '.AdminCharts::badge($config->killSwitch()?'Activo':'Inactivo',$config->killSwitch()?'error':'success').'</li><li>Envío real: '.AdminCharts::badge($config->liveSendAllowed()?'Habilitado':'Bloqueado',$config->liveSendAllowed()?'warning':'success').'</li><li>Inbox muertos: '.esc_html((string)$health['dead_inbox']).'</li><li>Outbox fallidos/ambiguos: '.esc_html((string)$health['failed_outbox']).'</li><li>Breaker: '.esc_html($health['breaker_open']?'abierto':'cerrado').'</li></ul><p>Secretos configurados: '.esc_html((string)count(array_filter($secrets))).' de '.esc_html((string)count($secrets)).'. Los valores nunca se muestran.</p><p>Sandbox Meta: '.AdminCharts::badge($readiness['ready']?'Prerrequisitos completos':'Configuración incompleta',$readiness['ready']?'success':'warning').' '.esc_html($readinessSummary).'</p></section><section class="bk-card"><h2>Configuración segura</h2><form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_settings','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_settings"/>';
        foreach(['daily_message_cap'=>'Límite diario','marketing_per_contact_days'=>'Frecuencia marketing (días)','retention_days'=>'Retención (días)','monthly_budget_minor'=>'Presupuesto mensual (centavos COP)'] as $key=>$label)echo '<p><label>'.esc_html($label).' <input type="number" min="0" name="'.esc_attr($key).'" value="'.esc_attr((string)$config->get($key)).'"/></label></p>';
        foreach(['phone_number_id'=>'Phone number ID','waba_id'=>'WABA ID'] as $key=>$label)echo '<p><label>'.esc_html($label).' <input type="text" inputmode="numeric" pattern="[0-9]*" name="'.esc_attr($key).'" value="'.esc_attr((string)$config->get($key)).'"/></label></p>';
        echo '<p><label>Tono <select name="tone">';foreach(['neutral'=>'Neutral','friendly'=>'Cercano','formal'=>'Formal'] as $value=>$label)echo '<option value="'.esc_attr($value).'"'.selected((string)$config->get('tone'),$value,false).'>'.esc_html($label).'</option>';echo '</select></label></p>';
        echo '<p><label>Horario <select name="attention_window">';foreach(['colombia'=>'Colombia (L-V y sábado)','always'=>'Siempre abierto'] as $value=>$label)echo '<option value="'.esc_attr($value).'"'.selected((string)$config->get('attention_window'),$value,false).'>'.esc_html($label).'</option>';echo '</select></label></p>';
        foreach(['attention_start'=>'Inicio L-V','attention_end'=>'Fin L-V','attention_saturday_start'=>'Inicio sábado','attention_saturday_end'=>'Fin sábado'] as $key=>$label)echo '<p><label>'.esc_html($label).' <input type="time" name="'.esc_attr($key).'" value="'.esc_attr((string)$config->get($key)).'"/></label></p>';
        echo '<p><label>Escalar tras respuestas desconocidas <input type="number" min="1" max="10" name="faq_auto_handoff_after" value="'.esc_attr((string)$config->get('faq_auto_handoff_after')).'"/></label></p>';
        submit_button('Guardar configuración','secondary','',false);echo '</form><p class="description">Las banderas de envío, campañas, pedidos e IA no se activan desde esta pantalla.</p></section><section class="bk-card"><h2>Rendimiento y atribución</h2><ul><li>Ingresos atribuidos: '.esc_html(AdminCharts::money($metric['revenue_minor'])).'</li><li>Recuperado por carrito: '.esc_html(AdminCharts::money($metric['recovered_revenue_minor'])).'</li><li>Contribución antes de costos desconocidos: '.esc_html(AdminCharts::money($metric['contribution_minor'])).'</li><li>Conversaciones humanas: '.esc_html((string)$metric['conversations']['human']).' · handoffs: '.esc_html((string)$metric['conversations']['handoffs']).'</li></ul><p class="description">Rentabilidad final desconocida hasta incorporar: '.esc_html(implode(', ',$metric['unknown_inputs'])).'. Intelligence recibe únicamente esta proyección agregada.</p></section></div>';
    }

    private static function replyForm(array $conversation,int $id): string
    {
        if(($conversation['mode']??'')!=='human')return '';
        return '<form class="bk-reply-form" method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_reply','_wpnonce',true,false)
            .'<input type="hidden" name="action" value="bakata_bcc_reply"/><input type="hidden" name="conversation_id" value="'.(int)$id.'"/>'
            .'<input type="hidden" name="submission_id" value="'.esc_attr(bin2hex(random_bytes(16))).'"/>'
            .'<label>Respuesta como operador <textarea name="body" rows="3" maxlength="'.(int)Operator::MAX_TEXT.'" required></textarea></label> '
            .'<button type="submit" class="button button-primary">Enviar respuesta</button>'
            .'<p class="description">Sale por la cola con todos los controles: ventana de 24 h, consentimiento, horario de atención y envío en vivo habilitado.</p></form>';
    }

    /** Sends whose outcome is unknown (worker died mid-send). Payloads and contacts are never shown. */
    private static function renderAmbiguous(Store $store): void
    {
        $rows=$store->ambiguousOutbox();
        echo '<section class="bk-card" id="bk-bcc-ambiguous"><h2>Envíos con resultado desconocido</h2>';
        self::notice(['resolved','resolve_failed']);
        if($rows===[]){echo '<p class="bk-muted">No hay envíos ambiguos.</p></section>';return;}
        echo '<p class="bk-muted">Verificá en WhatsApp Business si el mensaje llegó antes de decidir. Reenviar puede duplicar el mensaje.</p><table class="widefat striped"><thead><tr><th>#</th><th>Propósito</th><th>Tipo</th><th>Desde</th><th>Resolver</th></tr></thead><tbody>';
        foreach($rows as $row){
            echo '<tr><td>'.(int)$row['id'].'</td><td>'.esc_html((string)$row['purpose']).'</td><td>'.esc_html((string)$row['kind']).'</td><td>'.esc_html(gmdate('Y-m-d H:i',(int)$row['updated_at'])).' UTC</td><td>';
            foreach(['confirmed_sent'=>'Llegó','not_sent'=>'No llegó','resend'=>'Reenviar'] as $resolution=>$label){
                echo '<form style="display:inline" method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_resolve','_wpnonce',true,false)
                    .'<input type="hidden" name="action" value="bakata_bcc_resolve"/><input type="hidden" name="outbox_id" value="'.(int)$row['id'].'"/><input type="hidden" name="resolution" value="'.esc_attr($resolution).'"/>'
                    .'<button type="submit" class="button button-small">'.esc_html($label).'</button></form> ';
            }
            echo '</td></tr>';
        }
        echo '</tbody></table></section>';
    }

    private static function renderDetail(Store $store,int $id): void
    {
        $conversation=$store->conversationById($id);if(!$conversation){echo '<div class="notice notice-error"><p>Conversación no encontrada.</p></div>';return;}$messages=$store->history($id,100);$operators=get_users(['role__in'=>['administrator','shop_manager'],'fields'=>['ID','display_name']]);
        $state=self::modePresentation((string)$conversation['mode']);
        echo '<section class="bk-card bk-bcc-detail"><div class="bk-section-heading"><div><p class="bk-eyebrow-dark">CONVERSACIÓN #'.(int)$id.'</p><h2>Historial y control</h2><p class="bk-muted">'.esc_html($state['description']).' · asignado: '.esc_html($conversation['assigned_to']?(string)$conversation['assigned_to']:'sin asignar').'</p></div>'.AdminCharts::badge($state['label'],$state['tone']).'</div><p class="bk-muted">Últimos '.count($messages).' mensajes (máximo 100). '.($conversation['mode']==='human'?'Podés responder como operador mientras la ventana de 24 h esté abierta.':'Para responder manualmente pasá la conversación a modo humano.').'</p><div class="bk-bcc-history" role="region" aria-label="Historial de mensajes" tabindex="0">';
        if(!$messages)echo '<p class="bk-muted">Todavía no hay mensajes registrados.</p>';
        foreach($messages as $message)echo '<article class="bk-bcc-message bk-bcc-message--'.esc_attr((string)$message['direction']).'"><strong>'.esc_html($message['direction']==='in'?'Cliente':'Bakatá').'</strong><p>'.esc_html((string)($message['body']??'['.$message['type'].']')).'</p><small>'.esc_html(gmdate('Y-m-d H:i',(int)$message['created_at'])).' UTC · '.esc_html((string)$message['status']).'</small></article>';
        echo '</div>';self::notice(['reply_sent','reply_invalid','reply_not_in_human_mode','reply_outside_service_window']);echo self::replyForm($conversation,$id);
        echo '<div class="bk-control-bar"><form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_mode','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_mode"/><input type="hidden" name="conversation_id" value="'.(int)$id.'"/><label>Modo de atención <select name="mode">';
        foreach(['ai','human','paused'] as $mode)echo '<option value="'.esc_attr($mode).'"'.selected($conversation['mode'],$mode,false).'>'.esc_html(self::modePresentation($mode)['label']).'</option>';
        echo '</select></label> <button type="submit" class="button button-primary">Guardar modo</button></form><form class="bk-assignee-form" method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_assign','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_assign"/><input type="hidden" name="conversation_id" value="'.(int)$id.'"/><label>Asignar a <select name="assigned_to"><option value="0"'.selected((int)$conversation['assigned_to'],0,false).'>Sin asignar</option>';
        foreach($operators as $operator)echo '<option value="'.(int)$operator->ID.'"'.selected((int)$conversation['assigned_to'],(int)$operator->ID,false).'>'.esc_html($operator->display_name).'</option>';
        echo '</select></label> <button type="submit" class="button">Guardar operador</button><p class="description">Asignar cambia el modo a humano.</p></form>';
        $contact=$store->contactById((int)$conversation['contact_id']);
        $tags=$contact!==null?Tags::normalize((string)($contact['tags']??'')):[];
        echo '<div class="bk-assignee-form"><form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_tag','_wpnonce',true,false)
            .'<input type="hidden" name="action" value="bakata_bcc_tag"/><input type="hidden" name="contact_id" value="'.(int)$conversation['contact_id'].'"/>'
            .'<label>Etiqueta <input type="text" name="tag" maxlength="40" pattern="[a-zA-Z0-9_-]+" required/></label> '
            .'<select name="operation"><option value="add">Agregar</option><option value="remove">Quitar</option></select> '
            .'<button type="submit" class="button">Guardar etiqueta</button></form>'
            .'<p class="description">Etiquetas actuales: '.esc_html($tags===[]?'ninguna':implode(', ',$tags)).'</p></div></div></section>';
    }

    private static function renderRow(array $row,array $filters,int $detailId): void
    {
        $name=$row['contact_name']?:'Contacto sin nombre';
        $identity=$row['contact_bsuid']?substr((string)$row['contact_bsuid'],0,4).'…':($row['phone_last4']?'•••• '.(string)$row['phone_last4']:'identidad pendiente');
        $id=(int)$row['id'];$state=self::modePresentation((string)$row['mode']);
        $tags=Tags::normalize((string)($row['contact_tags']??''));
        echo '<a class="bk-bcc-thread" href="'.esc_url(self::filterUrl($filters,$id)).'"'.($id===$detailId?' aria-current="page"':'').'><div class="bk-bcc-thread__top"><strong>'.esc_html($name).'</strong><small>'.esc_html(gmdate('d/m H:i',(int)$row['last_message_at'])).' UTC</small></div><p class="bk-muted">'.esc_html($identity).($tags!==[]?' · '.esc_html(implode(', ',$tags)):'').'</p><div class="bk-bcc-thread__meta">'.AdminCharts::badge($row['status']==='open'?'Abierta':'Cerrada',$row['status']==='open'?'success':'muted').AdminCharts::badge($state['label'],$state['tone']).'<span>'.esc_html((string)$row['unread']).' no leídos</span></div><p class="bk-bcc-thread__preview">'.esc_html((string)($row['last_preview']??'Sin mensajes')).'</p></a>';
    }
}
