<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * WhatsApp automations: trigger → conditions and waits → actions, drawn by the operator and run by the queue worker.
 * No WordPress function is used here. Messages only enter the normal outbox, so every Dispatcher gate still applies.
 */

/** Sends an internal notice to a team member; the WordPress implementation lives in Runtime.php. */
interface WorkflowNotifier
{
    public function notify(int $userId,string $subject,string $body,int $conversationId=0): bool;
}

/** Static description of every step. The editor, the validation and the outline are all built from it. */
final class WorkflowCatalog
{
    public const ORDER_STATUSES=['pending'=>'Pendiente de pago','processing'=>'Procesando','on-hold'=>'En espera','completed'=>'Completado',
        'cancelled'=>'Cancelado','refunded'=>'Reembolsado','failed'=>'Fallido'];
    public const MODES=['human'=>'Una persona','ai'=>'La IA','paused'=>'Nadie (chat pausado)'];
    public const UNITS=['minutes'=>60,'hours'=>3600,'days'=>86400];
    public const CHECKS=['text_contains'=>'El mensaje contiene','has_tag'=>'El cliente tiene la etiqueta','within_hours'=>'Estamos en horario de atención',
        'window_open'=>'Todavía se puede responder (24 h)','mode_is'=>'El chat lo atiende','is_new'=>'Es un cliente nuevo','order_total_over'=>'El pedido supera (pesos)'];
    /** Checks that need no value. */
    public const PLAIN_CHECKS=['within_hours','window_open','is_new'];

    /** @return array<string,string> token => label */
    public static function variables(): array
    {
        return ['primer_nombre'=>'Primer nombre','nombre'=>'Nombre completo','pedido'=>'Número del pedido','estado_pedido'=>'Estado del pedido','total_pedido'=>'Total del pedido','guia'=>'Número de guía','transportadora'=>'Transportadora'];
    }
    /** What only has a value when an order started the automation. */
    public const ORDER_VARIABLES=['pedido','estado_pedido','total_pedido','guia','transportadora'];
    public const ORDER_TRIGGERS=['trigger.order','trigger.shipping'];

    private static function field(string $name,string $type,string $label,array $extra=[]): array
    { return ['name'=>$name,'type'=>$type,'label'=>$label]+$extra+['help'=>'','default'=>$type==='toggle'?false:'','required'=>false]; }

    private static function type(string $group,string $label,string $help,string $icon,array $fields=[],array $outputs=['main'=>'']): array
    { return compact('group','label','help','icon','fields','outputs'); }

    /** @return array<string,array{group:string,label:string,help:string,icon:string,fields:list<array>,outputs:array<string,string>}> */
    public static function types(): array
    {
        static $types=null;
        return $types??=[
            'trigger.message'=>self::type('trigger','Llega un mensaje','Empieza cuando un cliente escribe. Si una persona atiende el chat, no le responde al cliente, pero hace lo demás.','message',[
                self::field('words','text','Palabras que lo activan',['help'=>'Sepáralas con comas. Si lo dejas vacío, empieza con cualquier mensaje.']),
                self::field('first_only','toggle','Solo con el primer mensaje del chat')]),
            'trigger.conversation'=>self::type('trigger','Empieza un chat nuevo','Empieza con el primer mensaje de cada chat.','spark'),
            'trigger.waiting'=>self::type('trigger','Un cliente lleva esperando','Empieza cuando nadie ha respondido en ese tiempo.','clock',[
                self::field('minutes','number','Minutos sin respuesta',['default'=>30,'min'=>5,'max'=>1380,'required'=>true])]),
            'trigger.tag'=>self::type('trigger','Se agrega una etiqueta','Empieza cuando una persona del equipo pone la etiqueta.','tag',[
                self::field('tag','tag','Etiqueta',['required'=>true])]),
            'trigger.order'=>self::type('trigger','Un pedido cambia de estado','Empieza cuando el pedido de un cliente con chat llega a ese estado. Una sola vez por pedido y estado.','order',[
                self::field('status','select','Nuevo estado del pedido',['options'=>self::ORDER_STATUSES,'default'=>'processing','required'=>true])]),
            'trigger.shipping'=>self::type('trigger','El envío avanza','Empieza cuando el envío de un cliente con chat llega a esa etapa. Se marca en el pedido, en la casilla «Envío».','truck',[
                self::field('stage','select','El envío',['options'=>Shipping::STAGES,'default'=>'guide','required'=>true])]),
            'logic.if'=>self::type('logic','Condición','Sigue por «Sí» o por «No».','split',[
                self::field('check','select','Revisar si',['options'=>self::CHECKS,'default'=>'text_contains','required'=>true]),
                self::field('value','text','Valor',['hide_if'=>['check'=>self::PLAIN_CHECKS]])],['yes'=>'Sí','no'=>'No']),
            'logic.wait'=>self::type('logic','Esperar','Continúa después de un tiempo.','pause',[
                self::field('amount','number','Cuánto',['default'=>1,'min'=>1,'max'=>60,'required'=>true]),
                self::field('unit','select','Unidad',['options'=>['minutes'=>'Minutos','hours'=>'Horas','days'=>'Días'],'default'=>'hours','required'=>true]),
                self::field('stop_on_reply','toggle','Cancelar si el cliente escribe mientras tanto',['default'=>true])]),
            'action.reply'=>self::type('action','Responder','Envía un texto al cliente. Solo dentro de las 24 h desde su último mensaje.','reply',[
                self::field('text','textarea','Mensaje',['required'=>true,'variables'=>true])]),
            'action.template'=>self::type('action','Enviar plantilla','Envía una plantilla aprobada por Meta, también fuera de las 24 h.','template',[
                self::field('template','template','Plantilla',['required'=>true]),
                self::field('params','textarea','Datos de la plantilla',['help'=>'Uno por línea, en el orden {{1}}, {{2}}…','variables'=>true])]),
            'action.tag'=>self::type('action','Etiquetar','Pone o quita una etiqueta del cliente.','tag',[
                self::field('operation','select','Acción',['options'=>['add'=>'Agregar','remove'=>'Quitar'],'default'=>'add','required'=>true]),
                self::field('tag','tag','Etiqueta',['required'=>true])]),
            'action.mode'=>self::type('action','Cambiar quién atiende','Pasa el chat a una persona, a la IA o lo pausa.','person',[
                self::field('mode','select','Lo atiende',['options'=>self::MODES,'default'=>'human','required'=>true]),
                self::field('assignee','user','A cargo de',['default'=>0,'hide_if'=>['mode'=>['ai','paused']]])]),
            'action.close'=>self::type('action','Cerrar el chat','Si el cliente vuelve a escribir, se abre un chat nuevo.','check'),
            'action.notify'=>self::type('action','Avisar al equipo','Envía un correo a una persona del equipo con el enlace al chat.','bell',[
                self::field('user','user','A quién',['default'=>0,'required'=>true]),
                self::field('text','textarea','Aviso',['required'=>true,'variables'=>true])]),
        ];
    }

