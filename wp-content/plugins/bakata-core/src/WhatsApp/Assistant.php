<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Answers customers with the facts of the shop. It invents nothing: what the shop does not publish or the operator has
 * not written goes to a person. The last messages of the chat are its only memory.
 */
final class Assistant implements AgentProvider
{
    /** Why a chat waits for a person, as the team reads it. */
    public const REASONS=['customer_requested'=>'pidió hablar con una persona','complaint'=>'tiene un reclamo','order_cancel'=>'quiere cancelar un pedido','order_change'=>'quiere corregir un pedido','product_problem'=>'recibió algo dañado o equivocado','delivery_problem'=>'tiene un problema con la entrega','return_request'=>'quiere un cambio o una devolución',
        'order_by_chat'=>'quiere hacer el pedido por el chat','web_problem'=>'no logra comprar en la página','wholesale'=>'pregunta por compras al por mayor','unknown_turns'=>'el asistente no logró entenderle','language'=>'escribe en otro idioma'];
    private const VERIFY='Para mostrarte el pedido necesito confirmar que eres tú.';
    private const LOST='No te entendí bien.';
    private const UNSURE='No tengo ese dato.';
    private const NUMBER='Si tienes el número de pedido, escríbelo por aquí.';
    /** What the customer reads when a person has to solve it. */
    private const CASES=[
        'customer_requested'=>'Claro. Te paso con una persona del equipo.',
        'complaint'=>'Lamento lo que pasó. Le paso tu caso a una persona del equipo para que lo revise. '.self::NUMBER,
        'web_problem'=>'Disculpa el inconveniente. Te paso con una persona del equipo para ayudarte a terminar la compra.',
        'order_change'=>'Para corregir la dirección u otro dato de un pedido te ayuda una persona del equipo. Escribe el número de pedido y qué hay que cambiar.',
        'order_cancel'=>'Para cancelar un pedido te ayuda una persona del equipo. Ya le paso tu mensaje. '.self::NUMBER,
        'product_problem'=>'Siento mucho lo que pasó. Envíanos por aquí una foto y el número de pedido; una persona del equipo lo revisa y te responde.',
        'delivery_problem'=>'Le paso tu caso a una persona del equipo para que lo revise con la transportadora. '.self::NUMBER,
        'return_request'=>'Te ayuda una persona del equipo con el cambio o la devolución. Cuéntanos el número de pedido y el motivo.',
        'wholesale'=>'Para compras al por mayor te ayuda una persona del equipo. Escribe el producto y cuántas unidades necesitas.',
        'order_by_chat'=>'Claro, una persona del equipo te toma el pedido por aquí.'];

    /** @param list<array{id:string,keywords:list<string>,answer:string}> $faq answers written by the operator */
    public function __construct(private Shop $shop,private OrderActions $orders,private Store $store,private Config $config,private array $faq=[]) { $this->sales=new Sales($shop); }

    private Sales $sales;

