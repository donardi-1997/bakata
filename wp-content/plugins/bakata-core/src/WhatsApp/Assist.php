<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Deterministic intent and complaint classifier. No AI, no network, no side
 * effects: it returns labels only. Commercial facts are never produced here.
 */
final class IntentEngine
{
    public const INTENTS=['greeting','catalog','price','stock','order_status','shipping','payment','returns',
        'complaint','human_handoff','opt_out','unknown'];
    public const COMPLAINT_CATEGORIES=['delivery','product','payment','service'];

    private const RULES=[
        'opt_out'=>['baja','stop','cancelar suscripcion','no quiero recibir','desuscribir'],
        'human_handoff'=>['hablar con persona','hablar con una persona','hablar con humano','persona real','asesor','agente humano','atencion humana','operador'],
        'complaint'=>['reclamo','queja','no llego','nunca llego','defectuoso','danado','roto','mal estado','cobro',
            'cobre','error en','demora','retraso','pesimo','terrible','no funciona'],
        'order_status'=>['pedido','orden','guia','rastreo','seguimiento','donde esta mi','envio de mi'],
        'shipping'=>['envio','entrega','domicilio','cuanto tarda','tiempo de entrega','transportadora'],
        'returns'=>['devolucion','garantia','cambio','reembolso','retracto'],
        'payment'=>['pago','pagar','contra entrega','tarjeta','transferencia','factura'],
        'price'=>['precio','cuanto cuesta','cuanto vale','valor','descuento','promocion'],
        'stock'=>['stock','disponible','disponibilidad','hay unidades','talla','color'],
        'catalog'=>['catalogo','producto','productos','busco','quiero ver','modelo'],
        'greeting'=>['hola','buenas','buenos dias','buenas tardes','buenas noches','hey'],
    ];

    /** @return array{intent:string,category:?string,priority:string,order_ref:?string,text_length:int} */
    public function classify(string $text): array
    {
        $clean=mb_substr(trim(strip_tags($text)),0,4096);
        $fold=$this->fold($clean);
        if($fold==='')return ['intent'=>'unknown','category'=>null,'priority'=>'normal','order_ref'=>null,'text_length'=>0];
        // Score every rule, then break ties by business priority. "Quiero pagar
        // contra entrega" matches both payment and shipping; payment must win.
        $priority=['complaint'=>10,'human_handoff'=>9,'opt_out'=>8,'order_status'=>7,'payment'=>6,
            'shipping'=>5,'returns'=>4,'price'=>3,'stock'=>2,'catalog'=>1,'greeting'=>0];
        $intent='unknown';$best=-1;$bestPriority=-1;
        foreach(self::RULES as $candidate=>$phrases){
            $score=0;foreach($phrases as $phrase)if(str_contains($fold,$phrase))$score++;
            if($score>0&&($score>$best||($score===$best&&$priority[$candidate]>$bestPriority))){
                $intent=$candidate;$best=$score;$bestPriority=$priority[$candidate];
            }
        }
        $category=null;$priority='normal';
        if($intent==='complaint'){
            $category=$this->complaintCategory($fold);
            $priority=$this->containsAny($fold,['fraude','no autorizado','cobro doble','cobro indebido','estafa'])?'urgent':'high';
        }
        if($intent==='human_handoff')$priority='high';
        return ['intent'=>$intent,'category'=>$category,'priority'=>$priority,
            'order_ref'=>$this->orderReference($clean),'text_length'=>mb_strlen($clean)];
    }

    private function complaintCategory(string $fold): string
    {
        if($this->containsAny($fold,['no llego','nunca llego','demora','retraso','transportadora','entrega']))return 'delivery';
        if($this->containsAny($fold,['cobro','cobre','pago','tarjeta','factura','reembolso']))return 'payment';
        if($this->containsAny($fold,['defectuoso','danado','roto','mal estado','no funciona','producto']))return 'product';
        return 'service';
    }

    /** Order number is a reference, never identity proof. */
    private function orderReference(string $text): ?string
    {
        return preg_match('/\b(?:pedido|orden)\s*#?\s*(\d{1,12})\b/iu',$text,$m)===1?$m[1]:null;
    }

