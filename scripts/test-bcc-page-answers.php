<?php
declare(strict_types=1);
// WA-16: a product page with frequent questions, read by the real WooShop, and a customer who asks what is recommended.
namespace {
    $d=__DIR__.'/../wp-content/plugins/bakata-core/';$GLOBALS['options']=[];
    function get_option($k,$v=false){return $GLOBALS['options'][$k]??$v;} function update_option($k,$v,$a=null){$GLOBALS['options'][$k]=$v;return true;}
    function do_action(...$a){}
    // The little of WooCommerce that reading one simple product needs.
    function wc_get_product($id){return $GLOBALS['pages'][$id]??null;}
    function wc_get_price_to_display($p,$a){return (float)$a['price'];}
    function wp_strip_all_tags($s,$remove=false){return trim(strip_tags((string)$s));}
    function wp_get_post_terms($id,$t,$a){return ['Mascotas'];}
    function get_term($id,$t=''){return null;}
    function WC(){return new class{public function payment_gateways(){return new class{public function payment_gateways(){return array_map(static fn(string $on):object=>(object)['enabled'=>$on],$GLOBALS['gateways']);}};}};}
    $GLOBALS['gateways']=['cod'=>'yes','woo-mercado-pago-basic'=>'yes'];
    require_once $d.'src/Payments/PrepaidPrice.php';
    preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";