    /** @return array{text:string,tool:?string,handoff:string} an empty text means that nothing has to be said */
    public function answer(array $context,string $input,array $facts): array
    {
        $type=(string)($context['type']??'text');$typed=in_array($type,['text','button','interactive'],true);
        $text=!$typed&&$input==='['.$type.']'?'':$this->sales->read($input);$past=$this->past($context,$input);
        if($text==='')return $this->say($typed||in_array($type,['sticker','reaction'],true)?'':$this->unseen($type));
        [$written,$covers]=$this->written($text);$why=Meaning::forPerson($text,$input);
        if($why!==''){
            $rules=$why==='return_request'?trim((string)$this->config->get('policy_returns')):'';
            return $this->person($why,implode("\n\n",array_filter([self::CASES[$why],$rules,$why==='customer_requested'?'':$written])));
        }
        if(Meaning::has($text,'\b(?:telefono|celular|direccion|correo|cedula) de (?!(?:la|una|el|un|tu|su|mi|contacto|atencion|ustedes|entrega|envio|servicio|la tienda)\b)[a-z]{3,}'))return $this->say('No comparto datos de otras personas. Si es tu pedido, con gusto te muestro su estado.');
        if(Meaning::has($text,'\b(?:eres|es|sos|hablo con|estoy hablando con) (?:un |una )?(?:robot|bot|maquina|chatbot|ia|persona(?: real)?|humano)\b|\bcon quien hablo|\bquien (?:eres|te creo|me atiende)'))return $this->say('Soy el asistente virtual de '.$this->shop->about()['name'].'. Si prefieres hablar con una persona, escribe *asesor*.');
        $order=$this->order($context,$input,$text,$past);if($order!==null)return $written!==''?['text'=>$order['text']."\n\n".$written]+$order:$order;

        $last=$past[0]??null;$asked=static fn(string $question):bool=>$last!==null&&$last['shop']&&str_ends_with($last['text'],$question);
        $yes=Meaning::has($text,'^(?:si+|sip|claro|dale|ok|okay|okey|bueno|listo|de una|hagale|por favor|eso|perfecto|aja|correcto)(?: (?:si|claro|dale|por favor|gracias|quiero|senor|senora|listo|hagale|de una|me interesa))*$');
        if($yes&&$asked(Sales::OFFER))return $this->person('customer_requested','Listo. Te paso con una persona del equipo.');
        if(Meaning::has($text,'\bno me interesa|\bno (?:muchas )?gracias|\bno por ahora|\bdespues (?:te |les |le )?(?:aviso|escribo|miro)|\blo (?:voy a )?pens|\b(?:te|les|le) aviso\b'))return $this->say('Listo. Si necesitas algo más, aquí estoy.');
        if(Meaning::has($text,'\b(?:do|does|can|how|what|ship|price|you|the|are|have|much|want|please)\b.*\b(?:do|does|can|how|what|ship|price|you|the|are|have|much|want|please|to)\b'))return $this->person('language','Por ahora solo atiendo en español. Una persona del equipo te ayuda. / I only speak Spanish; a person from our team will help you.');

        if(!$typed&&!$this->sales->knows($text))return $this->say($this->unseen($type));
        $topics=$yes&&($asked(Sales::CLOSE)||$asked(Sales::FITS)||$asked(Sales::WHICH)||$asked(Sales::WHICH_ONE))?['buy']:Meaning::topics($text);
        $ad=(string)($context['ad']??'');$asking=str_contains($input,'?');$apart=$this->apart($input);
        [$parts,$question]=$this->sales->about($apart[0]??$text,$apart===null?$topics:Meaning::topics($apart[0]),$past,$ad,$asking,$asked(Sales::OFFER));
        if($apart!==null){
            // The other question is about the product that was just recommended, unless it names another.
            [$more,$next]=$this->sales->about($apart[1],Meaning::topics($apart[1]),[['shop'=>true,'text'=>implode("\n",$parts),'at'=>$this->store->clock->now()],...$past],$ad,$asking,false);
            $parts=[...$parts,...$more];$question=$question===Sales::OFFER?$question:$next;
        }
        // What the operator wrote answers its own subject, or everything when it is about something else, like a city.
        $left=$written===''?$topics:($covers===[]?[]:array_diff($topics,$covers));
        [$rules,$unsure]=$this->general($text,str_contains(implode('',$parts),'Medios de pago: ')?array_diff($left,['payment']):$left);$parts=array_values(array_unique(array_filter([...$parts,$written,...$rules])));
        if($parts!==[])return $this->say(($this->greets($text)&&!$this->talked($past)?'¡Hola! ':'').rtrim(implode("\n\n",array_slice($parts,0,4))."\n\n".($unsure||$question===Sales::OFFER?Sales::OFFER:$question)),'catalog');
        return $this->courtesy($context,$text,$topics,$past,$asked(Sales::OFFER));
    }