    private function containsAny(string $fold,array $phrases): bool
    {
        foreach($phrases as $phrase)if(str_contains($fold,$phrase))return true;
        return false;
    }

    private function fold(string $text): string
    {
        $text=strtr($text,['á'=>'a','é'=>'e','í'=>'i','ó'=>'o','ú'=>'u','ü'=>'u','ñ'=>'n',
            'Á'=>'a','É'=>'e','Í'=>'i','Ó'=>'o','Ú'=>'u','Ü'=>'u','Ñ'=>'n']);
        return mb_strtolower(preg_replace('/\s+/u',' ',trim($text))??'', 'UTF-8');
    }
}

/**
 * Deterministic commercial context: purchase stage, explicit budget and
 * objections. It only reads what the customer wrote; it never infers a
 * discount, availability or benefit.
 */
final class SalesContext
{
    public const STAGES=['greeting','exploring','evaluating','objection','ready','post_sale','unknown'];

    /** @return array{stage:string,budget_minor:?int,objections:list<string>} */
    public function analyze(string $text): array
    {
        $fold=mb_strtolower(trim(strip_tags(mb_substr($text,0,4096))));
        $objections=[];
        $rules=[
            'price'=>['muy caro','costoso','caro','precio alto','no tengo presupuesto'],
            'availability'=>['no hay','agotado','sin stock','no está disponible','no esta disponible'],
            'trust'=>['no confío','no confio','desconfío','desconfio','es seguro','garantía','garantia'],
            'shipping'=>['tarda mucho','cuánto tarda','cuanto tarda','envío costoso','envio costoso'],
        ];
        foreach($rules as $objection=>$phrases)foreach($phrases as $phrase)if(str_contains($fold,$phrase)){$objections[]=$objection;break;}
        $stage='unknown';
        $order=[
            'post_sale'=>['pedido','orden','devolución','devolucion','garantía','garantia','llegó','llego','reembolso'],
            'ready'=>['lo quiero','quiero comprar','cómo compro','como compro','cómo pago','como pago','checkout','finalizar compra','enlace de pago','link de pago'],
            'objection'=>['por qué tan caro','por que tan caro','es confiable','no confío','no confio','tarda mucho','no hay','agotado'],
            'evaluating'=>[' vs ','comparar','comparación','comparacion','diferencia entre','cuál es mejor','cual es mejor'],
            'exploring'=>['busco','quiero ver','muéstrame','muestrame','tienes','estoy buscando','necesito'],
            'greeting'=>['hola','buenas','buenos días','buenos dias','buenas tardes'],
        ];
        foreach($order as $candidate=>$phrases){
            if($objections!==[]&&$candidate==='evaluating')continue;
            foreach($phrases as $phrase)if(str_contains($fold,$phrase)){$stage=$candidate;break 2;}
        }
        if($objections!==[]&&in_array($stage,['unknown','exploring','evaluating','greeting'],true))$stage='objection';
        return ['stage'=>$stage,'budget_minor'=>self::budget($text),'objections'=>array_values(array_unique($objections))];
    }

    /** Explicit budget only: currency marker, "presupuesto/hasta" or "N mil". COP major units become minor. */
    public static function budget(string $text): ?int
    {
        if(preg_match('/(?:presupuesto|hasta|tengo|m[aá]ximo)\s*(?:es|de|:)?\s*\$?\s*([\d.,]{3,15})/iu',$text,$m)===1
            ||preg_match('/\$\s*([\d.,]{3,15})/u',$text,$m)===1){
            $raw=preg_replace('/[.,](?=\d{3}\b)/','',$m[1])??$m[1];
            $digits=preg_replace('/\D+/','',$raw)??'';
            if($digits==='')return null;
            $value=(int)$digits;
            if(preg_match('/\d\s*mil\b/iu',$text)===1)$value*=1000;
            return $value>0&&$value<=10_000_000_000?$value*100:null;
        }
        if(preg_match('/([\d.,]{2,12})\s*mil\b/iu',$text,$m)===1){
            $digits=preg_replace('/\D+/','',$m[1])??'';
            $value=(int)$digits*1000;
            return $value>0&&$value<=10_000_000_000?$value*100:null;
        }
        return null;
    }
}