    final class PageProduct
    {
        public function __construct(private int $id,private string $name,private int $price,private string $html,private string $prepaid='') {}
        public function get_meta($k,$single=true){return $k==='_bakata_prepaid_price'?$this->prepaid:'';}
        public function get_status(){return 'publish';} public function get_post_password(){return '';} public function get_catalog_visibility(){return 'visible';}
        public function get_type(){return 'simple';} public function is_type($t){return $t==='simple';} public function get_price(){return (string)$this->price;}
        public function get_regular_price(){return (string)$this->price;} public function is_on_sale(){return false;} public function is_in_stock(){return true;}
        public function managing_stock(){return false;} public function get_permalink(){return 'https://tienda.test/p/'.$this->id;} public function get_name(){return $this->name;}
        public function get_short_description(){return '';} public function get_description(){return $this->html;}
        public function has_weight(){return false;} public function has_dimensions(){return false;} public function get_attributes(){return [];}
    }
}
namespace {
    use Bakata\Core\WhatsApp\{Agent,Assistant,Config,FixedClock,InboundProcessor,Migrator,OrderActions,OrderGateway,PdoDb,Policy,Store,EventNormalizer,Shop,WooShop,Sales};
    function at(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC page answers: $l\n");exit(1);}}

    $GLOBALS['pages']=[
        76=>new PageProduct(76,'Fuente de agua para gatos y perros',93900,
            '<p>A muchos gatos les atrae el agua en movimiento, pero cada uno tiene su gusto.</p><p>Está pensada para gatos y perros pequeños.</p>'
            .'<h2>Preguntas frecuentes</h2><h3>¿Hace ruido?</h3><p>El motor es pequeño y casi no se escucha.</p>'
            .'<h3>¿Cómo se lava?</h3><p>Con agua y jabón suave.</p><p><strong>¿Es pesada?</strong> No, se mueve con una mano.</p><h3>¿Trae pilas?</h3>'),
        80=>new PageProduct(80,'Regadera de alta presión con filtro',94900,'<p>Regadera de mano con 3 modos.</p>'),
        81=>new PageProduct(81,'Tapete para gato',30000,'<h3>¿Hace ruido?</h3><h3>¿Resbala?</h3><p>No resbala en baldosa.</p>'),
        82=>new PageProduct(82,'Cama para gato',50000,'<p>Cama acolchada.</p><h3>¿Tiene garantía?</h3><p>No, se vende tal cual.</p><h3>¿Hace ruido?</h3><p>No suena nada.</p>'),
        83=>new PageProduct(83,'Rascador para gato',40000,'<p>Rascador de cartón.</p><p>No tiene garantía.</p><h3>¿Hace ruido?</h3><p>No suena nada.</p>'),
        // WA-16 corrections: one page for each way to speak of a warranty.
        90=>new PageProduct(90,'Cepillo para gato',20000,'<p>Cepillo suave.</p><p>La garantía queda excluida.</p>'),
        91=>new PageProduct(91,'Collar para gato',20000,'<p>Collar ajustable.</p><p>Se vende sin garantía.</p>'),
        92=>new PageProduct(92,'Juguete para gato',20000,'<p>Juguete de cuerda.</p><h3>¿Tiene garantía?</h3><p>La tienda la excluye.</p>'),
        93=>new PageProduct(93,'Arenero para gato',20000,'<p>Arenero cerrado.</p><h3>Garantía</h3><p>No, se vende tal cual.</p>'),
        94=>new PageProduct(94,'Plato para gato',20000,'<p>Plato hondo.</p><p><strong>¿Tiene garantía?</strong></p><p><strong>No, se vende tal cual</strong></p>'),
        95=>new PageProduct(95,'Bebedero para gato',20000,'<p>Garantía de 3 meses.</p>'),
        96=>new PageProduct(96,'Ventilador de mesa',20000,'<p>No hace ruido y cuenta con garantía.</p>'),
        97=>new PageProduct(97,'Licuadora de mesa',20000,'<p>Cuenta con garantía y no hace ruido.</p>'),
        98=>new PageProduct(98,'Lampara de mesa',20000,'<h3>¿Hace ruido?</h3><h3>Modo de uso</h3><p>Enchufar y listo.</p>'),
        99=>new PageProduct(99,'Reloj de mesa',20000,'<h3>¿Hace ruido?</h3><p><strong>Modo de uso</strong></p><p>Poner la hora.</p>'),
        41=>new PageProduct(41,'Comedero automático para aves',99900,'<p>Dispensador de semillas.</p>','89900'),
    ];
    final class PageShop implements Shop
    {
        public array $ids=[76,80];
        public function index(): array { return array_map(function(int $id):array{$p=$this->product($id);return array_intersect_key($p,['id'=>1,'name'=>1,'group'=>1,'text'=>1,'min'=>1,'in_stock'=>1])+['sale'=>false];},$this->ids); }
        public function product(int $id): ?array { return in_array($id,$this->ids,true)?(new WooShop())->product($id):null; }
        public function about(): array { return ['name'=>'Bakatá','url'=>'https://tienda.test','payments'=>['Pago contra entrega'],'on_delivery'=>true]; }
        public function buyLink(array $units): string { return 'https://tienda.test/pagar/'; }
        public function ordersOf(string $phone): array { return []; }
    }
    final class NoOrders implements OrderGateway
    {
        public function get(int $id): ?array { return null; }
        public function addNote(int $orderId,string $note): bool { return false; }
        public function requestStatus(int $orderId,string $status): bool { return false; }
    }
    /** Every message enters as a signed webhook would leave it; returns what the last one is answered. */
    function chat(array $ids,string ...$messages): string
    {
        $db=PdoDb::memory();$clock=new FixedClock(1766600000);
        $config=new Config(['auto_reply'=>true,'phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();
        $store=new Store($db,$clock,$config);$shop=new PageShop();$shop->ids=$ids;
        $in=new InboundProcessor($store,$config,new Policy($store,$config,$clock),new Agent(new Assistant($shop,new OrderActions(new NoOrders(),$store,$config),$store,$config),$config,$store));$out='';
        foreach($messages as $n=>$message){
            $clock->advance(5);$phone='573160000055';
            $raw=json_encode(['object'=>'whatsapp_business_account','entry'=>[['changes'=>[['field'=>'messages','value'=>['metadata'=>['phone_number_id'=>'123456789'],'contacts'=>[['wa_id'=>$phone,'profile'=>['name'=>'Cliente']]],'messages'=>[['from'=>$phone,'id'=>'wamid.in.'.$n,'timestamp'=>(string)$clock->now(),'type'=>'text','text'=>['body'=>$message]]]]]]]]]);
            foreach(EventNormalizer::normalize($raw) as $event)$in->accept($event);$last=(int)($db->one('SELECT MAX(id) n FROM '.$db->table('messages'))['n']??0);
            foreach($store->claim('inbox',10) as $job)at($in->processOne($job),'handled: '.$message);
            $out=implode("\n",array_column($db->all('SELECT body FROM '.$db->table('messages').' WHERE id>? AND direction=? ORDER BY id',[$last,'out']),'body'));
        }
        return $out;
    }
    /** @param list<array{0:list<string>,1:list<string>,2:list<string>}> $cases messages, what has to be said, what never */
    function check(string $rule,array $cases,array $ids=[76,80]): void
    {
        foreach($cases as [$messages,$must,$never]){
            $text=chat($ids,...$messages);$label="$rule: ".json_encode($messages,JSON_UNESCAPED_UNICODE);
            foreach($must as $x)at(str_contains($text,$x),"$label has to say «{$x}»: ".$text);foreach($never as $x)at(!str_contains($text,$x),"$label must not say «{$x}»: ".$text);
        }
    }

    // ---------------------------------------------------------------- S3 A question of the page is never the answer
    $noise='El motor es pequeño y casi no se escucha.';$warranty='Las condiciones de cambios, devoluciones y garantía te las confirma una persona del equipo.';
    $asked=['¿Hace ruido?','¿Cómo se lava?','¿Es pesada?','¿Trae pilas?'];
    check('S3 heading',[
        [['precio de la fuente',"¿Tiene garantía?\n¿Hace ruido?"],[$noise,$warranty],$asked],
        [['precio de la fuente','hace mucho ruido?'],['La ficha dice: '.$noise,'¿Te sirve?'],[...$asked,'jabón']],
        [['precio de la fuente','como se lava?'],['Con agua y jabón suave.'],$asked],
        [['precio de la fuente','es pesada?'],['No, se mueve con una mano.'],$asked],
        [['precio de la fuente','trae pilas?'],['una persona','¿Quieres que te ayude una persona?'],[...$asked,'La ficha dice:']],
        // The page shown when something was not understood stops before its questions.
        [['precio de la fuente','sirve para exteriores?'],['¿Quieres que te ayude una persona?'],$asked],
        [['me interesa la fuente'],['A muchos gatos'],$asked],
    ]);
    check('S3 two questions in a row',[
        [['precio del tapete','hace ruido?'],['Eso te lo confirma una persona del equipo.','¿Quieres que te ayude una persona?'],['¿Hace ruido?','¿Resbala?','No resbala']],
        [['precio del tapete','resbala?'],['No resbala en baldosa.'],['¿Hace ruido?','¿Resbala?']],
    ],[81]);

    // ---------------------------------------------------------------- S2 What is recommended has its name, price and link
    $fountain=['*Fuente de agua para gatos y perros*','$93.900','https://tienda.test/p/76'];
    foreach(['¿Qué me recomendás para un gato?','que me recomiendas para un gato','¿Qué me recomienda para mi gato?','que fuente me recomiendas?'] as $q)foreach([[$q],['precio de la fuente',$q],['precio de la regadera',$q]] as $messages){
        $text=chat([76,80],...$messages);$label='S2 '.json_encode($messages,JSON_UNESCAPED_UNICODE).': '.$text;
        foreach($fountain as $x)at(str_contains($text,$x),"has to say «{$x}», $label");
        at(!str_contains($text,'La ficha dice')&&!str_contains($text,'persona')&&!str_contains($text,'Regadera'),$label);
    }
    // A question about caring for it is not a request for a recommendation.
    check('S2 keeps',[[['precio de la fuente','que me recomiendas para lavarla?'],['Con agua y jabón suave.'],['$93.900']]]);

    // ---------------------------------------------------------------- S5 Both prices, from the discount of the product
    $both='$89.900 pagando por anticipado o $99.900 contra entrega';
    check('S5 both',[
        [['cuanto vale el comedero?'],[$both],[]],
        [['precio del comedero','quiero 2 comederos'],['2 unidades: $179.800 pagando por anticipado o $199.800 contra entrega'],[]],
        [['que me recomiendas para aves?'],['*Comedero automático para aves*',$both,'https://tienda.test/p/41'],[]],
        [['que venden?'],[$both,'Regadera de alta presión con filtro: $94.900 ·'],['$94.900 pagando','$94.900 contra']],
        [['cuanto vale la regadera?'],['$94.900.'],['anticipado','contra entrega:']],
    ],[41,80]);
    // The shop only discounts through a gateway that is on; each price needs its way to pay.
    $GLOBALS['gateways']=['cod'=>'yes','woo-mercado-pago-basic'=>'no'];
    check('S5 no prepaid gateway',[[['cuanto vale el comedero?'],['$99.900.'],['89.900','anticipado']]],[41]);
    $GLOBALS['gateways']=['cod'=>'no','woo-mercado-pago-basic'=>'yes'];
    check('S5 no cash on delivery',[[['cuanto vale el comedero?'],['$89.900 pagando por anticipado.'],['99.900','contra entrega']]],[41]);
    $GLOBALS['gateways']=['cod'=>'yes','woo-mercado-pago-basic'=>'yes'];

    // ---------------------------------------------------------------- S6 Never that there is no warranty
    foreach(['tiene garantia?','el comedero tiene garantia?','manejan garantia?','hay garantia?','cuanto tiempo de garantia tiene?','sin garantia?'] as $q){
        $text=chat([41,80],'precio del comedero',$q);
        at(str_contains($text,$warranty),'S6 «'.$q.'»: '.$text);
        at(preg_match('/\b(?:no|sin)\b[^.?\n]{0,30}garant|No encontré|No manejamos|La ficha no/iu',$text)!==1,'S6 never denies it «'.$q.'»: '.$text);
    }

    // A page that denies a warranty, under its question or in a sentence, is never quoted; the rest still is.
    foreach([82=>'la cama',83=>'el rascador'] as $id=>$it)foreach(['tiene garantia?','me interesa','mas informacion','sirve para exteriores?','que caracteristicas tiene?',"¿Tiene garantía?\n¿Hace ruido?"] as $q){
        $text=chat([$id,80],'precio de '.$it,$q);$label="R3-001 $id «{$q}»: ".$text;
        at(preg_match('/tal cual|No tiene garant|¿Tiene garant/iu',$text)!==1,$label);
        if(str_contains($q,'garant'))at(str_contains($text,$warranty),$label);
        if(str_contains($q,'ruido'))at(str_contains($text,'No suena nada.'),$label);
    }

    // Only a page that clearly states the warranty or its term is quoted about it.
    foreach([90=>'el cepillo',91=>'el collar',92=>'el juguete',93=>'el arenero',94=>'el plato'] as $id=>$it)foreach(['tiene garantia?','me interesa','mas informacion','sirve para exteriores?','que caracteristicas tiene?'] as $q){
        $text=chat([$id,80],'precio de '.$it,$q);$label="S6 $id «{$q}»: ".$text;
        at(preg_match('/excluid|excluye|sin garant|tal cual/iu',$text)!==1,$label);
        if(str_contains($q,'garant'))at(str_contains($text,$warranty),$label);
    }
    check('S6 term',[[['precio del bebedero','tiene garantia?'],['Garantía de 3 meses.',$warranty],[]]],[95]);
    check('S6 other clause',[[['precio del ventilador','hace ruido?'],['No hace ruido y cuenta con garantía.'],[]]],[96]);
    check('S6 other clause after',[[['precio de la licuadora','hace ruido?'],['Cuenta con garantía y no hace ruido.'],[]]],[97]);

    // A question of the page with no answer before another heading has none.
    foreach([98=>'la lampara',99=>'el reloj'] as $id=>$it)
        check("S3 next heading $id",[[["precio de $it",'hace ruido?'],['Eso te lo confirma una persona del equipo.'],['Modo de uso','Enchufar','Poner la hora']]],[$id]);

    // A recommendation and another question in one message: both are answered.
    check('S2 and a question',[
        [["¿Qué me recomendás para un gato?\n¿Hace ruido la fuente?"],[...$fountain,$noise],[]],
        [['¿Qué me recomendás para un gato? ¿Hace ruido la fuente?'],[...$fountain,$noise],[]],
        [["¿Qué me recomendás para un gato?\n¿La tienen disponible?"],[...$fountain,'Sí, tenemos'],[]],
        [["¿Qué me recomendás para un gato?\n¿Hay stock?"],[...$fountain,'Sí, tenemos'],[]],
    ]);

    echo "BCC page answers: OK\n";
}