    /** @return array{text:string,tool:?string,handoff:string} */
    private function say(string $text,?string $tool=null): array { return ['text'=>$text,'tool'=>$tool,'handoff'=>'']; }
    /** A request for a recommendation and another question about a product, in one message; null when it is not both. @return array{0:string,1:string}|null */
    private function apart(string $input): ?array
    {
        $pick=$rest=[];
        foreach(preg_split('/\R+|(?<=[?!.])\s+|(?=¿)/u',$input,-1,PREG_SPLIT_NO_EMPTY)?:[] as $part){
            $said=$this->sales->read($part);if($said==='')continue;
            if(!Meaning::has($said,Meaning::PICK)&&str_contains($part,'?')&&array_diff(Meaning::topics($said),Meaning::GENERAL)!==[])$rest[]=$said;else $pick[]=$said;
        }
        $pick=implode(' ',$pick);
        return $rest!==[]&&Meaning::has($pick,Meaning::PICK)&&$this->sales->knows($pick)?[$pick,implode(' ',$rest)]:null;
    }

    private function greets(string $text): bool { return Meaning::has($text,'^(?:hola|holi|buen|buenas|buenos|hey|saludos|hi|hello|que mas|que tal)\b'); }
    private function talked(array $past): bool { foreach($past as $m)if($m['shop'])return true;return false; }

    private function unseen(string $type): string
    {
        return match($type){
            'audio'=>'Por ahora no puedo escuchar audios. ¿Me lo escribes? Si prefieres hablar con una persona, escribe *asesor*.',
            'location'=>'Por ahora no puedo leer ubicaciones. Escríbeme qué necesitas, o escribe *asesor* y te ayuda una persona.',
            default=>'Por ahora no puedo ver fotos ni archivos. Escríbeme el nombre del producto o qué necesitas. Si es sobre un pedido, escribe *asesor* y una persona lo revisa.'};
    }

    // ---------------------------------------------------------------- What a person has to solve

    /** From here the chat waits for a person, and says when they attend if nobody is there now. */
    private function person(string $why,string $text): array
    { return ['text'=>$text.($this->config->get('attention_window')==='colombia'&&!(new Policy($this->store,$this->config,$this->store->clock))->withinAttentionWindow()?' Atendemos '.$this->hours().'; te responde apenas abramos.':''),'tool'=>null,'handoff'=>$why]; }

    private function hours(): string
    {
        $at=static function(string $t):string{[$h,$m]=array_map('intval',explode(':',$t));return (($h+11)%12+1).':'.sprintf('%02d',$m).($h<12?' a. m.':' p. m.');};
        return 'de lunes a viernes de '.$at((string)$this->config->get('attention_start')).' a '.$at((string)$this->config->get('attention_end')).' y los sábados de '.$at((string)$this->config->get('attention_saturday_start')).' a '.$at((string)$this->config->get('attention_saturday_end'));
    }

    // ---------------------------------------------------------------- The chat itself

    /** What was said before in this chat during the last day. @return list<array{shop:bool,text:string,at:int}> newest first */
    private function past(array $context,string $input): array
    {
        $rows=array_reverse($this->store->history((int)($context['conversation_id']??0),20));$out=[];$drafts=$this->config->get('auto_reply')===true;
        if($rows!==[]&&$rows[0]['direction']==='in'&&in_array((string)$rows[0]['body'],[$input,''],true))array_shift($rows);
        // A draft that nobody sent was never read by the customer.
        foreach($rows as $row)if((string)$row['body']!==''&&(int)$row['created_at']>$this->store->clock->now()-86400&&($drafts||$row['status']!=='suggested'))$out[]=['shop'=>$row['direction']==='out','text'=>trim((string)$row['body']),'at'=>(int)$row['created_at']];
        return $out;
    }