/** Answers only from explicitly configured text; an empty catalog yields null (escalate). */
final class FaqResponder
{
    /** @var list<array{id:string,keywords:list<string>,answer:string}> */
    private array $entries=[];

    /** @param list<array{id?:mixed,keywords?:mixed,answer?:mixed}> $entries */
    public function __construct(array $entries=[])
    {
        foreach($entries as $entry){
            if(!is_array($entry))continue;
            $id=preg_replace('/[^a-z0-9_-]/','',mb_strtolower((string)($entry['id']??'')))??'';
            $answer=trim(strip_tags((string)($entry['answer']??'')));
            $keywords=[];
            foreach((array)($entry['keywords']??[]) as $keyword){
                $keyword=mb_strtolower(trim(strip_tags((string)$keyword)));
                if($keyword!==''&&mb_strlen($keyword)<=60)$keywords[]=$keyword;
            }
            if($id===''||$answer===''||$keywords===[]||mb_strlen($answer)>1000)continue;
            $this->entries[]=['id'=>$id,'keywords'=>array_values(array_unique($keywords)),'answer'=>$answer];
        }
    }

    public function answer(string $text): ?array
    {
        $fold=mb_strtolower(trim(strip_tags($text)));
        $best=null;$bestScore=0;
        foreach($this->entries as $entry){
            $score=0;foreach($entry['keywords'] as $keyword)if(str_contains($fold,$keyword))$score++;
            if($score>$bestScore){$best=$entry;$bestScore=$score;}
        }
        return $best===null?null:['id'=>$best['id'],'text'=>$best['answer']];
    }

    public function count(): int { return count($this->entries); }
}

/**
 * Recommends only from authorized catalog facts. Missing stock, price, name
 * or a non-approved link means the candidate is dropped, never invented.
 */
final class GroundedRecommender
{
    public function __construct(private Config $config) {}

    /** @param list<array<string,mixed>> $candidates @return list<array<string,mixed>> */
    public function recommend(array $candidates,array $purchasedSkus=[],int $limit=3,?int $maxPriceMinor=null): array
    {
        $limit=max(1,min(3,$limit));$base=$this->baseHost();$out=[];
        foreach($candidates as $item){
            $sku=mb_substr(trim((string)($item['sku']??'')),0,80);
            $name=mb_substr(trim(strip_tags((string)($item['name']??''))),0,120);
            $price=(int)($item['price_minor']??0);
            $url=(string)($item['url']??'');
            if($sku===''||in_array($sku,$purchasedSkus,true)||($item['in_stock']??false)!==true||$price<=0||$name==='')continue;
            if($maxPriceMinor!==null&&$price>$maxPriceMinor)continue;
            // A supplied link must be https on the approved host; otherwise the
            // candidate is untrusted and dropped. Missing links are allowed.
            if($url!==''){
                if($base===null||preg_match('#\Ahttps://#',$url)!==1||parse_url($url,PHP_URL_HOST)!==$base)continue;
                $link=$url;
            } else {
                $link=null;
            }
            $out[]=['sku'=>$sku,'name'=>$name,'price_minor'=>$price,'in_stock'=>true,'url'=>$link,
                'currency'=>mb_substr((string)($item['currency']??''),0,8),
                'stock_quantity'=>is_int($item['stock_quantity']??null)?$item['stock_quantity']:null,
                'source'=>($item['source']??'catalog')==='intelligence'?'intelligence':'catalog',
                'observed'=>($item['observed']??false)===true,
                'commercial_authorized'=>($item['commercial_authorized']??false)===true];
            if(count($out)===$limit)break;
        }
        return $out;
    }

    private function baseHost(): ?string
    {
        $base=(string)$this->config->get('catalog_base_url');
        return $base===''?null:(parse_url($base,PHP_URL_HOST)?:null);
    }
}

/** Durable, sanitized FAQ configuration. Secrets are never stored here. */
final class FaqCatalog
{
    public const OPTION='bakata_bcc_faq';
    public const MAX_ENTRIES=50;

    /** @var list<array{id:string,keywords:list<string>,answer:string}> */
    private array $entries;

    public function __construct(array $entries=[]) { $this->entries=self::sanitize($entries); }

    public static function fromWordPress(): self
    {
        $stored=function_exists('get_option')?get_option(self::OPTION,[]):[];
        return new self(is_array($stored)?$stored:[]);
    }

