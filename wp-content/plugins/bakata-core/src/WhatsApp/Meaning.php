<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** What a customer means, read from a message that Words::read() has already put in plain words. */
final class Meaning
{
    /** The same words are a question before buying and a problem after it. */
    public const BOUGHT='\b(?:compre|encargue|pedi|hice (?:un|el|la) (?:pedido|compra)|mi (?:pedido|compra|paquete|orden)|me (?:llego|llegaron|entregaron|enviaron|mandaron|vendieron|trajeron|quedo|quedaron)|llego|llegaron|recibi|ya pague|le quedo|le quedaron)\b';
    /** "¿Y si me llega dañado?" asks for the rules; nothing happened yet. */
    public const SUPPOSED='(?<!saber |decirme |dice |ver |se )\bsi (?:[a-z]+ ){0,3}(?:llega\w*|sale|viene|resulta) (?:[a-z]+ )?(?:danad|rot|mal|defectuos|otr|equivocad|incomplet|diferente)|(?<!saber |decirme |dice |ver |se )\bsi (?:(?:el|la) \w+ )?no (?:me |le |nos )?(?:gust|sirv|funcion|qued|convenc|prend)\w*|\bsi (?:se |me |le )+(?:dana|queda|arrepiento)';
    /** In Colombia "cancelar" is also to pay. */
    public const PAYS='\bcancel\w* .{0,30}(?:al recib|cuando (?:me |lo |la )?(?:lleg|recib|entreg)|contra entrega|en efectivo|con (?:tarjeta|nequi|daviplata|efectivo))|\bse cancela\b';
    /** What is sent in the chat itself: "envíame fotos" is not about shipping, nor about buying. */
    private const SENT='(?:informacion|fotos?|imagen\w*|videos?|links?|enlaces?|catalogo|precios?|lista|facturas?|comprobantes?|recibo|colores|medidas?|detalles?|datos|guia|numero|direccion|ubicacion|cuenta|audios?)\b';
    /** Before buying, by topic. */
    public const TOPICS=[
        'info'=>'\binformacion|\bme interesa|\binteresad|\bquiero saber|\bsaber mas|\bmas detalles',
        'colours'=>'\bcolor|\btonos?\b','sizes'=>'\btallas?\b|\btamanos?\b',
        'price'=>'\bprecio|\bcuanto(?: me| nos)? (?:vale|cuesta|sale|es|seria|queda|valen|cuestan|salen|cobra|saldria)|\bcuesta|\bvalor\b|\ba como\b|\ben cuanto\b|(?<!^)\bvalen?\b|^(?:y |entonces )?cuanto$',
        'offers'=>'\bpromoci|\bofertas?\b|\brebajas\b|\bcombos?\b|\b2x1\b|\bdescuentos\b',
        'dear'=>'\bcar[oa]s?\b|\bcarisim|\bcostos[oa]|\bdescuent(?:o|ico|ito)\b|\brebaj(?:a|e|as|en) (?:algo|un|el)|\b(?:mejor|ultimo) precio|\bme (?:la |lo )?dej[ae]\b|\ben otr[oa] (?:pagina|tienda|lado|parte)|\ble doy\b',
        'stock'=>'\bstock|\bdisponib|\bhay\b|\btiene[ns]\b|\bmanejan?s?\b|\bvende[ns]?\b|\bquedan?\b(?! (?:muy|bien|mal|grande|pequen|ajustad|cort|larg|comod|claro|perfect|igual))|\bexistencia|\bagotad|\bconsig[uo]|\btendran\b|\bvuelven? a (?:tener|llegar|traer)',
        'photos'=>'\bfotos?\b|\bimagen|\bvideos?\b',
        // A size that is not one of the options: "de 80x85", "a medida", "una más grande".
        'measure'=>'\b\d+(?:\.\d+)? ?(?:cms?|centimetros?|metros?|mts?|m)? ?(?:x|por) ?\d+|\b\d+(?:\.\d+)? ?(?:cms?|centimetros?|metros?|mts?|m)\b|\bde \d+(?:\.\d+)?(?![\d.])(?! (?:mil|pesos|unidades|und|de|a|anos|dias|horas|meses|cuotas|kilos?|kg|litros?|[a-z]{4,}))|\ba (?:la |su |mi )?medida\b|\bmand\w+ a hacer|\b(?:elabor|fabric|personaliz|confeccion)\w+|\bmas (?:grande|pequen|larg|anch|alt[oa]|cort)\w*|\botr[oa]s? (?:medida|tamano|talla)',
        'part'=>'\brepuestos?\b|\badicional(?:es)?\b|\bextras?\b(?! (?:grande|pequen|larg))|\bpor separado\b|\bsuelt[oa]s?\b',
        'details'=>'\btraen?\b|\bincluye|\bincluid|\bvienen? con\b|\bmaterial|\bde que (?:es|esta|son|estan)\b|\bmedidas?\b|\bmiden?\b|\bdimension|\bpesan?\b|\bpeso\b|\blitros?\b|\bmetros?\b|\bkilos?\b|\bkg\b|\bcaben?\b|\bimpermeable|\blluvia|\bcapacidad|\bfuncionan?\b|\bsirven?\b|\bbateria|\bpilas?\b|\busb\b|\bcable|\benchuf|\badaptador|\bvoltaje|\blava|\bcomo se (?:usa|limpia|arma)|\bse instala|\binstalar(?:la|lo)?\b|\bcaracteristic|\bque es\b|\bpara que\b|\bmarca\b|\boriginal|\bruido|\bbulla|\btiene\b|\baguanta|\bsoporta|\bresistente|\bse puede\b',
        'buy'=>'\b(?:la|lo|las|los) (?:quiero|llevo|compro|pido)\b|\bme (?:la|lo|las|los) (?:llevo|quedo)|\bquiero (?:comprar|pedir|ordenar|llevar|una?\b|\d|dos|tres|la\b|el\b|las\b|los\b|esa|ese)|\b(?:necesito|requiero|solicito|deseo) (?:\d+(?![.\d])|dos|tres|cuatro|cinco|seis|diez|una?)\b(?! (?:informacion|persona|asesora?|factura|cambio|devolucion|descuento|respuesta|favor|fotos?|videos?|medida|metros?|mts?|cms?|m\b|por |x ))|\bme (?:das?|regalas?|vende[sn]?|apartas?|separas?|reservas?|mandan?|envian?) (?:una?|la|el|dos|tres|\d+|esa|ese)\b(?! '.self::SENT.')|\b(?:d[ae]|regal[ae]|mand[ae]|envi[ae]|vend[ae]|tra[ei]|alist[ae])(?:me|nme) (?:una?|la|el|las|los|dos|tres|\d+|es[ao]s?)\b(?! '.self::SENT.')|\b(?:separ|apart|reserv)[ae](?:me|nme)?\b|\b(?:hago|hacer|realizar|montar) (?:para comprar|(?:un|el|mi) pedido)|\bcomo (?:hago para |puedo |se puede )?(?:compr|pid|ped|orden)|\blinks?\b|\benlace|\bdonde (?:la |lo )?(?:compro|pido)|\bcarrito|\b(?:voy a|para) comprar\b|\bcomprar(?:la|lo)\b|\bpedir(?:la|lo)\b',
        'cheap'=>'\bmas (?:barat|economic)|\bmenor precio','catalogue'=>'\bque (?:mas )?(?:venden|tienen|productos|manejan|ofrecen)|\bcatalogo|\b(?:mas|otros) productos|\bnovedades (?:hay|tienen)|\blo (?:mas )?nuevo\b|\bver (?:todo|los productos)',
        'payment'=>'\bpag(?:o|os|ar|arlo|arla|aria)\b|\bse paga\b|\bcontra entrega|\bnequi|\bdaviplata|\btarjeta|\btransferencia|\bpse\b|\befectivo|\bcuotas?\b|\baddi\b|\bsistecredito|\bconsign|\bfinanci|\bcredito\b|\bal recibir|'.self::PAYS,
        'shipping'=>'\benvi(?!ad[oa]s?\b)|\bdomicilio|\bllega\w* (?:a|en|hasta)\b(?! [a-z]+r\b)|\b(?:traen?|llevan?) (?:a|hasta)\b|\bcuando (?:me |nos |lo |la )?(?:llega|llegaria|llegan|entregan|tendria)|\bdespach|\bdemor|\btarda|\bcobertura|\bentreg(?!a (?:ya|inmediata))|\bcuantos dias (?:llega|se)|\btiempo de (?:entrega|envio|espera|llegada)|\bflete|\btransportadora|\bmandan?\b.{0,12}\b(?:a|para|hasta)\b|\bmandan\b(?! (?:fotos?|link|videos?|informacion|catalogo))|\bvereda|\bcorregimiento|\bmunicipio',
        'returns'=>'\bdevol|\bdevuel|\bretract(?!il)|\breembols|\bgarant|\bcambios?\b|\bcambiar|\barrepent',
        'hours'=>'\bhorario|\ba que hora (?:abren|cierran|atienden|trabajan|puedo (?:ir|pasar|llamar|escribir))|\babren\b|\bcierran\b|\batienden\b|\btrabajan\b|\bdomingos?\b|\bfestivos?\b|\babiertos?\b',
        'place'=>'\bubicad|\bubicacion|\bdonde (?:estan|quedan?|es la tienda|es el local)\b|\bdireccion de (?:la tienda|ustedes|el local|su)|\b(?:tienda|punto|local|sede) (?:fisic|de venta)|\btienen local|\brecog(?:er|erl[ao]|emos|o)\b|\brecoj|\bpasar por|\bde (?:donde|que ciudad) son',
        'trust'=>'\b(?:es|sera|seran|son|sea) (?:esto |una? |de )?(?:estafa|fraude|falso|mentira|confianza|confiables?|verdad|reales?|legales?)\b|\bconfiab|\bconfiar\b|\bcomo se (?:que|si)\b|\bdesconfi|\b(?:me da|tengo) miedo|\bno me (?:vayan|vaya) a\b|\bes segur[oa] (?:comprar|pagar|la|esta)',
        'invoice'=>'\bfactura|\bcomprobante|\brecibo\b|\bsoporte de pago|\brut\b|\bnit\b|\bcamara de comercio|\brazon social'];
    public const SIZE='\d ?(?:x|cms?|por|metros?|mts?|litros?|lt)\b|\bcm\b';
    /** What a question looks for in the page of a product: "¿cuánto mide?" is answered by "70 x 100 cm". */
    public const FEATURES=['\bmiden?\b|\bmedidas?\b|\bdimension|\btamano|\b(?:larg|anch|alt)[oa]\b|\blitros?\b|\bcapacidad'=>self::SIZE,'\bpesan?\b|\bpeso\b|\bkilos?\b|\bkg\b|\baguanta|\bsoporta|\bcarga'=>'\bkilos?\b|\bkg\b|\bpeso\b|\bsoporta|\baguanta|\bgramos',
        '\bmaterial|\btelas?\b|\bplastic|\bde que (?:es|esta|son|estan)\b|\bhech[oa]s?\b'=>'\btela|\blona\b|\balgodon|\bpoliester|\bplastic|\bacero|\bmadera|\bmetal|\bsilicona|\bcuero|\baluminio|\bceramica|\bvidrio|\bespuma|\bfelpa','\blava|\blimpi'=>'\blava|\blimpi',
        '\bagua\b|\blluvia|\bmoja|\bimpermeable'=>'\bimpermeable|\bantifluido|\bal agua\b','\bbateria|\bpilas?\b|\brecarg|\bcarga'=>'\bbateria|\brecarg|\bpilas?\b','\benchuf|\bcable|\busb\b|\bvoltaje|\badaptador|\bcorriente|\btoma\b'=>'\benchuf|\bcable|\busb\b|\bvolt'];
    /** "La de la foto", "la primera de la segunda fila": the assistant sees no pictures. */
    public const PICTURE='\bfila\b|\b(?:de|en|como) la (?:foto|imagen)\b|\bizquierda\b|\bderecha\b|\bla que (?:sale|aparece|se ve|muestran)|\b(?:primera|segunda|tercera|ultima) (?:foto|imagen)';
    /** They ask which product to take: "qué me recomiendas para un gato". */
    public const PICK='\b(?:que|cual(?:es)?) (?:[a-z]+ ){0,3}(?:recomi?end|aconsej|sug(?:ier|er|ir))|\b(?:recomi?end|aconsej|sug(?:ier|er|ir))[a-z]*\b.{0,20}\bpara (?:un|una|mi|mis|el|la)\b';
    /** Topics that do not speak about one product. */
    public const GENERAL=['payment','shipping','returns','hours','place','trust','invoice'];