    private function courtesy(array $context,string $text,array $topics,array $past,bool $offered): array
    {
        if(Meaning::has($text,'\bgracias|\bmuy amable|\bte agradezco')&&!Meaning::has($text,'\d')&&count(Words::content($text))<=2)return $this->say('¡Con gusto! Si necesitas algo más, aquí estoy.');
        if(Meaning::has($text,'^(?:no|nop|tranquilo|asi esta bien)\b.{0,15}$'))return $this->say($offered?'Listo. Si necesitas algo más, aquí estoy.':'');
        if(Meaning::has($text,'^(?:si+|sip|claro|dale|ok|okay|okey|listo|vale|bueno|perfecto|super|genial|excelente|ya|aja|(?:ja|je|ji){2,}\w*)(?: (?:si|ok|listo|senor|senora))?$'))return $this->say('');
        if(($this->greets($text)&&count(Words::content($text))<=1)||in_array('info',$topics,true))return $this->say(($this->talked($past)?'':'¡Hola! Soy el asistente virtual de '.$this->shop->about()['name'].'. ').'¿Qué producto buscas? También te ayudo con envíos, pagos, cambios y el estado de tu pedido.');
        if($offered)return $this->person('customer_requested','Listo. Te paso con una persona del equipo.');
        if($this->lost($context)+1>=(int)$this->config->get('faq_auto_handoff_after'))return $this->person('unknown_turns','No logro ayudarte con eso, y no quiero hacerte perder tiempo. Te paso con una persona del equipo.');
        return $this->say(substr_count($text,' ')>=2||Meaning::has($text,'^(?:y )?(?:a|en|para|hasta|desde) [a-z]{3,}')?self::UNSURE.' '.Sales::OFFER:self::LOST.' Puedo ayudarte con productos, precios, envíos, cambios y el estado de tu pedido. Si prefieres hablar con una persona, escribe *asesor*.');
    }

    /** How many of the last answers said that it did not understand. Drafts count too: the customer is waiting all the same. */
    private function lost(array $context): int
    {
        $n=0;
        foreach(array_reverse($this->store->history((int)($context['conversation_id']??0),20)) as $row)if($row['direction']==='out'){
            if((int)$row['created_at']<=$this->store->clock->now()-86400||preg_match('/^(?:'.preg_quote(self::LOST,'/').'|'.preg_quote(self::UNSURE,'/').')/',trim((string)$row['body']))!==1)break;$n++;
        }
        return $n;
    }

    // ---------------------------------------------------------------- Orders

    /** State of an order. The number alone proves nothing: it needs two proofs, and they may arrive in several messages. */
    private function order(array $context,string $input,string $text,array $past): ?array
    {
        $waits=static fn(?array $m):bool=>$m!==null&&$m['shop']&&str_starts_with($m['text'],self::VERIFY);$waiting=$waits($past[0]??null);
        $claims=$this->claims($input,$text,$waiting);$number=$this->number($text,$waiting);
        $about=Meaning::has($text,'\bmi (?:pedido|paquete|compra|orden|envio)\b|\b(?:el|del|tu|su|un) (?:pedido|paquete)\b|\b(?:pedido|orden)\b.{0,14}\d|\bguia\b|\brastre|\bseguimiento|\bya (?:me |nos )?(?:lo |la )?(?:despacharon|enviaron|mandaron|entregaron)\b|\bestado del?\b')
            &&!Meaning::has($text,'\b(?:hacer|hago|realizar|montar|quiero|confirmar) (?:un|el|mi) pedido|\bun pedido\b(?!.*\b(?:hice|ayer|hace)\b)');
        if(Meaning::has($text,Meaning::PAYS)||(!$about&&!($waiting&&($claims!==[]||$number!==null))))return null;
        // What was already said in this chat about the same question.
        foreach($past as $i=>$m)if(!$m['shop']&&$m['at']>$this->store->clock->now()-1800){$old=$this->sales->read($m['text']);$answered=$waits($past[$i+1]??null);$number??=$this->number($old,$answered);$claims+=$this->claims($m['text'],$old,$answered);}
        $contact=is_array($context['contact']??null)?$context['contact']:[];$phone=$contact===[]?null:$this->store->phoneOf($contact);
        if($number===null)$number=$phone===null?null:($this->shop->ordersOf($phone)[0]??null);
        if($number===null)return $this->say(self::VERIFY.' Escríbeme el número de pedido y el correo o el apellido con el que compraste.','order');
        if($claims===[])return $this->say(self::VERIFY.' Escríbeme el correo o el apellido con el que compraste.','order');
        $result=$this->orders->summaryAuthorized($number,$contact,$claims);
        if(!$result['ok'])return $this->say($result['reason']==='too_many_attempts'?'Van varios intentos sin coincidir. Espera 15 minutos, o escribe *asesor* y te ayuda una persona.':self::VERIFY.' Esos datos no coinciden con un pedido tuyo. Revisa el número de pedido, el correo y el apellido, o escribe *asesor* y te ayuda una persona.','order');
        $state=$this->state($result['order']);
        return in_array($result['order']['stage'],['problem','returned'],true)&&!in_array($result['order']['status'],['cancelled','refunded'],true)?['tool'=>'order']+$this->person('delivery_problem',$state):$this->say($state,'order');
    }