    /** @return list<array{id:string,keywords:list<string>,answer:string}> */
    public function entries(): array { return $this->entries; }

    public function responder(): FaqResponder { return new FaqResponder($this->entries); }

    public function save(): bool
    {
        return function_exists('update_option')&&(bool)update_option(self::OPTION,$this->entries,false);
    }

    /** @return list<array{id:string,keywords:list<string>,answer:string}> */
    public static function sanitize(array $entries): array
    {
        $out=[];$seen=[];
        foreach($entries as $entry){
            if(!is_array($entry))continue;
            $id=preg_replace('/[^a-z0-9_-]/','',mb_strtolower((string)($entry['id']??'')))??'';
            $answer=trim(strip_tags((string)($entry['answer']??'')));
            $keywords=[];
            foreach((array)($entry['keywords']??[]) as $keyword){
                $keyword=mb_strtolower(trim(strip_tags((string)$keyword)));
                if($keyword!==''&&mb_strlen($keyword)<=60)$keywords[]=$keyword;
            }
            $keywords=array_values(array_unique($keywords));
            if($id===''||isset($seen[$id])||$answer===''||$keywords===[]||mb_strlen($answer)>1000)continue;
            $seen[$id]=true;
            $out[]=['id'=>$id,'keywords'=>array_slice($keywords,0,20),'answer'=>$answer];
            if(count($out)>=self::MAX_ENTRIES)break;
        }
        return $out;
    }

    /** Parse the admin textarea: one entry per line, "id | keyword1, keyword2 | answer". */
    public static function parseLines(string $text): array
    {
        $entries=[];$errors=[];
        foreach(preg_split('/\R/u',$text)?:[] as $index=>$line){
            $line=trim($line);
            if($line===''||str_starts_with($line,'#'))continue;
            $parts=array_map('trim',explode('|',$line,3));
            if(count($parts)!==3){$errors[]='línea '.($index+1).': formato id | keywords | respuesta';continue;}
            $entries[]=['id'=>$parts[0],'keywords'=>array_map('trim',explode(',',$parts[1])),'answer'=>$parts[2]];
        }
        return ['entries'=>self::sanitize($entries),'errors'=>$errors];
    }

    /** @return list<string> lines for the admin textarea */
    public function lines(): array
    {
        return array_map(static fn(array $e):string=>$e['id'].' | '.implode(', ',$e['keywords']).' | '.$e['answer'],$this->entries);
    }
}

/** FAQ first, deterministic provider second. Never invents an answer. */
final class FaqAgent implements AgentProvider
{
    public function __construct(private FaqResponder $faq,private AgentProvider $fallback) {}

    public function answer(array $context,string $input,array $facts): array
    {
        $match=$this->faq->answer($input);
        return $match===null
            ? $this->fallback->answer($context,$input,$facts)
            : ['text'=>$match['text'],'tool'=>null,'faq_id'=>$match['id']];
    }
}

/**
 * Aggregate-only conversation analysis over stored inbound text. Bodies and
 * contact identities stay in-process and are never part of the result.
 */
final class ConversationAnalyzer
{
    public const OPTION='bakata_bcs_conversation_analysis';

    public function __construct(private Store $store,private IntentEngine $intents) {}

    /** @return array{messages_analyzed:int,intents:array<string,int>,complaints:array<string,int>,unknown:int,truncated:bool} */
    public function analyze(int $since,int $until,int $limit=5000): array
    {
        if($since<0||$until<$since)throw new \InvalidArgumentException('Invalid analysis period.');
        $bounded=max(1,min(10000,$limit));
        $rows=$this->store->db->all('SELECT body FROM '.$this->store->db->table('messages')
            .' WHERE direction=? AND created_at>=? AND created_at<? ORDER BY id LIMIT '.$bounded,['in',$since,$until]);
        $intents=[];$complaints=[];$unknown=0;$analyzed=0;
        foreach($rows as $row){
            $body=$row['body']??null;
            if(!is_string($body)||trim($body)==='')continue;
            $analyzed++;
            $classification=$this->intents->classify($body);
            $intent=$classification['intent'];
            $intents[$intent]=($intents[$intent]??0)+1;
            if($intent==='complaint'){
                $category=(string)($classification['category']??'service');
                $complaints[$category]=($complaints[$category]??0)+1;
            }
            if($intent==='unknown')$unknown++;
        }
        ksort($intents);ksort($complaints);
        return ['messages_analyzed'=>$analyzed,'intents'=>$intents,'complaints'=>$complaints,
            'unknown'=>$unknown,'truncated'=>count($rows)>=$bounded];
    }