    /** Starting points. Choices that depend on the store (a person, a template) are left for the operator. */
    public static function recipes(): array
    {
        $make=static function(string $id,string $name,string $description,array $steps,array $edges): array {
            $nodes=[];
            foreach($steps as $key=>[$type,$x,$y,$config])$nodes[]=['id'=>$key,'type'=>$type,'x'=>$x,'y'=>$y,'config'=>$config];
            $graph=['version'=>1,'nodes'=>$nodes,'edges'=>array_map(static fn(array $e):array=>['from'=>$e[0],'out'=>$e[1],'to'=>$e[2]],$edges)];
            return ['id'=>$id,'name'=>$name,'description'=>$description,'graph'=>WorkflowGraph::sanitize($graph)];
        };
        return [
            $make('horario','Responder el horario','Contesta sola cuando preguntan a qué hora atienden.',[
                'n1'=>['trigger.message',60,140,['words'=>'horario, atienden, abierto, abren, cierran']],
                'n2'=>['action.reply',340,140,['text'=>'Hola {{primer_nombre}}, atendemos de lunes a viernes de 7:00 a. m. a 7:00 p. m. y los sábados de 8:00 a. m. a 3:00 p. m.']]],
                [['n1','main','n2']]),
            $make('fuera-de-horario','Mensaje fuera de horario','Si alguien escribe cuando no hay equipo, le avisa y deja el chat para una persona.',[
                'n1'=>['trigger.conversation',60,140,[]],'n2'=>['logic.if',340,140,['check'=>'within_hours']],
                'n3'=>['action.reply',640,220,['text'=>'Hola {{primer_nombre}}, recibimos tu mensaje. En este momento no hay nadie en línea; te respondemos apenas abramos.']],
                'n4'=>['action.mode',920,220,['mode'=>'human']]],
                [['n1','main','n2'],['n2','no','n3'],['n3','main','n4']]),
            $make('sin-respuesta','Nadie ha respondido','Avisa por correo cuando un cliente lleva media hora esperando.',[
                'n1'=>['trigger.waiting',60,140,['minutes'=>30]],
                'n2'=>['action.notify',340,140,['text'=>'{{nombre}} lleva más de 30 minutos esperando una respuesta.']],
                'n3'=>['action.mode',620,140,['mode'=>'human']]],
                [['n1','main','n2'],['n2','main','n3']]),
            $make('seguimiento','Seguimiento de una cotización','Al poner la etiqueta «cotizacion», vuelve a escribir si el cliente no contesta.',[
                'n1'=>['trigger.tag',60,140,['tag'=>'cotizacion']],'n2'=>['logic.wait',340,140,['amount'=>20,'unit'=>'hours','stop_on_reply'=>true]],
                'n3'=>['logic.if',620,140,['check'=>'window_open']],
                'n4'=>['action.reply',920,60,['text'=>'Hola {{primer_nombre}}, ¿pudiste revisar la información? Si tienes alguna duda, te ayudo por aquí.']],
                'n5'=>['action.tag',920,240,['operation'=>'add','tag'=>'sin-respuesta']]],
                [['n1','main','n2'],['n2','main','n3'],['n3','yes','n4'],['n3','no','n5']]),
            $make('reclamo','Reclamos a una persona','Etiqueta los reclamos y los saca de la IA.',[
                'n1'=>['trigger.message',60,140,['words'=>'reclamo, queja, garantía, dañado, dañada, roto, devolución, reembolso']],
                'n2'=>['action.tag',340,140,['operation'=>'add','tag'=>'reclamo']],'n3'=>['action.mode',620,140,['mode'=>'human']]],
                [['n1','main','n2'],['n2','main','n3']]),
            $make('pedido-despachado','Avisar un cambio del pedido','Envía una plantilla aprobada cuando el pedido cambia de estado.',[
                'n1'=>['trigger.order',60,140,['status'=>'completed']],
                'n2'=>['action.template',340,140,['template'=>'','params'=>'{{pedido}}']]],
                [['n1','main','n2']]),
            ...array_map(static fn(array $r):array=>$make($r[0],$r[1],$r[2],[
                'n1'=>['trigger.shipping',60,140,['stage'=>$r[3]]],'n2'=>['logic.if',340,140,['check'=>'window_open']],
                'n3'=>['action.reply',640,60,['text'=>$r[4]]],'n4'=>['action.template',640,240,['template'=>'','params'=>$r[5]]]]
                +($r[6]?['n5'=>['action.mode',920,60,['mode'=>'human']],'n6'=>['action.notify',1200,60,['text'=>$r[6]]]]:[]),
                [['n1','main','n2'],['n2','yes','n3'],['n2','no','n4'],...($r[6]?[['n3','main','n5'],['n5','main','n6'],['n4','main','n5']]:[])]),[
                ['envio-guia','Envío: ya tiene guía','Le manda el número de guía al cliente apenas lo escribes en el pedido.','guide','Hola {{primer_nombre}}, tu pedido {{pedido}} ya tiene guía: {{guia}} {{transportadora}}. Te avisamos cuando vaya en camino.',"{{pedido}}\n{{guia}}",''],
                ['envio-camino','Envío: va en camino','Le recuerda que esté pendiente y tenga listo el pago. Ayuda a que no se devuelva.','transit','Hola {{primer_nombre}}, tu pedido {{pedido}} va en camino. Guía: {{guia}} {{transportadora}}. Si pagas contra entrega, ten listos {{total_pedido}}.',"{{pedido}}\n{{guia}}",''],
                ['envio-oficina','Envío: en una oficina','Le avisa que debe recogerlo antes de que lo devuelvan.','office','Hola {{primer_nombre}}, tu pedido {{pedido}} está en una oficina de la transportadora para que lo recojas. Guía: {{guia}} {{transportadora}}. Si no puedes ir, escríbenos por aquí.',"{{pedido}}\n{{guia}}",''],
                ['envio-novedad','Envío: resolver una novedad','Le pregunta al cliente cómo entregarlo, deja el chat para una persona y le avisa al equipo.','problem','Hola {{primer_nombre}}, la transportadora no pudo entregar tu pedido {{pedido}}. ¿Nos confirmas la dirección y a qué hora te lo podemos llevar?',"{{pedido}}\n{{guia}}",'{{nombre}} tiene una novedad con el pedido {{pedido}}. Guía: {{guia}} {{transportadora}}.'],
            ]),
            $make('envio-entregado','Envío: preguntar si llegó bien','Un día después de la entrega, pregunta si todo está bien.',[
                'n1'=>['trigger.shipping',60,140,['stage'=>'delivered']],'n2'=>['logic.wait',340,140,['amount'=>1,'unit'=>'days','stop_on_reply'=>true]],'n3'=>['logic.if',620,140,['check'=>'window_open']],
                'n4'=>['action.reply',920,60,['text'=>'Hola {{primer_nombre}}, ¿todo bien con tu pedido {{pedido}}? Si algo no llegó como esperabas, escríbenos por aquí.']],'n5'=>['action.template',920,240,['template'=>'','params'=>'{{pedido}}']]],
                [['n1','main','n2'],['n2','main','n3'],['n3','yes','n4'],['n3','no','n5']]),
            $make('envio-devuelto','Envío: se devolvió','Etiqueta al cliente y le avisa al equipo, para no despacharle otra vez sin confirmar.',[
                'n1'=>['trigger.shipping',60,140,['stage'=>'returned']],'n2'=>['action.tag',340,140,['operation'=>'add','tag'=>'devuelto']],'n3'=>['action.notify',620,140,['text'=>'El pedido {{pedido}} de {{nombre}} se devolvió. Guía: {{guia}} {{transportadora}}.']]],
                [['n1','main','n2'],['n2','main','n3']]),
        ];
    }
}

/** Pure rules of the drawn graph: normalizing, checking, walking and reading it as text. */
final class WorkflowGraph
{
    public const MAX_NODES=60;
    public const MAX_WAIT=30*86400;

    public static function sanitize(array $graph): array
    {
        $types=WorkflowCatalog::types();$nodes=[];$edges=[];
        foreach(is_array($graph['nodes']??null)?$graph['nodes']:[] as $node){
            if(!is_array($node)||count($nodes)>=self::MAX_NODES)continue;
            $id=is_string($node['id']??null)?$node['id']:'';$type=is_string($node['type']??null)?$node['type']:'';
            if(preg_match('/\A[a-z0-9_-]{1,24}\z/',$id)!==1||!isset($types[$type])||isset($nodes[$id]))continue;
            $nodes[$id]=['id'=>$id,'type'=>$type,'x'=>self::coordinate($node['x']??0),'y'=>self::coordinate($node['y']??0),
                'config'=>self::config($types[$type]['fields'],is_array($node['config']??null)?$node['config']:[])];
        }
        foreach(is_array($graph['edges']??null)?$graph['edges']:[] as $edge){
            if(!is_array($edge))continue;
            $from=(string)($edge['from']??'');$out=(string)($edge['out']??'main');$to=(string)($edge['to']??'');
            if(!isset($nodes[$from],$nodes[$to])||$from===$to||isset($edges["$from:$out"]))continue;
            if(!isset($types[$nodes[$from]['type']]['outputs'][$out])||str_starts_with($nodes[$to]['type'],'trigger.'))continue;
            $edges["$from:$out"]=['from'=>$from,'out'=>$out,'to'=>$to];
        }
        return ['version'=>1,'nodes'=>array_values($nodes),'edges'=>array_values($edges)];
    }

    private static function coordinate(mixed $value): int { return is_numeric($value)?max(0,min(20000,(int)round((float)$value))):0; }

