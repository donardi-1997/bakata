<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Words, times and states for the operator screens. No HTML, no WordPress, no internal codes in its output. */
final class Presenter
{
    private const DAYS=['Domingo','Lunes','Martes','Miércoles','Jueves','Viernes','Sábado'];
    private const MONTHS=['enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre','octubre','noviembre','diciembre'];
    private const NB="\u{00A0}";

    public function __construct(private int $now,private \DateTimeZone $zone) {}

    public static function fromConfig(Config $config,int $now): self
    {
        try{$zone=new \DateTimeZone((string)$config->get('timezone'));}catch(\Throwable){$zone=new \DateTimeZone('America/Bogota');}
        return new self($now,$zone);
    }

    public function local(int $at): \DateTimeImmutable { return (new \DateTimeImmutable('@'.$at))->setTimezone($this->zone); }

    /** 6:41 p. m. */
    public function time(int $at): string
    { $d=$this->local($at);return $d->format('g:i').self::NB.($d->format('a')==='am'?'a':'p').'.'.self::NB.'m.'; }

    /** Whole calendar days between that moment and today, in the store's time zone. */
    private function daysAgo(int $at): int
    { return (int)$this->local($at)->setTime(0,0)->diff($this->local($this->now)->setTime(0,0))->format('%r%a'); }

    public function listTime(int $at): string
    {
        $days=$this->daysAgo($at);
        return match(true){$days<=0=>$this->time($at),$days===1=>'Ayer',$days<7=>self::DAYS[(int)$this->local($at)->format('w')],default=>$this->local($at)->format('d/m/y')};
    }

    public function day(int $at): string
    {
        $days=$this->daysAgo($at);if($days<=0)return 'Hoy';if($days===1)return 'Ayer';
        $d=$this->local($at);$year=$d->format('Y');
        return self::DAYS[(int)$d->format('w')].', '.$d->format('j').' de '.self::MONTHS[(int)$d->format('n')-1].($year===$this->local($this->now)->format('Y')?'':' de '.$year);
    }

    /** lunes 29 de diciembre, 8:30 a. m.: for dates to come. */
    public function date(int $at): string
    {
        $d=$this->local($at);
        return mb_strtolower(self::DAYS[(int)$d->format('w')]).' '.$d->format('j').' de '.self::MONTHS[(int)$d->format('n')-1].', '.$this->time($at);
    }

    /** hoy, 6:41 p. m. · ayer, 9:00 a. m. · 12/11/26, 3:05 p. m. */
    public function moment(int $at): string
    {
        $days=$this->daysAgo($at);
        return (match(true){$days===0=>'hoy',$days===1=>'ayer',$days===-1=>'mañana',default=>$this->local($at)->format('d/m/y')}).', '.$this->time($at);
    }

    public static function duration(int $seconds): string
    {
        $minutes=intdiv(max(0,$seconds),60);$hours=intdiv($minutes,60);
        if($minutes<1)return 'menos de 1 min';
        if($hours<1)return $minutes.self::sp('min');
        if($hours<2)return $hours.self::sp('h').($minutes%60>0?' '.($minutes%60).self::sp('min'):'');
        return $hours<48?$hours.self::sp('h'):intdiv($hours,24).self::sp('días');
    }
    private static function sp(string $unit): string { return ' '.$unit; }

    /** Meta's 24 h window for free text. @return array{open:bool,left:int,tone:string,text:string} */
    public function window(?int $lastInbound): array
    {
        if($lastInbound===null||$lastInbound<=0)return ['open'=>false,'left'=>0,'tone'=>'muted','text'=>'Este cliente todavía no ha escrito. Solo se le puede enviar una plantilla aprobada.'];
        $ends=$lastInbound+Dispatcher::SERVICE_WINDOW_SECONDS;$left=$ends-$this->now;
        if($left<=0)return ['open'=>false,'left'=>0,'tone'=>'muted','text'=>'Pasaron más de 24 h desde su último mensaje ('.$this->moment($lastInbound).'). Meta solo permite enviarle una plantilla aprobada.'];
        return ['open'=>true,'left'=>$left,'tone'=>$left<=4*3600?'warning':'success','text'=>'Puedes responder hasta '.$this->moment($ends).' (quedan '.self::duration($left).').'];
    }

    private static function reason(?string $code): string
    {
        return match($code){
            'outside_service_window'=>'pasaron más de 24 h desde su último mensaje','suppressed'=>'el cliente pidió no recibir mensajes','no_consent'=>'el cliente no ha autorizado publicidad',
            'kill_switch'=>'el interruptor de emergencia está activo','budget'=>'se alcanzó el monto mensual que elegiste','frequency_cap'=>'ya recibió un mensaje publicitario hoy',
            'contact_not_found'=>'el contacto ya no existe','operator_not_sent'=>'marcaste que no llegó','sender_failure'=>'hubo un error al enviarlo','media_missing'=>'el archivo ya no está guardado',default=>'',
        };
    }