    /** Persist the aggregate for Control/Intelligence consumption. */
    public function publish(int $since,int $until,int $limit=5000): array
    {
        $analysis=$this->analyze($since,$until,$limit);
        if(function_exists('update_option'))update_option(self::OPTION,$analysis,false);
        return $analysis;
    }
}

/** Operator tags for contacts: bounded, normalized and never free text in SQL. */
final class Tags
{
    public const MAX=10;
    public const MAX_LENGTH=40;

    /** Lowercase, without accents and with hyphens instead of spaces ("Garantía extendida" is "garantia-extendida"). @return list<string> */
    public static function normalize(string $raw): array
    {
        $out=[];
        foreach(explode(',',$raw) as $tag){
            $tag=strtr(mb_strtolower(trim($tag)),['á'=>'a','é'=>'e','í'=>'i','ó'=>'o','ú'=>'u','ü'=>'u','ñ'=>'n']);
            $tag=preg_replace(['/\s+/u','/[^a-z0-9_-]/'],['-',''],$tag)??'';
            $tag=mb_substr($tag,0,self::MAX_LENGTH);
            if($tag!==''&&!in_array($tag,$out,true))$out[]=$tag;
            if(count($out)>=self::MAX)break;
        }
        return $out;
    }

    /** @param list<string> $tags @return list<string> */
    public static function add(array $tags,string $tag): array
    {
        return self::normalize(implode(',',[...$tags,$tag]));
    }

    /** @param list<string> $tags @return list<string> */
    public static function remove(array $tags,string $tag): array
    {
        return array_values(array_filter($tags,static fn(string $item):bool=>$item!==$tag));
    }

    public static function matches(string $stored,string $tag): bool
    {
        $tag=self::normalize($tag)[0]??'';
        return $tag!==''&&in_array($tag,self::normalize($stored),true);
    }
}

/**
 * Post-sale case classification from authorized order facts. It never
 * promises a refund, replacement or amount, never changes the order and
 * always routes legal/commercial decisions to a human.
 */
final class AfterSales
{
    public const RETRACT_WINDOW_DAYS=5; // calendar-day proxy, stricter than 5 business days

    /** @return array{case:string,eligible:?bool,reason:string,handoff:bool,required_evidence:list<string>} */
    public function classify(?array $order,int $deliveredAt,int $now,string $text): array
    {
        $fold=mb_strtolower(trim(strip_tags(mb_substr($text,0,4096))));
        $case='unknown';
        $rules=[
            'warranty'=>['garantía','garantia','defecto','roto','no funciona','dañado','danado'],
            'return'=>['devolución','devolucion','retracto'],
            'refund'=>['reembolso','devolver el dinero','devolver dinero'],
            'exchange'=>['cambio','cambiar'],
            'delivery_issue'=>['no llegó','no llego','nunca llegó','nunca llego','demora','retraso'],
        ];
        foreach($rules as $candidate=>$phrases){
            foreach($phrases as $phrase)if(str_contains($fold,$phrase)){$case=$candidate;break 2;}
        }
        $evidence=match($case){
            'warranty'=>['foto o video del defecto','número de pedido','correo de la compra'],
            'return','refund','exchange'=>['número de pedido','correo de la compra','motivo'],
            'delivery_issue'=>['número de pedido','guía si existe'],
            default=>[],
        };
        if($case==='unknown')return ['case'=>'unknown','eligible'=>null,'reason'=>'not_a_post_sale_request','handoff'=>false,'required_evidence'=>[]];
        if($order===null)return ['case'=>$case,'eligible'=>null,'reason'=>'order_required','handoff'=>true,'required_evidence'=>$evidence];
        if($case==='delivery_issue')return ['case'=>$case,'eligible'=>null,'reason'=>'logistics_review','handoff'=>true,'required_evidence'=>$evidence];
        if($case==='warranty')return ['case'=>$case,'eligible'=>null,'reason'=>'warranty_requires_human_review','handoff'=>true,'required_evidence'=>$evidence];
        if($deliveredAt<=0)return ['case'=>$case,'eligible'=>null,'reason'=>'missing_delivery_date','handoff'=>true,'required_evidence'=>$evidence];
        if($deliveredAt>$now)return ['case'=>$case,'eligible'=>null,'reason'=>'delivery_date_in_future','handoff'=>true,'required_evidence'=>$evidence];
        if(($order['paid']??false)!==true)return ['case'=>$case,'eligible'=>null,'reason'=>'refund_review_required','handoff'=>true,'required_evidence'=>$evidence];
        $eligible=$now-$deliveredAt<=self::RETRACT_WINDOW_DAYS*86400;
        return ['case'=>$case,'eligible'=>$eligible,'reason'=>$eligible?'within_retract_window':'outside_retract_window',
            'handoff'=>true,'required_evidence'=>$evidence];
    }

