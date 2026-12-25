<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
use Bakata\Core\Intelligence\AdminCharts;

/**
 * "Automatizaciones": the list, the recipes and the canvas editor. The drawing itself lives in assets/whatsapp-workflows.js;
 * the server owns validation, storage and simulation. Nothing here sends a message.
 */
final class WorkflowAdmin
{
    private const MAX_GRAPH_BYTES=524288;

    public static function register(): void
    {
        add_action('admin_post_bakata_bcc_workflow',[self::class,'handle']);
        add_action('wp_ajax_bakata_bcc_workflow',[self::class,'ajax']);
    }

    private static function post(string $key): string { return isset($_POST[$key])&&is_string($_POST[$key])?(string)wp_unslash($_POST[$key]):''; }
    private static function url(string|int $which=''): string { return AdminViews::url(['view'=>'automatizaciones','automatizacion'=>(string)$which]); }
    private static function requested(): string { return isset($_GET['automatizacion'])&&is_string($_GET['automatizacion'])?sanitize_key(wp_unslash($_GET['automatizacion'])):''; }

    /** The editor takes the whole window, so the page needs to know before it prints its header. */
    public static function editing(): bool { return ctype_digit(self::requested()); }

    public static function view(Store $store,Config $config): string
    {
        $which=self::requested();$workflows=new WorkflowStore($store);
        if($which==='nueva')return self::create();
        if(ctype_digit($which)){
            $workflow=$workflows->find((int)$which);
            if($workflow!==null)return self::editor($store,$workflow);
            $_GET['bcc_notice']='workflow_gone';
        }
        return self::index($store,$config,$workflows->all());
    }

    // ---------------------------------------------------------------- List and recipes

    private static function button(string $operation,int $id,string $label,string $icon,string $confirm='',string $class='button',array $extra=[]): string
    {
        return AdminViews::form('workflow',['operation'=>$operation,'workflow_id'=>$id]+$extra,'',$confirm!==''?' data-wa-confirm="'.esc_attr($confirm).'"':'').'<button type="submit" class="'.esc_attr($class).'">'.AdminViews::icon($icon).'<span>'.esc_html($label).'</span></button></form>';
    }

    /** @param list<array> $all */
    private static function index(Store $store,Config $config,array $all): string
    {
        $p=Presenter::fromConfig($config,$store->clock->now());$types=WorkflowCatalog::types();
        $out='<section class="bk-card"><div class="bk-wa-titlebar"><div><h2>Automatizaciones</h2><p class="bk-muted">Lo que se repite, que se haga solo: responder, etiquetar, esperar, avisar al equipo o pasar el chat a una persona.</p></div>'
            .($all!==[]?'<a class="button button-primary" href="'.esc_url(self::url('nueva')).'">'.AdminViews::icon('plus').'<span>Crear automatización</span></a>':'').'</div>'
            .Admin::notice(['workflow_deleted','workflow_activated','workflow_paused','workflow_duplicated','workflow_gone'])
            .($config->liveSendAllowed()?'':'<p class="bk-wa-window is-warning">'.AdminViews::icon('alert').'<span>El envío real está apagado: las automatizaciones funcionan, pero sus mensajes quedan en cola y el cliente no los recibe.</span></p>');
        if($all===[])return $out.'<div class="bk-wa-blank"><span>'.AdminViews::icon('bolt').'</span><strong>Todavía no tienes automatizaciones</strong><p>Empieza con una de estas ideas y ajústala, o crea una en blanco.</p></div></section>'.self::recipes();
        $out.='<ul class="bk-wf-list">';
        foreach($all as $row){
            $id=(int)$row['id'];$active=$row['status']==='active';$trigger=WorkflowGraph::trigger($row['graph']);$missing=WorkflowGraph::problems($row['graph']);
            $last=$row['last_at']===null?'Nunca se ha ejecutado':'Última vez: '.$p->moment((int)$row['last_at']).' · '.mb_strtolower(Presenter::runStatus((string)$row['last_status'])['label']);
            $week=$row['runs_7d']>0?$row['runs_7d'].($row['runs_7d']===1?' ejecución':' ejecuciones').' en 7 días'.($row['failed_7d']>0?', '.$row['failed_7d'].' con error':'').($row['pending']>0?', '.$row['pending'].' en curso':''):'';
            $out.='<li><span class="bk-wf-icon is-trigger">'.AdminViews::icon($trigger===null?'bolt':$types[$trigger['type']]['icon']).'</span><div class="bk-wf-list__main"><h3><a href="'.esc_url(self::url($id)).'">'.esc_html((string)$row['name']).'</a></h3>'
                .'<p>'.esc_html($trigger===null?'Sin disparador todavía':WorkflowGraph::describe($trigger)).'</p><p class="bk-wa-note">'.esc_html($last.($week!==''?' · '.$week:'')).'</p></div>'
                .AdminCharts::badge($active?'Activa':($missing!==[]?'Incompleta':'En pausa'),$active?'success':($missing!==[]?'warning':'muted'))
                .'<div class="bk-wa-actions"><a class="button" href="'.esc_url(self::url($id)).'">'.AdminViews::icon('split').'<span>Abrir</span></a>'
                .($active?self::button('pause',$id,'Pausar','pause'):self::button('activate',$id,'Activar','play','','button',['revision'=>$row['revision']]))
                .self::button('duplicate',$id,'Duplicar','copy').self::button('delete',$id,'Eliminar','trash','¿Eliminar «'.$row['name'].'»? También se cancelan sus ejecuciones pendientes.','button bk-wa-delete').'</div></li>';
        }
        return $out.'</ul></section>';
    }