    public static function has(string $text,string $rx): bool { return preg_match('/'.$rx.'/',$text)===1; }

    /** What they ask about, before buying. @return list<string> */
    public static function topics(string $text): array
    {
        $rest=(string)preg_replace('/(?:\b(?:me|nos|que|favor|puede[sn]?|podria[sn]?) envi\w*|\benvi[ae]n?(?:me|nos)\b)(?: (?:mas|la|el|los|las|un|una|unos|unas|algun\w*|toda|todos|otras?))* '.self::SENT.'/',' ',str_replace('contra entrega','',$text));$out=[];
        foreach(self::TOPICS as $topic=>$rx)if(self::has($topic==='shipping'?$rest:$text,$rx))$out[]=$topic;
        if(self::has($text,self::SUPPOSED)){
            // "¿Hay stock? ¿Y si me llega dañada?": what is asked apart from the supposition keeps its answer.
            $apart=(string)preg_replace('/(?:'.self::SUPPOSED.')\w*(?: por (?:culpa de |causa de )?(?:l[ao]s? |el |un[ao]? )?[a-z]+)?/',' ',$rest);$out=[...array_filter($out,static fn(string $t):bool=>!in_array($t,['details','stock','shipping'],true)||self::has($apart,self::TOPICS[$t])),'returns'];
        }
        if(self::has($text,'\b(?:vale|cuesta|sale|cobran?|precio|costo|valor|cuanto)\b.{0,15}\b(?:envio|domicilio|flete)'))$out=array_diff($out,['price']);
        if(in_array('invoice',$out,true))$out=array_diff($out,['payment']);
        if(in_array('measure',$out,true)&&!self::has($text,'\bgarant|\bdevol|\bdevuel|\breembols'))$out=array_diff($out,['returns']); // "¿se pueden cambiar las medidas?"
        // "¿Se le puede cambiar la pila?" is about a part of it; "¿se puede cambiar la talla?", about the purchase.
        if(self::has($text,'\bse les? (?:puede|podria)n? cambiar\b')&&!self::has($text,'\bgarant|\bdevol|\bdevuel|\breembols|\btallas?\b|\bcolor'))$out=[...array_diff($out,['returns']),'details'];
        if(self::has($text,'\bquien paga\b|\bsi (?:lo|la) (?:devuelvo|cambio)\b'))$out=array_diff($out,['shipping','payment']);
        return in_array('trust',$out,true)?array_values(array_diff($out,['details','stock'])):array_values(array_unique($out));
    }