    /** @param array{state:string,error:?string,next_attempt_at:int} $delivery @return array{label:string,tone:string,icon:string,detail:string} */
    public static function delivery(array $delivery,bool $live): array
    {
        $say=static fn(string $label,string $tone,string $icon,string $detail=''):array=>compact('label','tone','icon','detail');$error=$delivery['error']??null;
        return match($delivery['state']){
            'draft'=>$say('Borrador de la IA','accent','spark','no enviado'),
            'queued'=>match(true){
                !$live=>$say('En cola','warning','clock','el envío real está apagado, el cliente no lo ha recibido'),
                $error==='outside_attention_window'=>$say('Programado','muted','clock','sale cuando abra el horario de atención'),
                $error==='daily_cap'=>$say('En espera','muted','clock','se alcanzó el tope diario configurado'),
                default=>$say('En cola','muted','clock')},
            'sending'=>$say('Enviando','muted','clock'),'retry'=>$say('Reintentando','warning','clock','Meta no respondió bien, se reintenta solo'),
            'sent'=>$say('Enviado','muted','check'),'delivered'=>$say('Entregado','muted','checks'),'read'=>$say('Leído','success','checks'),
            'blocked'=>$say('No se envió','error','alert',self::reason($error)),
            'failed'=>$say('No se envió','error','alert',self::reason($error)?:'Meta lo rechazó'),
            'ambiguous'=>$say('Sin confirmar','warning','alert','no sabemos si llegó'),'cancelled'=>$say('Cancelado','muted','alert'),
            default=>$say('Registrado','muted','check'),
        };
    }

    public static function author(array $message,?string $operator=null): string
    {
        if($message['direction']==='in')return 'Cliente';
        return match((string)$message['author']){'agent'=>'IA','workflow'=>'Automatización','campaign'=>'Campaña','human'=>$operator??'Equipo','phone'=>'Desde el celular',default=>'Bakatá'};
    }

    /** What arrived, in a word; the files themselves are rendered by AdminViews. */
    public static function media(string $type): string
    {
        return ['image'=>'Imagen','audio'=>'Audio','video'=>'Video','document'=>'Documento','sticker'=>'Sticker','location'=>'Ubicación','contacts'=>'Contacto compartido','reaction'=>'Reacción',
            'order'=>'Pedido desde el catálogo','button'=>'Respuesta con botón','interactive'=>'Respuesta interactiva','template'=>'Plantilla','system'=>'Aviso de WhatsApp','revoked'=>'Se eliminó este mensaje','album'=>'Álbum'][$type]??'Mensaje que el panel no puede mostrar';
    }

    public static function initials(?string $name): string
    {
        $words=preg_split('/[^\p{L}\p{N}]+/u',trim((string)$name),-1,PREG_SPLIT_NO_EMPTY)?:[];
        return $words===[]?'?':mb_strtoupper(mb_substr($words[0],0,1).(count($words)>1?mb_substr($words[1],0,1):''));
    }

    /** Never the full phone nor Meta's internal id. */
    public static function identity(array $contact): string
    {
        if(($contact['phone_last4']??null)!==null&&$contact['phone_last4']!=='')return '•••• '.$contact['phone_last4'];
        return ($contact['username']??null)!==null&&$contact['username']!==''?'@'.$contact['username']:'Número oculto';
    }

    /** @return array{label:string,tone:string} */
    public static function templateStatus(string $status): array
    {
        return match(strtoupper($status)){'APPROVED'=>['label'=>'Aprobada','tone'=>'success'],'PENDING','IN_APPEAL'=>['label'=>'En revisión','tone'=>'warning'],'REJECTED'=>['label'=>'Rechazada','tone'=>'error'],
            'PAUSED'=>['label'=>'Pausada por Meta','tone'=>'warning'],'DISABLED'=>['label'=>'Desactivada por Meta','tone'=>'error'],default=>['label'=>'Sin estado','tone'=>'muted']};
    }
    public static function templateCategory(string $category): string
    { return ['UTILITY'=>'Servicio','MARKETING'=>'Publicidad','AUTHENTICATION'=>'Código de verificación'][strtoupper($category)]??'Sin categoría'; }
    public static function templateQuality(string $quality): string
    { return ['GREEN'=>'Alta','YELLOW'=>'Media','RED'=>'Baja'][strtoupper($quality)]??'Sin datos'; }

    /** @return array{label:string,tone:string} */
    public static function runStatus(string $status): array
    {
        return match($status){'done'=>['label'=>'Completada','tone'=>'success'],'waiting'=>['label'=>'En espera','tone'=>'warning'],'queued','running'=>['label'=>'En curso','tone'=>'primary'],
            'failed'=>['label'=>'Se detuvo','tone'=>'error'],default=>['label'=>'Cancelada','tone'=>'muted']};
    }

    /** What happened at one step of an automation run. */
    public static function runResult(string $code): string
    {
        return ['started'=>'Empezó','yes'=>'Siguió por «Sí»','no'=>'Siguió por «No»','waited'=>'Empezó la espera','queued'=>'Mensaje en cola','tag_added'=>'Etiqueta agregada','tag_removed'=>'Etiqueta quitada','mode_human'=>'Pasó a una persona',
            'mode_ai'=>'Pasó a la IA','mode_paused'=>'Chat pausado','closed'=>'Chat cerrado','notified'=>'Aviso enviado','already_answered'=>'Se canceló: una persona ya lo atendió','person_attending'=>'No respondió: una persona atiende el chat','chat_paused'=>'Se detuvo: el chat está en pausa','text_too_long'=>'El mensaje superó los 4.096 caracteres que acepta WhatsApp','customer_replied'=>'El cliente escribió y se canceló la espera','paused'=>'Se pausó la automatización','deleted'=>'Se eliminó la automatización',
            'step_removed'=>'El paso ya no existe porque se editó la automatización','loop_stopped'=>'Se detuvo: demasiadas respuestas automáticas seguidas, el chat pasó a una persona','template_not_approved'=>'Meta no tiene aprobada la plantilla','template_not_allowed'=>'La plantilla no está permitida en Plantillas',
            'no_conversation'=>'El cliente no tiene un chat abierto','notice_not_sent'=>'No se pudo enviar el correo','empty_text'=>'El mensaje quedó vacío'][$code]??(self::reason($code)!==''?'No se envió: '.self::reason($code):'Error interno');
    }
}