    /** @param list<array> $fields */
    private static function config(array $fields,array $input): array
    {
        $out=[];
        foreach($fields as $field){
            $value=$input[$field['name']]??$field['default'];
            if(!is_scalar($value))$value=$field['default'];
            $out[$field['name']]=match($field['type']){
                'toggle'=>$value===true||$value===1||$value==='1'||$value==='true',
                'number'=>max($field['min'],min($field['max'],(int)$value)),
                'user'=>max(0,(int)$value),
                'select'=>isset($field['options'][(string)$value])?(string)$value:(string)$field['default'],
                'tag'=>Tags::normalize(self::text((string)$value))[0]??'',
                default=>$field['name']==='words'?implode(', ',self::words((string)$value)):mb_substr(self::text((string)$value),0,8000),
            };
        }
        return $out;
    }

    private static function text(string $value): string
    { return mb_check_encoding($value,'UTF-8')?trim((string)preg_replace('/[^\P{C}\n\t]/u','',str_replace("\r\n","\n",$value))):''; }

    /** @return list<string> */
    public static function words(string $value): array
    { return array_slice(array_values(array_filter(array_map(static fn(string $w):string=>mb_substr(trim($w),0,60),explode(',',self::text($value))),static fn(string $w):bool=>$w!=='')),0,50); }

    /** Accent and case insensitive; a word matches from its beginning, so «envío» finds «envíos» but «IVA» does not find «activa». */
    public static function contains(string $text,string $words): bool
    {
        $plain=static fn(string $v):string=>strtr(mb_strtolower($v),['á'=>'a','é'=>'e','í'=>'i','ó'=>'o','ú'=>'u','ü'=>'u','ñ'=>'n']);
        foreach(self::words($words) as $word)if(preg_match('/(?<![\p{L}\p{N}])'.preg_quote($plain($word),'/').'/u',$plain($text))===1)return true;
        return false;
    }

    public static function node(array $graph,string $id): ?array
    { foreach($graph['nodes']??[] as $node)if($node['id']===$id)return $node;return null; }

    public static function trigger(array $graph): ?array
    { foreach($graph['nodes']??[] as $node)if(str_starts_with($node['type'],'trigger.'))return $node;return null; }

    public static function next(array $graph,string $id,string $out='main'): ?string
    { foreach($graph['edges']??[] as $edge)if($edge['from']===$id&&$edge['out']===$out)return $edge['to'];return null; }

    /** Whether a run standing at this step can still answer the customer. */
    public static function canAnswer(array $graph,string $id): bool
    {
        for($queue=[$id],$seen=[];$queue!==[];){
            $at=array_pop($queue);$node=self::node($graph,$at);
            if($node===null||isset($seen[$at]))continue;
            if($node['type']==='action.reply'||$node['type']==='action.template')return true;
            $seen[$at]=true;foreach($graph['edges'] as $edge)if($edge['from']===$at)$queue[]=$edge['to'];
        }
        return false;
    }

    /** @return list<array{node:?string,field:?string,message:string}> empty means it can be activated */
    public static function problems(array $graph): array
    {
        $graph=self::sanitize($graph);$problems=[];
        $add=static function(?string $node,?string $field,string $message) use(&$problems):void{$problems[]=compact('node','field','message');};
        $triggers=array_values(array_filter($graph['nodes'],static fn(array $n):bool=>str_starts_with($n['type'],'trigger.')));
        if($triggers===[]){$add(null,null,'Agrega un disparador: es lo que hace que la automatización empiece.');return $problems;}
        foreach(array_slice($triggers,1) as $extra)$add($extra['id'],null,'Solo puede haber un disparador. Elimina este o crea otra automatización.');
        $start=$triggers[0];
        if(self::next($graph,$start['id'])===null)$add($start['id'],null,'Conecta el disparador con el primer paso.');
        // Depth-first walk from the trigger: finds unreachable steps and cycles.
        $state=[];$cycles=[];
        $walk=static function(string $id) use(&$walk,&$state,&$cycles,$graph):void{
            $state[$id]=1;
            foreach($graph['edges'] as $edge){
                if($edge['from']!==$id)continue;
                if(($state[$edge['to']]??0)===1)$cycles[$id]=true;
                elseif(!isset($state[$edge['to']]))$walk($edge['to']);
            }
            $state[$id]=2;
        };
        $walk($start['id']);
        foreach(array_keys($cycles) as $id)$add((string)$id,null,'Este paso vuelve a uno anterior y formaría un ciclo. Conéctalo a otro paso.');
        $actions=0;
        foreach($graph['nodes'] as $node){
            if(!isset($state[$node['id']])){if(!str_starts_with($node['type'],'trigger.'))$add($node['id'],null,'Este paso no está conectado. Conéctalo o elimínalo.');continue;}
            if(str_starts_with($node['type'],'action.'))$actions++;
            self::checkNode($node,$start['type'],$add);
        }
        if($actions===0)$add(null,null,'Agrega al menos una acción: responder, etiquetar, avisar…');
        return $problems;
    }

    private static function checkNode(array $node,string $trigger,callable $add): void
    {
        $config=$node['config'];$id=$node['id'];
        foreach(WorkflowCatalog::types()[$node['type']]['fields'] as $field){
            $name=$field['name'];$value=$config[$name];
            if($field['required']&&($value===''||($field['type']==='user'&&$value===0)))$add($id,$name,match($field['type']){
                'textarea'=>$node['type']==='action.notify'?'Escribe el aviso que recibirá el equipo.':'Escribe el mensaje que recibirá el cliente.',
                'tag'=>'Escribe una etiqueta con letras, números, guion o guion bajo.','template'=>'Elige una plantilla.','user'=>'Elige a quién avisar.',default=>'Completa «'.$field['label'].'».'});
            if($field['type']==='textarea'&&mb_strlen((string)$value)>Operator::MAX_TEXT)$add($id,$name,'El texto supera los 4.096 caracteres que acepta WhatsApp.');
            if(!($field['variables']??false))continue;
            preg_match_all('/\{\{\s*([^{}]*?)\s*\}\}/u',(string)$value,$found);
            foreach(array_unique($found[1]) as $token){
                if(!isset(WorkflowCatalog::variables()[$token]))$add($id,$name,'La variable {{'.$token.'}} no existe.');
                elseif(in_array($token,WorkflowCatalog::ORDER_VARIABLES,true)&&!in_array($trigger,WorkflowCatalog::ORDER_TRIGGERS,true))$add($id,$name,'La variable {{'.$token.'}} solo tiene valor cuando el disparador es un pedido.');
            }
        }
        if($node['type']==='action.template'&&$config['template']!==''&&preg_match('/\A[a-z0-9_]{1,128}:[a-z]{2,3}(?:_[A-Z]{2})?\z/',$config['template'])!==1)$add($id,'template','Elige una plantilla de la lista.');
        if($node['type']==='logic.wait'&&$config['amount']*WorkflowCatalog::UNITS[$config['unit']]>self::MAX_WAIT)$add($id,'amount','La espera puede durar 30 días como máximo.');
        if($node['type']!=='logic.if'||in_array($config['check'],WorkflowCatalog::PLAIN_CHECKS,true))return;
        $value=$config['value'];
        if($config['check']==='text_contains'&&self::words($value)===[])$add($id,'value','Escribe al menos una palabra.');
        if($config['check']==='has_tag'&&(Tags::normalize($value)[0]??'')==='')$add($id,'value','Escribe la etiqueta que quieres revisar.');
        if($config['check']==='mode_is'&&!isset(WorkflowCatalog::MODES[$value]))$add($id,'value','Elige quién atiende el chat.');
        if($config['check']==='order_total_over'&&!ctype_digit(str_replace('.','',$value)))$add($id,'value','Escribe un valor en pesos, por ejemplo 90000.');
        elseif($config['check']==='order_total_over'&&!in_array($trigger,WorkflowCatalog::ORDER_TRIGGERS,true))$add($id,'check','Esta condición solo funciona cuando el disparador es un pedido.');
    }