    /** The reason why a person has to solve it, or ''. Most of them come after buying. */
    public static function forPerson(string $t,string $input): string
    {
        $bought=self::has($t,self::BOUGHT);$supposed=!$bought&&self::has($t,self::SUPPOSED);$pays=self::has($t,self::PAYS);
        if(self::has($t,'\b(?:hablar|comunic\w+|pas[ae]\w*|contact\w+|atiend\w+|escrib\w+)\b.{0,25}\b(?:persona|humano|asesora?|alguien|agente|vendedora?|encargad[oa])\b|\basesora?\b|\bpersona real\b(?!\?)|\b(?:me|nos) (?:llam[ae]n?|marc[ae]n?|pueden? llamar|puedes llamar)\b|\b(?:llame|marque)n?me\b'))return 'customer_requested';
        $doubts=self::has($t,self::TOPICS['trust'])&&(str_contains($input,'?')||self::has($t,'\bcomo se\b|\bmiedo|\bdesconfi|\bconfi'))&&!$bought;
        if(!$doubts&&self::has($t,'\bestaf|\bfraude|\bladron|\b(?:me|nos) rob|\breclamo\b|\breclamacion|\bqueja|\b(?:los|las|voy a|vamos a) demand|\bdenunci|\bpesim|\bmentiros|\bsuperintendencia|\bcobr\w+ (?:doble|dos veces|de mas)|\bdoble cobro|\bme cobraron|\bno autoric|\b(?:nadie|no) (?:me |nos )?(?:responden?|contestan?)\b|\bmal servicio'))return 'complaint';
        if(self::has($t,'\b(?:pagina|web|link|enlace|carrito|sitio)\b.{0,30}\bno (?:me |se )?(?:deja|abre|sirve|funciona|carga)|\bno me deja (?:pagar|comprar|entrar|finalizar|terminar|hacer)|\bno (?:me )?(?:da|sale|aparece|permite) .{0,12}\bopcion|\bno me (?:sale|aparece) (?:para |como )?(?:pagar|comprar)'))return 'web_problem';
        if(self::has($t,'\b(?:cambi|corrig|correg|actualiz|modific)\w*.{0,30}\b(?:direccion|telefono|destinatario|datos)\b|\bdireccion\b.{0,25}\b(?:mal|mala|errad[ao]|equivocad[ao]|incorrecta)\b|\bme equivoque|\ba la hora de pagar|\bse (?:me )?cambio (?:la|el) (?:seleccion|color|talla|pedido)|\bescogi mal|\bpedi (?:la|el) que no'))return 'order_change';
        if(!$pays&&!$supposed&&self::has($t,'\bcancel\w*.{0,25}\b(?:pedido|compra|orden|envio)\b|\banul(?:ar|en|o|acion)|\bya no (?:lo |la |los |las )(?:quiero|necesito)|\bno (?:lo |la )?(?:quiero|voy a) recib'))return 'order_cancel';
        $asksFit=!$bought&&self::has($t,'\bsirven? (?:a|para|en|con)\b|\ble sirve|\bcompatib|\baplican? para');
        $broken='\bdanad|\brot[oa]s?\b|\bdefectuos|\bmal estado|\bse (?:me |le )?(?:dano|rompio|partio|descosio|quemo|despego|apago)\b|\bdejo de \w+|\bequivocad|\bincorrect|\bno era\b|\bincomplet|\bllego mal|\b(?:llego|mandaron|enviaron|entregaron)\b.{0,20}\botr[oa]\b|\bfalt(?:a|o|aba|aron|an)\b.{0,25}\b(?:pieza|parte|producto|cosa|tornillo|accesorio)';
        // "No funciona con pilas" describes a product; "no funciona" is a complaint about the one they have.
        if(!$supposed&&!$asksFit&&(self::has($t,$broken)||($bought&&self::has($t,'\bfalt(?:a|an|o|aron)\b'))||self::has($t,'\bno (?:me )?(?:funciona|funciono|sirve|sirvio|prende|prendio|enciende|encendio|carga)\b(?! (?:con|para|sin|en)\b)')))return 'product_problem';
        // A number that did not arrive is not a parcel that did not arrive; a message may say both.
        $parcel=(string)preg_replace('/\b(?:recib\w+|lleg\w+|dado|dieron|enviad\w+|mandad\w+|pasad\w+)(?: (?:el|la|los|las|mi|un|una|ningun|ninguna|numero|nro|codigo|rastreo|seguimiento|de|del|por|correo|con|mensaje|whatsapp|aun|todavia))* guia\b/',' ',$t);
        if(self::has($parcel,'\b(?:no|nunca|tampoco) (?:me |nos )?(?:ha |han |he |hemos )?(?:lo |la |los |las )?(?:llegado|llego|recibido|recibi|entregado|entregaron)\b|\bno (?:me|nos) (?:llega|entregan)\b|\bsigo esperando|\bretras(?:o|ad)|\bya van? \d+ (?:dias|semanas)|\bno (?:me|nos) encontr|\bno (?:estaba|habia) (?:nadie|en)\b|\bmensajero|\bdomiciliario|\bse perdio|\boficina de\b|\breclamar\b|\bdice (?:que )?(?:fue )?entregado|\bno voy a estar|\bno (?:estoy|estare) en (?:la )?casa|\b(?:traer|entregar|dejar|dejen)(?:lo|la)?\b.{0,25}\b(?:manana|otro dia|mas tarde|porteria|vecin[oa])|\bnovedad (?:con|de|en)|\btiene (?:una )?novedad'))return 'delivery_problem';
        if(self::has($t,'\bme arrepent|\bme (?:lo )?(?:devuelv|reembols|regres|reintegr)\w+|\b(?:quiero|necesito|quisiera|deseo|solicito) (?:devolver|cambiar|regresar|un cambio|la devolucion|una devolucion|mi dinero|el reembolso|mi plata|hacer un cambio|hacer una devolucion)')||($bought&&self::has($t,'\bdevol|\bdevuel|\bcambi|\breembols')))return 'return_request';
        if(self::has($t,'\bpor mayor\b|\bmayorist|\bdistribuid|\brevend|\bdocenas?\b'))return 'wholesale';
        if(self::has($t,'\b(?:te|le|les) (?:doy|paso|mando|envio|dejo) (?:los|mis|la) (?:datos|direccion)|\bmis datos\b|\b(?:pedir\w*|pedido|comprar\w*) por (?:aqui|este medio|whatsapp|chat)|\btom\w+ el pedido|\b(?:calle|carrera|cra|cll|kr|diagonal|transversal)\b.{0,6}\d'))return 'order_by_chat';
        return '';
    }
}