    private static function create(): string
    {
        return '<section class="bk-card"><div class="bk-wa-titlebar"><div><a class="bk-wf-back" href="'.esc_url(self::url()).'">'.AdminViews::icon('back').'<span>Automatizaciones</span></a><h2>Crear automatización</h2><p class="bk-muted">Elige una idea para no empezar de cero. Queda en pausa hasta que la revises y la actives.</p></div></div></section>'.self::recipes();
    }

    private static function recipes(): string
    {
        $types=WorkflowCatalog::types();$out='<ul class="bk-wf-recipes"><li><span class="bk-wf-icon">'.AdminViews::icon('plus').'</span><h3>En blanco</h3><p>Arma el flujo paso a paso.</p>'.AdminViews::form('workflow',['operation'=>'create','recipe'=>'']).'<button type="submit" class="button button-primary">Empezar</button></form></li>';
        foreach(WorkflowCatalog::recipes() as $recipe){
            $flow='';foreach(array_column(WorkflowGraph::outline($recipe['graph']),null,'node') as $step){$type=WorkflowGraph::node($recipe['graph'],$step['node'])['type'];$flow.='<span class="bk-wf-icon is-'.esc_attr($types[$type]['group']).'" title="'.esc_attr($types[$type]['label']).'">'.AdminViews::icon($types[$type]['icon']).'</span>';}
            $out.='<li><div class="bk-wf-flow" aria-hidden="true">'.$flow.'</div><h3>'.esc_html($recipe['name']).'</h3><p>'.esc_html($recipe['description']).'</p>'.AdminViews::form('workflow',['operation'=>'create','recipe'=>$recipe['id']]).'<button type="submit" class="button">Usar esta</button></form></li>';
        }
        return $out.'</ul>';
    }

    // ---------------------------------------------------------------- Editor