    /** One plain sentence for a step, used by the outline and by the simulation. */
    public static function describe(array $node): string
    {
        $c=$node['config'];$short=static fn(string $text):string=>mb_strlen($text)>120?mb_substr($text,0,117).'…':$text;
        $unit=static fn(int $n,string $u):string=>$n.' '.['minutes'=>$n===1?'minuto':'minutos','hours'=>$n===1?'hora':'horas','days'=>$n===1?'día':'días'][$u];
        return match($node['type']){
            'trigger.message'=>($c['words']===''?'Llega cualquier mensaje':'Llega un mensaje con: '.$c['words']).($c['first_only']?' (solo el primero del chat)':''),
            'trigger.conversation'=>'Empieza un chat nuevo',
            'trigger.waiting'=>'Un cliente lleva '.$c['minutes'].' minutos sin respuesta',
            'trigger.tag'=>'Una persona agrega la etiqueta «'.$c['tag'].'»',
            'trigger.order'=>'Un pedido pasa a «'.WorkflowCatalog::ORDER_STATUSES[$c['status']].'»',
            'trigger.shipping'=>'El envío: '.mb_strtolower(Shipping::STAGES[$c['stage']]),
            'logic.if'=>'¿'.WorkflowCatalog::CHECKS[$c['check']].(in_array($c['check'],WorkflowCatalog::PLAIN_CHECKS,true)?'':' «'.($c['check']==='mode_is'?(WorkflowCatalog::MODES[$c['value']]??$c['value']):$c['value']).'»').'?',
            'logic.wait'=>'Espera '.$unit($c['amount'],$c['unit']).($c['stop_on_reply']?'; se cancela si el cliente escribe':''),
            'action.reply'=>'Responde: «'.$short($c['text']).'»',
            'action.template'=>'Envía la plantilla «'.($c['template']===''?'sin elegir':explode(':',$c['template'])[0]).'»',
            'action.tag'=>($c['operation']==='add'?'Agrega':'Quita').' la etiqueta «'.$c['tag'].'»',
            'action.mode'=>'Pasa el chat a: '.mb_strtolower(WorkflowCatalog::MODES[$c['mode']]),
            'action.close'=>'Cierra el chat',
            'action.notify'=>'Avisa al equipo: «'.$short($c['text']).'»',
            default=>$node['type'],
        };
    }

    /** @return list<array{depth:int,branch:?string,node:string,text:string}> readable steps, depth first */
    public static function outline(array $graph): array
    {
        $graph=self::sanitize($graph);$out=[];$seen=[];$types=WorkflowCatalog::types();$start=self::trigger($graph);
        $visit=static function(string $id,int $depth,?string $branch) use(&$visit,&$out,&$seen,$graph,$types):void{
            $node=self::node($graph,$id);
            if(isset($seen[$id])){$out[]=['depth'=>$depth,'branch'=>$branch,'node'=>$id,'text'=>'Continúa en: '.self::describe($node)];return;}
            $seen[$id]=true;$out[]=['depth'=>$depth,'branch'=>$branch,'node'=>$id,'text'=>self::describe($node)];
            $outputs=$types[$node['type']]['outputs'];
            foreach($outputs as $key=>$label){$next=self::next($graph,$id,$key);if($next!==null)$visit($next,$depth+(count($outputs)>1?1:0),$label!==''?$label:null);}
        };
        if($start!==null)$visit($start['id'],0,null);
        return $out;
    }

    /** Fills variables. An empty one disappears with the space before it, so the sentence stays clean. */
    public static function render(string $text,array $values): string
    {
        $dropped=false;
        $out=(string)preg_replace_callback('/([ \t]*)\{\{\s*([a-z_]+)\s*\}\}/u',static function(array $m) use($values,&$dropped):string{
            $value=trim((string)($values[$m[2]]??''));if($value==='')$dropped=true;
            return $value===''?'':$m[1].$value;
        },$text);
        return trim($dropped?(string)preg_replace('/\A[\s,;:.]+/u','',$out):$out);
    }
}

/** Storage of automations and of their runs. */
final class WorkflowStore
{
    private const PENDING=['queued','running','waiting'];

    public function __construct(private Store $store) {}

    private function t(string $name): string { return $this->store->db->table($name); }

    private static function decode(array $row): array
    { $row['graph']=WorkflowGraph::sanitize(Store::decode((string)$row['graph']));$row['id']=(int)$row['id'];$row['revision']=(int)$row['revision'];return $row; }

    /** @return list<array> newest first, with the last run and the totals of the last 7 days */
    public function all(): array
    {
        $rows=array_map(self::decode(...),$this->store->db->all('SELECT * FROM '.$this->t('workflows').' ORDER BY updated_at DESC,id DESC LIMIT 200'));$stats=[];$last=[];
        foreach($this->store->db->all('SELECT workflow_id,COUNT(*) n,SUM(CASE WHEN status=? THEN 1 ELSE 0 END) failed,SUM(CASE WHEN status IN (?,?,?) THEN 1 ELSE 0 END) pending FROM '
            .$this->t('workflow_runs').' WHERE created_at>=? GROUP BY workflow_id',['failed',...self::PENDING,$this->store->clock->now()-7*86400]) as $row)$stats[(int)$row['workflow_id']]=$row;
        foreach($this->store->db->all('SELECT workflow_id,status,created_at FROM '.$this->t('workflow_runs').' WHERE id IN (SELECT MAX(id) FROM '.$this->t('workflow_runs').' GROUP BY workflow_id)') as $row)$last[(int)$row['workflow_id']]=$row;
        return array_map(static fn(array $row):array=>$row+['runs_7d'=>(int)($stats[$row['id']]['n']??0),'failed_7d'=>(int)($stats[$row['id']]['failed']??0),
            'pending'=>(int)($stats[$row['id']]['pending']??0),'last_status'=>$last[$row['id']]['status']??null,'last_at'=>isset($last[$row['id']])?(int)$last[$row['id']]['created_at']:null],$rows);
    }

    public function find(int $id): ?array
    { $row=$this->store->db->one('SELECT * FROM '.$this->t('workflows').' WHERE id=?',[$id]);return $row===null?null:self::decode($row); }

    /**
     * Runs $fn with the row held until it ends, so what was read is exactly what gets changed.
     * @throws \DomainException gone, or conflict when the stored revision is not the $expected one
     */
    private function holding(int $id,?int $expected,callable $fn): array
    {
        return $this->store->db->transaction(function() use($id,$expected,$fn):array{
            $row=$this->locked($id)??throw new \DomainException('gone');
            if($expected!==null&&$row['revision']!==$expected)throw new \DomainException('conflict');
            return $fn($row);
        });
    }

    /** The automation, held until the surrounding transaction ends; the worker takes it for each step and operators for each change. */
    public function locked(int $id): ?array
    { $row=$this->store->db->one('SELECT * FROM '.$this->t('workflows').' WHERE id=?'.($this->store->db->driver()==='mysql'?' FOR UPDATE':''),[$id]);return $row===null?null:self::decode($row); }

    /** Name, trigger and drawing as they are stored. */
    private function row(string $name,array $graph): array
    {
        $name=mb_substr(trim((string)preg_replace('/\s+/u',' ',strip_tags($name))),0,120)?:'Automatización sin nombre';
        return ['name'=>$name,'trigger_type'=>WorkflowGraph::trigger($graph)['type']??'','graph'=>Store::json($graph),'updated_at'=>$this->store->clock->now()];
    }

    /**
     * Creates one (null id) or writes over an existing one; see write().
     * @throws \DomainException gone or conflict
     */
    public function save(?int $id,string $name,array $graph,string $actor,int $userId=0,?int $expected=null): int
    {
        if($id!==null)return $this->write($id,$name,$graph,$actor,$expected)['id'];
        $graph=WorkflowGraph::sanitize($graph);$row=$this->row($name,$graph);
        $id=$this->store->db->insert('workflows',$row+['status'=>'inactive','active_since'=>0,'revision'=>1,'created_by'=>$userId?:null,'created_at'=>$row['updated_at']]);
        $this->store->audit($actor,'workflow.save','workflow',(string)$id,['steps'=>count($graph['nodes'])]);
        return $id;
    }

    /**
     * Drafts may be incomplete. An active automation saved with problems is turned off instead of running broken.
     * @return array the automation as this call left it, never a later write of someone else
     * @throws \DomainException gone, or conflict when the stored revision is not the $expected one
     */
    public function write(int $id,string $name,array $graph,string $actor,?int $expected=null): array
    {
        $graph=WorkflowGraph::sanitize($graph);
        return $this->holding($id,$expected,function(array $current) use($id,$name,$graph,$actor):array{
            $row=$this->row($name,$graph)+['revision'=>$current['revision']+1];
            if($current['status']==='active'&&WorkflowGraph::problems($graph)!==[])$row['status']='inactive';
            $this->store->db->update('workflows',$row,['id'=>$id]);
            if(isset($row['status']))$this->cancelPending($id,'paused');
            $this->store->audit($actor,'workflow.save','workflow',(string)$id,['steps'=>count($graph['nodes'])]);
            return ['graph'=>$graph]+$row+$current;
        });
    }