    /** Operator-facing text with no promised amount, replacement or timeline. */
    public function message(array $result): string
    {
        return match($result['reason']??'') {
            'warranty_requires_human_review'=>'Puedo registrar tu caso de garantía. Un asesor revisará el defecto con las fotos o el video; no puedo confirmar reemplazo ni reembolso por anticipado.',
            'within_retract_window'=>'Tu solicitud está dentro de la ventana técnica de retracto. Un asesor confirmará las condiciones antes de cualquier reembolso.',
            'outside_retract_window'=>'La solicitud parece estar fuera de la ventana técnica de retracto. Un asesor revisará si aplica alguna excepción.',
            'logistics_review'=>'Un asesor revisará la novedad de entrega con la transportadora y te dará seguimiento.',
            'refund_review_required'=>'Un asesor debe revisar el pago y las condiciones antes de cualquier reembolso.',
            'missing_delivery_date'=>'Necesito la fecha de entrega para revisar la ventana. Un asesor puede verificarla con tu pedido.',
            'order_required'=>'Comparte tu número de pedido y verifica tu identidad para revisar el caso.',
            default=>'¿Quieres gestionar una garantía, devolución o novedad de entrega de un pedido?',
        };
    }
}

/**
 * Builds reviewable proposals from anonymized aggregates. It never changes
 * FAQ, templates, flags or policies: every proposal requires an operator.
 */
final class LearningLoop
{
    public const OPTION='bakata_bcs_learning_proposal';
    public const SCHEMA='bakata-bcs-learning-proposal-v1';

    public function __construct(private Store $store,private ConversationAnalyzer $analyzer,private ?Clock $clock=null) {}

    private function now(): int { return $this->clock?->now()??$this->store->clock->now(); }