    private static function editor(Store $store,array $workflow): string
    {
        $id=(int)$workflow['id'];$users=[];foreach(AdminViews::operators() as $user=>$name)$users[]=['id'=>$user,'name'=>$name];
        $notice=trim(strip_tags(Admin::notice(['workflow_duplicated','workflow_incomplete','workflow_conflict'])));
        $data=['id'=>$id,'notice'=>$notice,'insist'=>($_GET['bcc_notice']??'')==='workflow_incomplete','revision'=>$workflow['revision'],'status'=>$workflow['status'],'graph'=>$workflow['graph'],'problems'=>WorkflowGraph::problems($workflow['graph']),'types'=>WorkflowCatalog::types(),'variables'=>WorkflowCatalog::variables(),'orderVariables'=>WorkflowCatalog::ORDER_VARIABLES,'orderTriggers'=>WorkflowCatalog::ORDER_TRIGGERS,
            'modes'=>WorkflowCatalog::MODES,'plainChecks'=>WorkflowCatalog::PLAIN_CHECKS,'users'=>$users,'templates'=>self::templates($store),'tags'=>self::tags($store),'maxNodes'=>WorkflowGraph::MAX_NODES,'maxText'=>Operator::MAX_TEXT,
            'ajax'=>admin_url('admin-ajax.php'),'nonce'=>wp_create_nonce('bcc_workflow'),'list'=>self::url()];
        $tool=static fn(string $action,string $label,string $icon,string $class='button',bool $icon_only=false):string=>'<button type="button" class="'.$class.'" data-wf-do="'.$action.'"'.($icon_only?' title="'.esc_attr($label).'"':'').'>'.AdminViews::icon($icon).'<span'.($icon_only?' class="screen-reader-text"':'').'>'.esc_html($label).'</span></button>';
        return '<section class="bk-wf" data-wf aria-label="Editor de la automatización">'
            .'<header class="bk-wf__bar"><a class="bk-wf-back" href="'.esc_url(self::url()).'">'.AdminViews::icon('back').'<span>Automatizaciones</span></a><label class="screen-reader-text" for="wf-name">Nombre de la automatización</label><input id="wf-name" type="text" maxlength="120" value="'.esc_attr((string)$workflow['name']).'"/>'
            .'<span data-wf-status>'.self::badge($workflow['status']==='active').'</span><span class="bk-wa-note" data-wf-saved role="status"></span>'
            .'<div class="bk-wa-actions bk-wa-js">'.$tool('undo','Deshacer','undo','button bk-wf-square',true).$tool('redo','Rehacer','undo','button bk-wf-square is-redo',true).$tool('test','Probar','play').$tool('runs','Ejecuciones','clock').$tool('save','Guardar','check').$tool('toggle',$workflow['status']==='active'?'Pausar':'Activar','bolt','button button-primary').'</div></header>'
            .'<div class="bk-wf__body bk-wa-js"><div class="bk-wf__canvas" data-wf-canvas><div class="bk-wf__world" data-wf-world><svg class="bk-wf__edges" data-wf-edges aria-hidden="true"></svg><div class="bk-wf__nodes" data-wf-nodes role="list" aria-label="Pasos"></div></div>'
            .'<button type="button" class="bk-wf__problems button" data-wf-do="problems" hidden></button><p class="bk-wf__toast" data-wf-toast role="alert" hidden></p>'
            .'<div class="bk-wf__zoom" role="group" aria-label="Vista del lienzo">'.$tool('zoom-out','Alejar','minus','button bk-wf-square',true).'<output data-wf-zoom>100 %</output>'.$tool('zoom-in','Acercar','plus','button bk-wf-square',true).$tool('fit','Ver todo','fit','button bk-wf-square',true).$tool('tidy','Ordenar','template','button').'</div></div>'
            .'<aside class="bk-wf__panel" data-wf-panel aria-label="Detalle" tabindex="-1" hidden></aside></div>'
            .'<details class="bk-wf__outline" open><summary>Leer la automatización en texto</summary><div data-wf-outline>'.self::outline($workflow['graph']).'</div></details><noscript><p class="bk-wa-window is-warning"><span>Para dibujar y editar los pasos activa JavaScript en tu navegador. Puedes leerla, activarla o pausarla sin él.</span></p></noscript>'
            .'<script type="application/json" data-wf-data>'.wp_json_encode($data,JSON_HEX_TAG|JSON_HEX_AMP|JSON_HEX_APOS|JSON_HEX_QUOT|JSON_UNESCAPED_UNICODE).'</script></section>';
    }

    private static function badge(bool $active): string { return AdminCharts::badge($active?'Activa':'En pausa',$active?'success':'muted'); }