    /**
     * Turning on takes the revision that was reviewed; turning off never needs one.
     * @return list<array> problems that prevent it; empty when done
     * @throws \DomainException gone, or conflict when the stored revision is not the $expected one
     */
    public function setActive(int $id,bool $active,string $actor,?int $expected=null): array
    {
        return $this->holding($id,$expected,function(array $workflow) use($id,$active,$actor):array{
            if($active&&($problems=WorkflowGraph::problems($workflow['graph']))!==[])return $problems;
            $since=$active&&$workflow['status']!=='active'?['active_since'=>$this->store->clock->now()]:[];
            $this->store->db->update('workflows',$since+['status'=>$active?'active':'inactive','updated_at'=>$this->store->clock->now()],['id'=>$id]);
            if(!$active)$this->cancelPending($id,'paused');
            $this->store->audit($actor,$active?'workflow.activate':'workflow.pause','workflow',(string)$id);
            return [];
        });
    }

    public function delete(int $id,string $actor): bool
    {
        if($this->store->db->exec('DELETE FROM '.$this->t('workflows').' WHERE id=?',[$id])!==1)return false;
        $this->cancelPending($id,'deleted');$this->store->audit($actor,'workflow.delete','workflow',(string)$id);
        return true;
    }

    private function cancelPending(int $id,string $reason): void
    {
        foreach($this->store->db->all('SELECT * FROM '.$this->t('workflow_runs').' WHERE workflow_id=? AND status IN (?,?,?)',[$id,...self::PENDING]) as $run)$this->finish($run,'cancelled',$reason);
    }

    /** @return list<array> newest first, with the decoded path */
    public function runs(int $workflowId,int $limit=30): array
    {
        return array_map(static function(array $row):array{$row['log']=array_values(Store::decode((string)$row['log']));$row['context']=Store::decode((string)$row['context']);return $row;},
            $this->store->db->all('SELECT r.*,c.name contact_name FROM '.$this->t('workflow_runs').' r LEFT JOIN '.$this->t('contacts').' c ON c.id=r.contact_id WHERE r.workflow_id=? ORDER BY r.id DESC LIMIT '.max(1,min(200,$limit)),[$workflowId]));
    }

    /** @return list<array> */
    public function active(string $triggerType): array
    { return array_map(self::decode(...),$this->store->db->all('SELECT * FROM '.$this->t('workflows').' WHERE status=? AND trigger_type=? ORDER BY id',['active',$triggerType])); }

    /** Creates the run of one event; null when this automation already ran for it or has nothing after the trigger. */
    public function start(array $workflow,string $event,int $contactId,?int $conversationId,array $context=[]): ?array
    {
        $trigger=WorkflowGraph::trigger($workflow['graph']);$first=$trigger===null?null:WorkflowGraph::next($workflow['graph'],$trigger['id']);
        if($first===null)return null;
        $now=$this->store->clock->now();
        $id=$this->store->db->insert('workflow_runs',['workflow_id'=>$workflow['id'],'revision'=>$workflow['revision'],'event_key'=>'wf:'.$workflow['id'].':'.$event,'contact_id'=>$contactId,'conversation_id'=>$conversationId,
            'status'=>'queued','node'=>$first,'step'=>0,'resume_at'=>$now,'context'=>Store::json($context),'log'=>Store::json([['node'=>$trigger['id'],'out'=>'main','result'=>'started','at'=>$now]]),'created_at'=>$now,'updated_at'=>$now],true);
        return $id>0?$this->store->db->one('SELECT * FROM '.$this->t('workflow_runs').' WHERE id=?',[$id]):null;
    }

    /** Optimistic fence: only the pass that read this exact step may move the run forward. */
    public function advance(array &$run,array $set): bool
    {
        $set+=['updated_at'=>$this->store->clock->now(),'step'=>(int)$run['step']+1];
        foreach(['log','context'] as $key)if(is_array($set[$key]??null))$set[$key]=Store::json($set[$key]);
        $columns=array_keys($set);
        $moved=$this->store->db->exec('UPDATE '.$this->t('workflow_runs').' SET '.implode(',',array_map(static fn(string $c):string=>$c.'=?',$columns)).' WHERE id=? AND step=?',[...array_values($set),(int)$run['id'],(int)$run['step']])===1;
        if($moved)$run=array_merge($run,$set);
        return $moved;
    }

    public function finish(array $run,string $status,string $reason): bool
    {
        $log=Store::decode((string)$run['log']);$log[]=['node'=>(string)$run['node'],'out'=>null,'result'=>$reason,'at'=>$this->store->clock->now()];
        return $this->advance($run,['status'=>$status,'log'=>$log]);
    }
}

/** The run was moved, cancelled or erased by someone else while its step was working: whatever the step did is undone. */
final class RunLost extends \RuntimeException {}

/** Reacts to events, moves runs forward and simulates. Only the worker pass, which owns the lease, calls tick(). */
final class WorkflowEngine
{
    private WorkflowStore $flows;
    private ?\Closure $goOn=null;

    public function __construct(private Store $store,private Policy $policy,private Config $config,private Clock $clock,private ?WorkflowNotifier $notifier=null)
    { $this->flows=new WorkflowStore($store); }

    private function t(string $name): string { return $this->store->db->table($name); }

    /** While the worker is in its pass: whether there is still time, and the lease, for one more step. */
    public function pace(?\Closure $goOn): void { $this->goOn=$goOn; }

    /**
     * Runs inside the worker pass, right after the message is stored. True when an automation queued an answer to it.
     * Every message ends the waits that were there when it arrived; gone over again, it does not touch what began after it.
     * Only an ordinary one ($starts) starts automations.
     */
    public function onMessage(array $conversation,array $contact,int $messageId,string $text,bool $starts=true): bool
    {
        if($this->config->killSwitch())return false;
        $conversationId=(int)$conversation['id'];$contactId=(int)$contact['id'];$event='message:'.$messageId;
        $arrived=(int)($this->store->db->one('SELECT created_at FROM '.$this->t('messages').' WHERE id=?',[$messageId])['created_at']??$this->clock->now());
        foreach($this->store->db->all('SELECT * FROM '.$this->t('workflow_runs').' WHERE contact_id=? AND conversation_id=? AND status=?',[$contactId,$conversationId,'waiting']) as $run)
            if(($held=Store::decode((string)$run['context']))&&($held['stop_on_reply']??false)===true&&(isset($held['message_id'])?(int)$held['message_id']<$messageId:(int)$run['created_at']<=$arrived))$this->flows->finish($run,'cancelled','customer_replied');
        $first=(int)($this->store->db->one('SELECT COUNT(*) n FROM '.$this->t('messages').' WHERE conversation_id=? AND direction=?',[$conversationId,'in'])['n']??0)===1;
        foreach($starts?[...$this->flows->active('trigger.message'),...($first?$this->flows->active('trigger.conversation'):[])]:[] as $workflow){
            $config=WorkflowGraph::trigger($workflow['graph'])['config'];
            if(($config['first_only']??false)&&!$first)continue;
            if(($config['words']??'')!==''&&!WorkflowGraph::contains($text,$config['words']))continue;
            // A retried message finds the run of its first attempt and finishes it if it was left halfway.
            $run=$this->flows->start($workflow,$event,$contactId,$conversationId,['message_id'=>$messageId])
                ??$this->store->db->one('SELECT * FROM '.$this->t('workflow_runs').' WHERE event_key=? AND status IN (?,?)',['wf:'.$workflow['id'].':'.$event,'queued','running']);
            if($run!==null)$this->run($run);
        }
        // Read from what is stored, so a retry also sees an answer of the first attempt, even if its automation was turned off since.
        foreach($this->store->db->all('SELECT id,workflow_id,status,node,context FROM '.$this->t('workflow_runs').' WHERE contact_id=? AND event_key LIKE ?',[$contactId,'wf:%:'.$event]) as $run){
            if($this->store->db->one('SELECT id FROM '.$this->t('outbox').' WHERE intent_key LIKE ?',['wf:'.$run['id'].':%'])!==null)return true;
            // One cut short, by a fault or by the end of the turn, goes on by itself: if it can still answer, the AI must not do it in the meantime.
            $cut=in_array($run['status'],['queued','running'],true)||($run['status']==='waiting'&&isset(Store::decode((string)$run['context'])['tries']));
            if($cut&&WorkflowGraph::canAnswer($this->flows->find((int)$run['workflow_id'])['graph']??['nodes'=>[],'edges'=>[]],(string)$run['node']))return true;
        }
        return false;
    }