    /** @return array<string,mixed> */
    public function build(int $since,int $until,int $minMessages=20): array
    {
        $analysis=$this->analyzer->analyze($since,$until);
        $csat=(new Satisfaction($this->store,$this->clock))->aggregate($since,$until);
        $handoffs=(int)($this->store->db->one('SELECT COUNT(*) n FROM '.$this->store->db->table('audit')
            .' WHERE action LIKE ? AND at>=? AND at<?',['handoff.%',$since,$until])['n']??0);
        $fallbacks=(int)($this->store->db->one('SELECT COUNT(*) n FROM '.$this->store->db->table('audit')
            .' WHERE action=? AND at>=? AND at<?',['ai.fallback',$since,$until])['n']??0);
        $messages=$analysis['messages_analyzed'];
        $document=[
            'schema'=>self::SCHEMA,
            'generated_at'=>$this->now(),
            'period'=>['since'=>$since,'until'=>$until],
            'sample'=>['messages'=>$messages,'csat_responses'=>$csat['responses'],'csat_average'=>$csat['average'],
                'handoffs'=>$handoffs,'ai_fallbacks'=>$fallbacks],
            'proposals'=>[],
            'insufficient_data'=>$messages<$minMessages,
            'auto_applied'=>false,
            'requires_review'=>true,
        ];
        if($document['insufficient_data']){
            $document['note']='Muestra insuficiente; no se proponen cambios.';
            return $document;
        }
        $proposals=[];
        $unknownRatio=$analysis['unknown']/$messages;
        if($unknownRatio>=0.3){
            $proposals[]=['id'=>'faq_gap','severity'=>$unknownRatio>=0.5?'high':'medium',
                'evidence'=>['unknown'=>$analysis['unknown'],'messages'=>$messages],
                'suggestion'=>'Revisar respuestas frecuentes para las intenciones no reconocidas.','action'=>'operator_review'];
        }
        $complaints=array_sum($analysis['complaints']);
        if($complaints/$messages>=0.2){
            arsort($analysis['complaints']);
            $proposals[]=['id'=>'complaint_review','severity'=>'high',
                'evidence'=>['complaints'=>$complaints,'top_category'=>(string)array_key_first($analysis['complaints'])],
                'suggestion'=>'Revisar la causa de reclamos más frecuente y su escalamiento.','action'=>'operator_review'];
        }
        if($csat['responses']>=5&&$csat['average']!==null&&$csat['average']<3.5){
            $proposals[]=['id'=>'csat_review','severity'=>'high',
                'evidence'=>['responses'=>$csat['responses'],'average'=>$csat['average']],
                'suggestion'=>'Revisar calidad de respuestas y tiempos de atención.','action'=>'operator_review'];
        }
        if($handoffs>0&&$handoffs/$messages>=0.1){
            $proposals[]=['id'=>'handoff_review','severity'=>'medium',
                'evidence'=>['handoffs'=>$handoffs,'messages'=>$messages],
                'suggestion'=>'Revisar motivos de transferencia y carga del equipo humano.','action'=>'operator_review'];
        }
        if($fallbacks>0){
            $proposals[]=['id'=>'ai_fallback_review','severity'=>'low',
                'evidence'=>['ai_fallbacks'=>$fallbacks],
                'suggestion'=>'Revisar disponibilidad, presupuesto y errores del proveedor de IA.','action'=>'operator_review'];
        }
        $document['proposals']=$proposals;
        return $document;
    }

    public function publish(int $since,int $until,int $minMessages=20): array
    {
        $document=$this->build($since,$until,$minMessages);
        if(function_exists('update_option'))update_option(self::OPTION,$document,false);
        return $document;
    }
}

/** Turns a classification into an explicit, auditable handoff decision. */
final class EscalationPolicy
{
    public function __construct(private Config $config) {}

    /** @return array{handoff:bool,priority:string,queue:string,reason:string} */
    public function decide(array $classification,int $unknownTurns=0,bool $insideAttentionWindow=true): array
    {
        $intent=(string)($classification['intent']??'unknown');
        $priority=(string)($classification['priority']??'normal');
        if($intent==='opt_out')return ['handoff'=>false,'priority'=>'normal','queue'=>'none','reason'=>'opt_out'];
        if($intent==='human_handoff')return ['handoff'=>true,'priority'=>'high','queue'=>'support','reason'=>'customer_requested'];
        if($intent==='complaint'){
            $category=(string)($classification['category']??'service');
            return ['handoff'=>true,'priority'=>$priority,'queue'=>$category==='payment'?'billing':($category==='delivery'?'logistics':'support'),
                'reason'=>'complaint_'.$category];
        }
        if($unknownTurns>=(int)$this->config->get('faq_auto_handoff_after'))return ['handoff'=>true,'priority'=>'normal','queue'=>'support','reason'=>'unknown_turns'];
        if(!$insideAttentionWindow)return ['handoff'=>false,'priority'=>'normal','queue'=>'deferred','reason'=>'outside_attention_window'];
        return ['handoff'=>false,'priority'=>'normal','queue'=>'automation','reason'=>'automation'];
    }

    /** Applies a handoff to the conversation and audits a reason code only. */
    public function apply(Store $store,int $conversationId,array $decision,string $actor): bool
    {
        if(($decision['handoff']??false)!==true)return false;
        $conversation=$store->conversationById($conversationId);
        if($conversation===null)return false;
        $store->setMode($conversationId,'human',null,$actor);
        $store->audit($actor,'handoff.'.((string)($decision['queue']??'support')),'conversation',(string)$conversationId,
            ['reason'=>(string)($decision['reason']??'unknown'),'priority'=>(string)($decision['priority']??'normal')]);
        return true;
    }
}