    /** Every step in reading order; branches are indented under their condition. */
    public static function outline(array $graph): string
    {
        $steps=WorkflowGraph::outline($graph);if($steps===[])return '<p>Todavía no tiene pasos.</p>';
        $out='<ol class="bk-wf-text">';foreach($steps as $step)$out.='<li class="is-depth-'.min(6,(int)$step['depth']).'">'.($step['branch']!==null?'<strong>'.esc_html($step['branch']).':</strong> ':'').esc_html($step['text']).'</li>';
        return $out.'</ol>';
    }

    /** @return list<array{id:string,label:string}> */
    private static function templates(Store $store): array
    {
        $allowed=TemplateAllowlist::fromWordPress()->entries();$out=[];
        foreach($store->db->all('SELECT name,language,category,status FROM '.$store->db->table('templates').' ORDER BY name,language LIMIT 500') as $row){
            $id=$row['name'].':'.$row['language'];$note=$row['status']!=='APPROVED'?Presenter::templateStatus((string)$row['status'])['label']:($allowed!==[]&&!in_array(mb_strtolower($id),$allowed,true)?'No permitida en Plantillas':Presenter::templateCategory((string)$row['category']));
            $out[]=['id'=>$id,'label'=>$row['name'].' ('.$row['language'].') · '.$note];
        }
        return $out;
    }

    /** @return list<string> tags already in use, to pick instead of typing */
    public static function tags(Store $store): array
    {
        $tags=[];foreach($store->db->all('SELECT DISTINCT tags FROM '.$store->db->table('contacts').' WHERE tags IS NOT NULL AND tags<>? LIMIT 500',['']) as $row)foreach(Tags::normalize((string)$row['tags']) as $tag)$tags[$tag]=true;
        ksort($tags);return array_slice(array_map('strval',array_keys($tags)),0,60);
    }

    // ---------------------------------------------------------------- Handlers

    /** Plain forms: create, duplicate, activate, pause and delete. */
    public static function handle(): void
    {
        Admin::guard();check_admin_referer('bcc_workflow');
        $store=Admin::store();$workflows=new WorkflowStore($store);$id=absint(self::post('workflow_id'));$current=$id>0?$workflows->find($id):null;$list=['view'=>'automatizaciones'];$user=get_current_user_id();
        $operation=self::post('operation');
        if($operation==='create'){
            $recipe=null;foreach(WorkflowCatalog::recipes() as $candidate)if($candidate['id']===self::post('recipe'))$recipe=$candidate;
            Admin::back('',$list+['automatizacion'=>$workflows->save(null,$recipe['name']??'Automatización nueva',$recipe['graph']??[],Admin::actor(),$user)]);
        }
        if($current===null)Admin::back('workflow_gone',$list);
        if($operation==='duplicate')Admin::back('workflow_duplicated',$list+['automatizacion'=>$workflows->save(null,mb_substr($current['name'],0,112).' (copia)',$current['graph'],Admin::actor(),$user)]);
        if($operation==='delete'){$workflows->delete($id,Admin::actor());Admin::back('workflow_deleted',$list);}
        // An incomplete automation is not turned on: its editor opens and says what is missing.
        // One that changed since the list was printed is not turned on either: it opens as it is now.
        try{
            if($operation==='activate')$code=$workflows->setActive($id,true,Admin::actor(),absint(self::post('revision')))===[]?'workflow_activated':'workflow_incomplete';
            elseif($operation==='pause'){$workflows->setActive($id,false,Admin::actor());$code='workflow_paused';}
            else $code='';
        }catch(\DomainException $e){$code='workflow_'.$e->getMessage();}
        Admin::back($code,in_array($code,['workflow_incomplete','workflow_conflict'],true)?$list+['automatizacion'=>$id]:$list);
    }

    private static function state(array $workflow): array
    {
        return ['revision'=>$workflow['revision'],'status'=>$workflow['status'],'badge'=>self::badge($workflow['status']==='active'),'name'=>$workflow['name'],'problems'=>WorkflowGraph::problems($workflow['graph']),'outline'=>self::outline($workflow['graph']),'graph'=>$workflow['graph']];
    }