    /** A person tagged the contact. The worker advances the run. */
    public function onTag(int $contactId,string $tag): int
    {
        $tag=Tags::normalize($tag)[0]??'';$started=0;
        if($tag===''||$this->config->killSwitch()||$this->silenced($contactId))return 0;
        $conversation=$this->store->db->one('SELECT id FROM '.$this->t('conversations').' WHERE open_key=?',[$contactId]);
        foreach($this->flows->active('trigger.tag') as $workflow){
            if(WorkflowGraph::trigger($workflow['graph'])['config']['tag']!==$tag)continue;
            if($this->flows->start($workflow,'tag:'.$contactId.':'.$tag.':'.$this->clock->now(),$contactId,$conversation===null?null:(int)$conversation['id'])!==null)$started++;
        }
        return $started;
    }

    /** @param array{guide?:string,carrier?:string} $ship what is known of its shipping */
    public function onOrder(int $contactId,int $orderId,string $status,int $totalMinor,array $ship=[]): int
    { return $this->byOrder('trigger.order','status',$status,'order:'.$orderId.':'.$status,$contactId,['order_id'=>$orderId,'order_status'=>$status,'order_total_minor'=>$totalMinor,'guide'=>(string)($ship['guide']??''),'carrier'=>(string)($ship['carrier']??'')]); }

    /** Each time that a shipment enters a stage, also when it comes back to it; the turn tells one from another. @param array{guide:string,carrier:string,stage:string,turn:int} $ship */
    public function onShipping(int $contactId,int $orderId,array $ship,int $totalMinor,string $status=''): int
    { return $this->byOrder('trigger.shipping','stage',$ship['stage'],'shipping:'.$orderId.':'.$ship['turn'],$contactId,['order_id'=>$orderId,'order_status'=>$status,'order_total_minor'=>$totalMinor,'guide'=>$ship['guide'],'carrier'=>$ship['carrier']]); }

    private function byOrder(string $trigger,string $field,string $value,string $key,int $contactId,array $context): int
    {
        $started=0;
        if($this->config->killSwitch()||$this->silenced($contactId))return 0;
        $conversation=$this->store->db->one('SELECT id FROM '.$this->t('conversations').' WHERE open_key=?',[$contactId]);
        foreach($this->flows->active($trigger) as $workflow)
            if(WorkflowGraph::trigger($workflow['graph'])['config'][$field]===$value&&$this->flows->start($workflow,$key,$contactId,$conversation===null?null:(int)$conversation['id'],$context)!==null)$started++;
        return $started;
    }

    /** Whoever asked not to be contacted starts no automation, not even one that would only notify the team. */
    private function silenced(int $contactId): bool
    { $contact=$this->store->contactById($contactId);return $contact===null||$this->policy->isSuppressed($contact,'all'); }

    /** @return array{started:int,done:int,waiting:int,failed:int,cancelled:int} */
    public function tick(int $limit=20,?int $deadline=null,?\Closure $keepLease=null): array
    {
        $result=['started'=>0,'done'=>0,'waiting'=>0,'failed'=>0,'cancelled'=>0];
        if($this->config->killSwitch())return $result;
        $result['started']=$this->startWaiting();
        for($i=0;$i<$limit;$i++){
            if($i>0&&$deadline!==null&&$this->clock->now()>=$deadline)break;
            if($keepLease!==null&&!$keepLease())break;
            $run=$this->store->db->one('SELECT * FROM '.$this->t('workflow_runs').' WHERE status IN (?,?) OR (status=? AND resume_at<=?) ORDER BY resume_at,id LIMIT 1',['queued','running','waiting',$this->clock->now()]);
            if($run===null)break;
            $status=$this->run($run,fn():bool=>($deadline===null||$this->clock->now()<$deadline)&&($keepLease===null||$keepLease()));
            if(isset($result[$status]))$result[$status]++;
        }
        return $result;
    }

    /** One run per automation and unanswered message. Chats that were already late when it was activated are left alone. */
    private function startWaiting(): int
    {
        $now=$this->clock->now();$started=0;$key=$this->store->db->driver()==='mysql'?'CONCAT(?,m.id)':'?||m.id';
        foreach($this->flows->active('trigger.waiting') as $workflow){
            $seconds=60*(int)WorkflowGraph::trigger($workflow['graph'])['config']['minutes'];
            // m is the customer's last message: old enough to be late, but not already late when the automation was activated.
            for($after=0,$page=0,$rows=[];$page===0||(count($rows)===200&&$page<10);$page++)foreach($rows=$this->store->db->all('SELECT c.id,c.contact_id,m.id message_id FROM '.$this->t('conversations').' c JOIN '.$this->t('messages').' m ON m.conversation_id=c.id AND m.direction=?'
                .' WHERE m.created_at<=? AND m.created_at>=? AND NOT EXISTS(SELECT 1 FROM '.$this->t('messages').' z WHERE z.conversation_id=c.id AND z.direction=? AND z.id>m.id)'
                // Messages already attended (by their own key, never by time) leave their place, so every pass goes on with the next 200.
                .' AND NOT EXISTS(SELECT 1 FROM '.$this->t('workflow_runs').' r WHERE r.event_key='.$key.') AND '
                .Inbox::waitingSql($this->store->db).' AND c.id>? ORDER BY c.id LIMIT 200',['in',$now-$seconds,max($now-86400,(int)$workflow['active_since']-$seconds),'in','wf:'.$workflow['id'].':waiting:',$after]) as $row){
                $after=(int)$row['id'];
                if($this->policy->isSuppressed($this->store->contactById((int)$row['contact_id'])??[],'all'))continue;
                if($this->flows->start($workflow,'waiting:'.(int)$row['message_id'],(int)$row['contact_id'],(int)$row['id'],['message_id'=>(int)$row['message_id']])!==null)$started++;
            }
        }
        return $started;
    }

    /** Moves one run until it waits, ends or loses its turn. Every step is saved, and messages carry a unique key, so a crash never repeats one. */
    private function run(array $run,?\Closure $goOn=null): string
    {
        for($i=0;$i<=WorkflowGraph::MAX_NODES;$i++){
            // The first step of a run taken by tick() was already checked there; one that starts with a message is checked here.
            if(($i>0||$goOn===null)&&($turn=$goOn??$this->goOn)!==null&&!$turn())return 'running'; // the next pass goes on from here
            try{[$status,$run,$notice]=$this->store->db->transaction(fn():array=>$this->step($run));}
            catch(RunLost){return 'lost';}
            catch(\Throwable $e){
                $this->store->audit('system','workflow.error','workflow',(string)$run['workflow_id'],['class'=>get_class($e)]);
                return $this->tryLater($run);
            }
            // The e-mail leaves once the step is saved: a slow mail server holds nobody, and a failure is recorded without stopping the rest.
            if($notice!==null&&$this->notifier?->notify(...$notice)!==true){
                $log=Store::decode((string)$run['log']);$log[array_key_last($log)]['result']='notice_not_sent';$this->flows->advance($run,['log'=>$log]);
            }
            if($status!=='running')return $status;
        }
        $this->flows->finish($run,'failed','too_many_steps');
        return 'failed';
    }

    /** The broken step was undone. A passing fault (a lock, a lost connection) gets two more chances, a minute apart. */
    private function tryLater(array $run): string
    {
        $context=Store::decode((string)$run['context']);$context['tries']=(int)($context['tries']??0)+1;
        if($context['tries']>=3)return $this->flows->finish($run,'failed','internal_error')?'failed':'lost';
        return $this->flows->advance($run,['status'=>'waiting','context'=>$context,'resume_at'=>$this->clock->now()+60])?'waiting':'lost';
    }