    /** Proofs written by the customer. Only the answer to our question may be a name without saying so. */
    private function claims(string $input,string $text,bool $answers): array
    {
        $claims=SecureOrderLookup::claims($input);
        $name='[a-z]{3,}(?: [a-z]{2,}){0,3}';$full='((?:(?:de|del|la|las|los) ){0,2}'.$name.')'; // "de la Hoz"
        if(!isset($claims['last_name'])&&preg_match('/\b(?:(?:a nombre de|mi nombre es|mi apellido es) '.$full.'|soy ('.$name.'))$/',$text,$m)===1)$claims['last_name']=$m[2]??$m[1];
        if($claims===[]&&$answers&&preg_match('/^(?:es )?'.$full.'$/',$text,$m)===1&&Words::content($text)!==[]&&Meaning::topics($text)===[]&&!Meaning::has($text,'^(?:no|si|ya)\b'))$claims['last_name']=$m[1];
        return $claims;
    }

    private function number(string $text,bool $alone): ?int
    { return preg_match('/\b(?:pedido|orden|compra)s?(?: (?:es|numero|no|n|el|la|la numero|el numero|es el|es la))* ?#? ?(\d{1,12})\b|#(\d{1,12})\b'.($alone?'|^(?:es |el |numero )*(\d{1,12})(?: .*)?$':'').'/',$text,$m)===1?(int)(array_values(array_filter(array_slice($m,1),static fn(string $x):bool=>$x!==''))[0]??0)?:null:null; }

    private function state(array $order): string
    {
        $id='Tu pedido #'.$order['id'];$name=(string)$order['status_name'];$guide=$order['tracking']!==null?' Guía: '.$order['tracking'].($order['carrier']!==''?' ('.$order['carrier'].')':'').'.':($order['carrier']!==''?' Transportadora: '.$order['carrier'].'.':'');
        $stage=in_array($order['status'],['cancelled','refunded','failed','pending','on-hold'],true)?'':(string)$order['stage'];
        // A guide is a label on the parcel: only its stage says that it left.
        if(isset(Shipping::STAGES[$stage])&&!($stage==='guide'&&$order['status']==='completed'))return match($stage){
            'guide'=>$id.' ya tiene guía de envío.'.$guide,'transit'=>$id.' va en camino.'.$guide,
            'office'=>$id.' está en una oficina de la transportadora para que lo recojas.'.$guide.' Si no puedes ir, escribe *asesor*.',
            'problem'=>'La transportadora reportó una novedad con la entrega de tu pedido #'.$order['id'].'.'.$guide.' Una persona del equipo lo revisa contigo; cuéntanos la dirección y a qué hora te lo podemos llevar.',
            'delivered'=>$id.' figura como entregado.'.$guide.' Si no lo recibiste, escribe *asesor* y lo revisamos.',
            'returned'=>$id.' no se pudo entregar y viene de regreso.'.$guide.' Una persona del equipo te ayuda por aquí.'};
        return match((string)$order['status']){
            'processing'=>$order['dispatched']?$id.' ya tiene guía de envío. Escribe *asesor* y una persona te la da.':$id.' está en preparación. Todavía no tiene guía de envío.',
            'completed'=>$id.' figura como completado.'.$guide.' Si no lo recibiste, escribe *asesor* y lo revisamos.',
            'on-hold'=>$id.' está en espera de confirmación.','pending'=>$id.' está pendiente de pago.',
            'cancelled'=>$id.' está cancelado.','refunded'=>$id.' figura como reembolsado. Si no ves el dinero, escribe *asesor* y lo revisamos.','failed'=>'El pago de tu pedido #'.$order['id'].' no se completó.',
            default=>$name!==''?$id.': '.$name.'.'.$guide:$id.' está en proceso.'.$guide};
    }