    /** What the editor asks while it is open. "check" and "test" never write; no operation sends a message. */
    public static function ajax(): void
    {
        Admin::beginAjax('bcc_workflow');
        $input=[];foreach(['operation','workflow_id','revision','graph','name','sample'] as $key)$input[$key]=self::post($key);
        [$code,$data]=self::answer(Admin::store(),$input,Admin::actor());
        $code===200?wp_send_json_success($data):wp_send_json_error($data,$code);
    }

    /** @param array<string,string> $input what the editor sent @return array{0:int,1:array} status code and body */
    public static function answer(Store $store,array $input,string $actor): array
    {
        $workflows=new WorkflowStore($store);$operation=$input['operation'];$id=(int)$input['workflow_id'];$raw=$input['graph'];
        $graph=$raw!==''&&strlen($raw)<=self::MAX_GRAPH_BYTES?json_decode($raw,true,16):null;
        if(in_array($operation,['check','test','save'],true)&&!is_array($graph))return [400,['message'=>'No se pudo leer el dibujo. Recarga la página.']];
        if($operation==='check')return [200,['problems'=>WorkflowGraph::problems($graph),'outline'=>self::outline($graph)]];
        if($operation==='test'){
            $sample=json_decode($input['sample'],true,4);
            return [200,['steps'=>Runtime::workflows($store,$store->config,new Policy($store,$store->config,$store->clock))->simulate($graph,is_array($sample)?$sample:[])]];
        }
        $current=$workflows->find($id);$gone=[410,['message'=>'Esta automatización ya no existe.']];
        if($current===null)return $gone;
        if($operation==='runs')return [200,['runs'=>self::runs($store,$workflows->runs($id),$current)]];
        // Saving and turning on act on the drawing the operator sees. Pausing is always allowed: it only stops.
        $seen=(int)$input['revision'];
        try{
            if($operation==='save'){
                $after=$workflows->write($id,$input['name'],$graph,$actor,$seen);
                return [200,self::state($after)+['turnedOff'=>$current['status']==='active'&&$after['status']!=='active']];
            }
            if($operation!=='activate'&&$operation!=='pause')return [400,['message'=>'Acción desconocida.']];
            $workflows->setActive($id,$operation==='activate',$actor,$operation==='activate'?$seen:null);
        }catch(\DomainException $e){
            return $e->getMessage()==='gone'?$gone:[409,['message'=>'Otra persona guardó cambios en esta automatización. Recarga la página para verlos antes de seguir.']];
        }
        $after=$workflows->find($id);
        return $after===null?$gone:[200,['revision'=>$seen]+self::state($after)];
    }

    /** @param list<array> $runs @return list<array> readable runs; ids and codes stay on the server */
    private static function runs(Store $store,array $runs,array $workflow): array
    {
        $p=Presenter::fromConfig($store->config,$store->clock->now());$graph=$workflow['graph'];
        return array_map(static function(array $run) use($p,$graph,$store,$workflow):array{
            $status=Presenter::runStatus((string)$run['status']);$name=(string)($run['contact_name']??'');
            if($name===''){$contact=$store->contactById((int)$run['contact_id']);$name=$contact===null?'Cliente borrado':'Cliente '.Presenter::identity($contact);}
            $steps=array_map(static function(array $entry) use($p,$graph):array{
                $node=WorkflowGraph::node($graph,(string)($entry['node']??''));
                return ['node'=>(string)($entry['node']??''),'out'=>(string)($entry['out']??''),'text'=>$node===null?'Un paso que ya no existe':WorkflowGraph::describe($node),'result'=>Presenter::runResult((string)($entry['result']??'')),'time'=>$p->time((int)($entry['at']??0))];
            },array_filter($run['log'],'is_array'));
            // Runs keep ids, never message text, so an old one can only be read with the drawing of today.
            return ['edited'=>(int)$run['revision']!==$workflow['revision'],'who'=>$name,'when'=>ucfirst($p->moment((int)$run['created_at'])),'status'=>$status['label'],'tone'=>$status['tone'],'chat'=>(int)$run['conversation_id']>0?AdminViews::url(['conversation_id'=>(int)$run['conversation_id']]):'',
                'next'=>$run['status']==='waiting'?'Continúa '.$p->moment((int)$run['resume_at']):'','steps'=>array_values($steps)];
        },$runs);
    }
}