    /**
     * One step with its automation held: a pause, an edit or a deletion happens before it (and then the run stops) or after it.
     * @return array{0:string,1:array,2:?array} the status, the run as it was left and the notice to e-mail once it is saved
     */
    private function step(array $run): array
    {
        $workflow=$this->flows->locked((int)$run['workflow_id']);
        $now=$this->store->db->one('SELECT status,step FROM '.$this->t('workflow_runs').' WHERE id=?',[(int)$run['id']]);
        if($now===null||(int)$now['step']!==(int)$run['step']||!in_array($now['status'],['queued','running','waiting'],true))throw new RunLost();
        $node=$workflow===null?null:WorkflowGraph::node($workflow['graph'],(string)$run['node']);
        $stop=$workflow===null?'deleted':($workflow['status']!=='active'?'paused':($node===null?'step_removed':$this->settled($run)));
        if($stop!==null){$this->flows->finish($run,'cancelled',$stop);return ['cancelled',$run,null];}
        $context=Store::decode((string)$run['context']);unset($context['stop_on_reply'],$context['tries']);
        $outcome=$this->leftToThePhone($node,$run,$context)?['result'=>'person_attending']:$this->execute($node,$run,$context,(int)$workflow['id']);
        if(isset($outcome['fail'])||isset($outcome['stop'])){
            $status=isset($outcome['fail'])?'failed':'cancelled';$this->flows->finish($run,$status,$outcome['fail']??$outcome['stop']);
            return [$status,$run,null];
        }
        if($outcome['own_mode']??false)$context['own_mode']=true;
        $out=$outcome['out']??'main';$next=WorkflowGraph::next($workflow['graph'],$node['id'],$out);
        $log=Store::decode((string)$run['log']);$log[]=['node'=>$node['id'],'out'=>$out,'result'=>$outcome['result'],'at'=>$this->clock->now()];
        $wait=$next!==null?(int)($outcome['wait']??0):0;
        $status=$next===null?'done':($wait>0?'waiting':'running');
        if($wait>0&&$node['config']['stop_on_reply'])$context['stop_on_reply']=true;
        if(!$this->flows->advance($run,['status'=>$status,'node'=>$next??$node['id'],'log'=>$log,'context'=>$context,'resume_at'=>$this->clock->now()+$wait]))throw new RunLost();
        return [$status,$run,$outcome['notice']??null];
    }

    /**
     * A chat taken from the phone is not written to, closed or handed back by an automation; its other steps go on.
     * Notices about an order that started afterwards still leave.
     */
    private function leftToThePhone(array $node,array $run,array $context): bool
    {
        $writes=in_array($node['type'],['action.reply','action.template'],true);
        if(!$writes&&!in_array($node['type'],['action.close','action.mode'],true))return false;
        if($writes&&($context['phone_held']??false)!==true&&preg_match('/:(order|shipping):/',(string)$run['event_key'])===1)return false;
        return $this->store->heldByPhone((int)$run['contact_id']);
    }

    /** A run for a waiting customer looks again at every step: the reason why it has nothing left to do, if any. */
    private function settled(array $run): ?string
    {
        if(!str_contains((string)$run['event_key'],':waiting:'))return null;
        $chat=(int)$run['conversation_id'];$message=(int)(Store::decode((string)$run['context'])['message_id']??0);
        if((int)$run['step']===0){
            if(($this->store->conversationById($chat)['status']??'')!=='open')return 'already_answered';
            // The customer wrote again before the turn came: the wait starts over with that message.
            if($this->store->db->one('SELECT id FROM '.$this->t('messages').' WHERE conversation_id=? AND direction=? AND id>?',[$chat,'in',$message])!==null)return 'customer_replied';
        }
        return $this->store->db->one('SELECT r.id FROM '.$this->t('messages').' r LEFT JOIN '.$this->t('outbox').' o ON o.id=r.outbox_id WHERE r.conversation_id=? AND r.id>? AND r.author IN (?,?) AND COALESCE(o.status,r.status) NOT IN (?,?,?)',
            [$chat,$message,'human','phone','failed','blocked','cancelled'])!==null?'already_answered':null;
    }

    /** @return array{out?:string,result?:string,wait?:int,own_mode?:bool,notice?:array,fail?:string,stop?:string} */
    private function execute(array $node,array $run,array $context,int $workflowId): array
    {
        $contact=$this->store->contactById((int)$run['contact_id']);
        if($contact===null)return ['stop'=>'contact_not_found'];
        $config=$node['config'];$actor='workflow:'.$workflowId;
        $conversation=$run['conversation_id']===null?null:$this->store->conversationById((int)$run['conversation_id']);
        switch($node['type']){
            case 'logic.if':$yes=self::evaluate($config,$this->facts($contact,$conversation,$context));return ['out'=>$yes?'yes':'no','result'=>$yes?'yes':'no'];
            case 'logic.wait':return ['result'=>'waited','wait'=>$config['amount']*WorkflowCatalog::UNITS[$config['unit']]];
            case 'action.reply':
                return $this->send($run,$node,$contact,$conversation,$context,'service','text',WorkflowGraph::render($config['text'],self::values($contact,$context)));
            case 'action.template':
                [$name,$language]=explode(':',$config['template'],2)+[1=>''];
                $template=$this->store->db->one('SELECT purpose,status FROM '.$this->t('templates').' WHERE name=? AND language=?',[$name,$language]);
                if($template===null||$template['status']!=='APPROVED')return ['fail'=>'template_not_approved'];
                if(!TemplateAllowlist::fromWordPress()->allowed($name,$language))return ['fail'=>'template_not_allowed'];
                $params=array_map(fn(string $line):string=>WorkflowGraph::render($line,self::values($contact,$context)),$config['params']===''?[]:explode("\n",$config['params']));
                $purpose=in_array($template['purpose'],['utility','marketing','authentication'],true)?$template['purpose']:'utility';
                $body=['name'=>$name,'language'=>['code'=>$language]]+($params===[]?[]:['components'=>[['type'=>'body','parameters'=>array_map(static fn(string $p):array=>['type'=>'text','text'=>$p===''?'-':mb_substr($p,0,1024)],$params)]]]);
                return $this->send($run,$node,$contact,$conversation,$context,$purpose,'template','Plantilla «'.$name.'»'.($params===[]?'':': '.implode(' · ',$params)),$body);
            case 'action.tag':
                $tags=Tags::normalize((string)($contact['tags']??''));
                $tags=$config['operation']==='remove'?Tags::remove($tags,$config['tag']):Tags::add($tags,$config['tag']);
                $this->store->db->update('contacts',['tags'=>implode(',',$tags),'updated_at'=>$this->clock->now()],['id'=>(int)$contact['id']]);
                $this->store->audit($actor,'contact.tag.'.$config['operation'],'contact',(string)$contact['id'],['tag'=>$config['tag']]);
                return ['result'=>$config['operation']==='remove'?'tag_removed':'tag_added'];
            case 'action.mode':
                if($conversation===null)return ['fail'=>'no_conversation'];
                if(LoopGuard::held($this->store,$conversation))return ['result'=>'mode_human']; // it already belongs to a person, and only a person gives it back
                $this->store->setMode((int)$conversation['id'],$config['mode'],$config['mode']==='human'&&$config['assignee']>0?$config['assignee']:null,$actor);
                return ['result'=>'mode_'.$config['mode'],'own_mode'=>true];
            case 'action.close':
                if($conversation===null)return ['fail'=>'no_conversation'];
                $this->store->closeConversation((int)$conversation['id'],$actor);
                return ['result'=>'closed'];
            case 'action.notify':
                return ['result'=>'notified','notice'=>[$config['user'],'WhatsApp: un chat necesita atención',WorkflowGraph::render($config['text'],['nombre'=>$contact['name']?:'Un cliente']+self::values($contact,$context)),(int)($conversation['id']??0)]];
        }
        return ['fail'=>'unknown_step'];
    }