    // ---------------------------------------------------------------- Shipping, payments, returns, hours and what the operator wrote

    /** @return array{0:list<string>,1:bool} what to say, and whether a person has to confirm something */
    private function general(string $text,array $topics): array
    {
        $out=[];$unsure=false;$asks=static fn(string $t):bool=>in_array($t,$topics,true);$own=fn(string $key):string=>trim((string)$this->config->get($key));
        $rule=static function(string $mine,string $else) use(&$out,&$unsure):void{$out[]=$mine!==''?$mine:$else;$unsure=$unsure||$mine==='';};
        $seller=$this->seller();
        if($asks('trust'))$out[]='Entiendo la duda. '.($seller!==''?$seller.' ':'').'Compras directamente en '.$this->shop->about()['url'].($this->shop->about()['on_delivery']?' y puedes pagar contra entrega: pagas cuando recibes el pedido.':'.').' Si quieres hablar con una persona, escribe *asesor*.';
        if($asks('payment'))$out[]=$own('policy_payment')!==''?$own('policy_payment'):$this->sales->payments($text);
        if($asks('shipping'))$rule($own('policy_shipping'),'El costo y el tiempo de envío dependen de la ciudad; una persona del equipo te los confirma.');
        if($asks('returns'))$rule($own('policy_returns'),'Las condiciones de cambios, devoluciones y garantía te las confirma una persona del equipo.');
        if($asks('hours'))$out[]=$this->config->get('attention_window')==='colombia'?'Atendemos '.$this->hours().'. En la tienda puedes comprar a cualquier hora.':'Puedes escribirnos y comprar en la tienda a cualquier hora.';
        if($asks('place'))$rule('','Vendemos por internet en '.$this->shop->about()['url'].'. Si necesitas una dirección o recoger un pedido, una persona del equipo te lo confirma.');
        if($asks('invoice')&&$seller!==''&&Meaning::has($text,'\bnit\b|\brut\b|razon social'))$out[]=$seller;
        elseif($asks('invoice'))$rule('','La factura y los comprobantes te los da una persona del equipo.');
        return [$out,$unsure];
    }

    /** Who sells, as the operator wrote it in Ajustes; '' unless both name and tax number are there. */
    private function seller(): string
    {
        $name=trim((string)$this->config->get('seller_name'));$nit=trim((string)$this->config->get('seller_nit'));$contact=trim((string)$this->config->get('seller_contact'));
        return $name===''||$nit===''?'':'Vende '.$name.', NIT '.$nit.'.'.($contact!==''?' Para consultas y reclamos: '.$contact.'.':'');
    }

    /** The frequent answer of the operator whose words appear in the message, or '', and the subjects of its words. @return array{0:string,1:list<string>} */
    private function written(string $text): array
    {
        $best=['',[]];$most=0;$words=explode(' ',$text);
        foreach($this->faq as $entry){
            $n=0;foreach($entry['keywords'] as $key){$key=Words::plain((string)$key);if($key!==''&&(preg_match('/\b'.preg_quote($key,'/').'(?:s|es)?\b/',$text)===1||array_filter($words,static fn(string $w):bool=>Words::likeness($w,$key)>.9)!==[]))$n++;}
            if($n>$most){$most=$n;$best=[(string)$entry['answer'],Meaning::topics(Words::plain(implode(' ',$entry['keywords'])))];}
        }
        return $best;
    }
}