    /** Queues one message for the Dispatcher and shows it in the chat; both or neither. */
    private function send(array $run,array $node,array $contact,?array $conversation,array $context,string $purpose,string $kind,string $body,?array $template=null): array
    {
        if($body==='')return ['fail'=>'empty_text'];
        if($kind==='text'&&mb_strlen($body)>Operator::MAX_TEXT)return ['fail'=>'text_too_long']; // a variable can make it grow
        if($conversation===null||$conversation['status']!=='open')$conversation=$this->store->conversation((int)$contact['id']);
        $key='wf:'.(int)$run['id'].':'.$node['id'];
        if($this->store->db->one('SELECT id FROM '.$this->t('outbox').' WHERE intent_key=?',[$key])!==null)return ['result'=>'queued'];
        if($conversation['mode']==='paused')return ['stop'=>'chat_paused'];
        $loops=!str_contains((string)$run['event_key'],':order:'); // a notice about an order is not part of a conversation between two bots
        if($loops&&LoopGuard::held($this->store,$conversation))return ['stop'=>'loop_stopped'];
        // An automation started by the customer's message does not talk over the person who attends, unless it was the one that called them.
        if($conversation['mode']==='human'&&str_contains((string)$run['event_key'],':message:')&&($context['own_mode']??false)!==true)return ['result'=>'person_attending'];
        if($loops&&LoopGuard::tripped($this->store,$conversation)){LoopGuard::handOff($this->store,(int)$conversation['id']);return ['stop'=>'loop_stopped'];}
        $open=$this->windowOpen($contact);
        if($kind==='text'&&!$open)return ['fail'=>'outside_service_window'];
        [$allowed,$reason]=$this->policy->canSend($contact,$purpose,$open);
        if(!$allowed&&$reason!=='outside_attention_window')return ['fail'=>$reason]; // closed hours only delay the message
        $payload=['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>$kind]+($kind==='text'?['text'=>['preview_url'=>false,'body'=>$body]]:['template'=>$template]);
        $this->store->db->transaction(function() use($key,$contact,$conversation,$context,$purpose,$kind,$payload,$body):void{
            $row=$this->store->enqueue($key,(int)$contact['id'],$purpose,$kind,$payload,'workflow',isset($context['order_id'])?(int)$context['order_id']:null,(int)$conversation['id']);
            if($row['created']===true)$this->store->addMessage($conversation,'out',$kind,$body,'workflow',null,null,(int)$row['id'],'queued');
        });
        return ['result'=>'queued'];
    }

    private function windowOpen(array $contact): bool
    { $last=(int)($contact['last_inbound_at']??0);return $last>0&&$this->clock->now()-$last<Dispatcher::SERVICE_WINDOW_SECONDS; }

    private function facts(array $contact,?array $conversation,array $context): array
    {
        $text='';
        if(isset($context['message_id']))$text=(string)($this->store->db->one('SELECT body FROM '.$this->t('messages').' WHERE id=?',[(int)$context['message_id']])['body']??'');
        elseif($conversation!==null)$text=(string)($this->store->db->one('SELECT body FROM '.$this->t('messages').' WHERE conversation_id=? AND direction=? ORDER BY id DESC LIMIT 1',[(int)$conversation['id'],'in'])['body']??'');
        return ['text'=>$text,'tags'=>(string)($contact['tags']??''),'within_hours'=>$this->policy->withinAttentionWindow(),'window_open'=>$this->windowOpen($contact),'mode'=>(string)($conversation['mode']??''),
            'is_new'=>(int)($this->store->db->one('SELECT COUNT(*) n FROM '.$this->t('conversations').' WHERE contact_id=?',[(int)$contact['id']])['n']??0)<=1,'order_total_minor'=>(int)($context['order_total_minor']??0)];
    }

    private static function evaluate(array $config,array $facts): bool
    {
        return match($config['check']){
            'text_contains'=>WorkflowGraph::contains($facts['text'],$config['value']),
            'has_tag'=>Tags::matches($facts['tags'],$config['value']),
            'mode_is'=>$facts['mode']===$config['value'],
            'order_total_over'=>$facts['order_total_minor']>100*(int)str_replace('.','',$config['value']),
            default=>(bool)$facts[$config['check']],
        };
    }

    private static function values(array $contact,array $context): array
    {
        $name=trim((string)($contact['name']??''));
        return ['nombre'=>$name,'primer_nombre'=>explode(' ',$name)[0],'pedido'=>(string)($context['order_id']??''),
            'estado_pedido'=>isset($context['order_status'])?mb_strtolower(WorkflowCatalog::ORDER_STATUSES[$context['order_status']]??''):'',
            'total_pedido'=>isset($context['order_total_minor'])?'$'.number_format($context['order_total_minor']/100,0,',','.'):'','guia'=>(string)($context['guide']??''),'transportadora'=>(string)($context['carrier']??'')];
    }

    /**
     * Walks the graph with a sample and explains each step. Reads and writes nothing.
     * @param array $sample text, name, tags, mode, within_hours, window_open, is_new, order_id, order_status, order_total
     * @return list<array{node:string,out:?string,status:string,detail:string}>
     */
    public function simulate(array $graph,array $sample): array
    {
        $graph=WorkflowGraph::sanitize($graph);$node=WorkflowGraph::trigger($graph);$steps=[];
        if($node===null)return [];
        $total=100*(int)($sample['order_total']??0);
        $facts=['text'=>(string)($sample['text']??''),'tags'=>(string)($sample['tags']??''),'within_hours'=>(bool)($sample['within_hours']??true),'window_open'=>(bool)($sample['window_open']??true),
            'mode'=>(string)($sample['mode']??'ai'),'is_new'=>(bool)($sample['is_new']??true),'order_total_minor'=>$total];
        $order=in_array($node['type'],WorkflowCatalog::ORDER_TRIGGERS,true)?['order_id'=>(int)($sample['order_id']??1042),'order_status'=>$node['config']['status']??'processing','order_total_minor'=>$total,'guide'=>'240000000000','carrier'=>'Interrapidísimo']:[];
        $values=self::values(['name'=>(string)($sample['name']??'')],$order);$byMessage=in_array($node['type'],['trigger.message','trigger.conversation'],true);$elapsed=$node['type']==='trigger.waiting'?60*$node['config']['minutes']:0;
        if($node['type']==='trigger.message'&&$node['config']['words']!==''&&!WorkflowGraph::contains($facts['text'],$node['config']['words']))
            return [['node'=>$node['id'],'out'=>null,'status'=>'stop','detail'=>'Con ese mensaje no empieza: no contiene ninguna de las palabras.']];
        if($node['type']==='trigger.order'&&($sample['order_status']??$node['config']['status'])!==$node['config']['status'])
            return [['node'=>$node['id'],'out'=>null,'status'=>'stop','detail'=>'Con ese estado del pedido no empieza.']];
        for($i=0;$node!==null&&$i<=WorkflowGraph::MAX_NODES;$i++){
            $out='main';$config=$node['config'];$text=WorkflowGraph::describe($node);
            if($node['type']==='action.reply'||$node['type']==='action.template'){
                $said=$node['type']==='action.reply'?WorkflowGraph::render($config['text'],$values):null;
                $silent=match(true){$said===''=>'el mensaje quedaría vacío',mb_strlen((string)$said)>Operator::MAX_TEXT=>'el mensaje superaría los 4.096 caracteres',$facts['mode']==='paused'=>'el chat está en pausa',
                    $facts['mode']==='human'&&$byMessage=>'una persona atiende el chat',$said!==null&&!$facts['window_open']=>'ya pasaron 24 horas desde el último mensaje del cliente',default=>null};
                if($silent!==null){
                    $goesOn=$silent==='una persona atiende el chat';$steps[]=['node'=>$node['id'],'out'=>$goesOn?'main':null,'status'=>$goesOn?'ok':'stop','detail'=>'No respondería: '.$silent.'.'];
                    if(!$goesOn)return $steps;
                    $next=WorkflowGraph::next($graph,$node['id']);$node=$next===null?null:WorkflowGraph::node($graph,$next);continue;
                }
            }
            if($node['type']==='logic.if'){$out=self::evaluate($config,$facts)?'yes':'no';$text.=$out==='yes'?' Sí.':' No.';}
            $detail=match($node['type']){
                'logic.wait'=>'Esperaría '.mb_substr($text,7),
                'action.reply'=>'Respondería: «'.WorkflowGraph::render($config['text'],$values).'»',
                'action.notify'=>'Avisaría al equipo: «'.WorkflowGraph::render($config['text'],['nombre'=>$values['nombre']?:'Un cliente']+$values).'»',
                default=>$text,
            };
            if($node['type']==='action.tag')$facts['tags']=implode(',',$config['operation']==='remove'?Tags::remove(Tags::normalize($facts['tags']),$config['tag']):Tags::add(Tags::normalize($facts['tags']),$config['tag']));
            if($node['type']==='action.mode'){$facts['mode']=$config['mode'];$byMessage=false;}
            if($node['type']==='logic.wait'&&($elapsed+=$config['amount']*WorkflowCatalog::UNITS[$config['unit']])>=Dispatcher::SERVICE_WINDOW_SECONDS)$facts['window_open']=false;
            $steps[]=['node'=>$node['id'],'out'=>$out,'status'=>'ok','detail'=>$detail];
            $next=WorkflowGraph::next($graph,$node['id'],$out);$node=$next===null?null:WorkflowGraph::node($graph,$next);
        }
        return $steps;
    }
}
