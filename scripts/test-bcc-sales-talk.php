<?php
declare(strict_types=1);
// What is said about the products: stock, colours, sizes, prices and the page of each one. Many are questions that buyers
// left on public listings, word by word.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
require __DIR__.'/bcc-test-shop.php';
use Bakata\Core\WhatsApp\{Meaning,Sales};
function at(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC sales talk: $l\n");exit(1);}}
/** A chat about products. Returns the last thing the shop said. */
$ask=static function(string ...$messages):string{
    $sales=new Sales(new TestShop());$past=[];$out='';$read='';
    foreach($messages as $message){
        $text=$sales->read($message);[$parts,$question]=$sales->about($text,Meaning::topics($text),$past,'',str_contains($message,'?'),str_ends_with($read,Sales::OFFER));
        $out=trim(implode("\n\n",$parts)."\n\n".$question);array_unshift($past,['shop'=>false,'text'=>$message,'at'=>0]);if($out!==''){$read=$out;array_unshift($past,['shop'=>true,'text'=>$out,'at'=>0]);}
    }
    return $out;
};
/** Each question in its own chat: what the answer has to say and what it must never say. */
$check=static function(string $rule,array $cases) use($ask):void{
    foreach($cases as [$messages,$must,$never]){
        $text=$ask(...(array)$messages);$label="$rule: ".json_encode($messages,JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
        foreach($must as $x)at(str_contains($text,$x),"$label has to say «{$x}»: ".$text);foreach($never as $x)at(!str_contains($text,$x),"$label must not say «{$x}»: ".$text);
    }
};

// ---------------------------------------------------------------- Stock
at($ask('hola, tienen disponible la regadera?')==="Sí, tenemos *Regadera de alta presión con filtro*: \$94.900.\nMíralo aquí: https://tienda.test/p/80\n\n¿Quieres pedirlo?",'stock: a complete answer, word by word');
$check('stock',[
    ['le quedan regaderas?',['Todavía hay *Regadera'],['no tenemos']],
    ['esta agotada la lampara?',['Todavía hay *Lámpara'],['Sí, ']],
    ['hay correa retractil para perro?',['Por ahora no tenemos existencias de *Correa','Te puede servir:','Cama para perro'],['devoluciones','https://tienda.test/p/91']],
    ['cuantos le quedan del organizador de zapatos',['Queda 1 unidad.'],[]],
    ['necesito 5 organizadores de zapatos',['No alcanzan para 5: queda 1 unidad.'],['374.500','pagar/']],
    ['cuantas regaderas hay',['Hay más de 10 unidades.'],['300']],
    ['tienen cojan?',['No encontré ese producto','Lo más parecido:','Cojín'],['Sí, ']],['tienen toallas?',['No encontré ese producto'],['Talla']],
    ['venden carros?',['No encontré ese producto','Lo más parecido:','Cojín'],['Sí, ']],['la fuente viene con adaptador para el escritorio?',['*Fuente'],['Lámpara']],
    ['venden aspiradoras robot?',['No encontré ese producto en la tienda.','Mascotas'],['$']],
    ['tienen repuesto del filtro de la fuente?',['No encontré ese producto','Lo más parecido:'],['Sí, tenemos']],
    ['que venden?',['Estos son algunos de nuestros productos','https://tienda.test'],['Correa']],
]);
// ---------------------------------------------------------------- S2 Colours and sizes
$check('colours',[
    ['en que colores viene la fuente?',['Color: Blanco y Gris (agotado: Rosado).'],[]],
    ['la fuente la tienen en rosado?',['Por ahora no nos queda *Fuente','en color Rosado. Hay en color Blanco y Gris.'],['Sí, hay']],
    ['tienen la fuente en verde?',['No manejamos *Fuente','en color verde. Hay en color Blanco y Gris.'],['Sí, hay']],
    ['me gusta la fuente blanca',['Sí, hay *Fuente','en color Blanco: $93.900.','También hay en color Gris.'],['Rosado']],
    ['cuanto vale la cama talla M',['en talla M: $99.900.','Color: Café y Gris.'],['129.900']],
    ['cama talla L color cafe hay?',['Por ahora no nos queda *Cama','En talla L hay color Gris.','En color Café hay talla S y M.'],['Sí, hay']],
    ['en que color viene la manguera',['viene en una sola presentación'],[]],
    ['la cama para un labrador cual talla seria',['Talla: S, M y L.','La ficha no dice cuál talla conviene.','¿Quieres que te ayude una persona?'],[]],
]);
// ---------------------------------------------------------------- S3 Prices, offers and discounts
$check('prices',[
    ['a como la regadera',['$94.900'],[]],['cuanto bale la fuente',['$93.900'],[]],
    ['cuanto cuesta la cama para perro',['desde $79.900 hasta $129.900'],[]],
    ['cuanto me sale si llevo 2 lamparas',['2 unidades: $119.800, sin contar el envío.'],[]],
    ['que promociones tienen?',['Manguera','$69.900 en oferta (antes $89.900)'],['Regadera','%']],
    [['cuanto cuesta la regadera','uy muy cara, me hace un descuentico?'],['*Regadera','no puedo aplicar descuentos que no estén en la tienda'],['Manguera','%']],
    ['ultimo precio de la regadera en 50 mil?',['$94.900','no puedo aplicar descuentos'],['50.000']],
    ['tienen algo para gatos de menos de 100 mil?',['Dentro de ese presupuesto','Fuente'],['Cama']],
    ['tienen la cama talla L por menos de 100 mil?',['no tenemos algo disponible en ese presupuesto'],['Cama']],['tienen la cama talla S por menos de 100 mil?',['Dentro de ese presupuesto','Cama'],[]],['tienen la cama verde por menos de 100 mil?',['no tenemos algo disponible en ese presupuesto'],['Cama']],
    ['tienen el cojin azul por menos de 200 mil?',['no tenemos algo disponible en ese presupuesto'],['Cojín']],['tienen el cojin gris por menos de 200 mil?',['Dentro de ese presupuesto','Cojín'],[]],['tienes regaderas azules de menos de 200 mil?',['no tenemos algo disponible en ese presupuesto'],['Regadera']],
    ['tienes regaderas de menos de 20 mil?',['no tenemos algo disponible en ese presupuesto'],['$94.900']],
    ['cual es lo mas barato que tienen',['Lámpara LED de escritorio recargable: $59.900'],['Correa']],
]);
$late=new TestShop();$late->stale=[80];at(!str_contains(implode('',(new Sales($late))->about('que ofertas tienen',['offers'],[],'',true,false)[0]),'Regadera'),'prices: an offer that ended a minute ago is not one');
// While they talk about one product, the rest of the words are about it: real questions of buyers, word by word.
$bed='tienen el cojin?';$bag='me interesa la fuente';
$check('about one product',[
    [[$bag,'Es 100% impermeable, en caso de una lluvia dura le entra agua?'],['Esto dice la ficha: Bebedero','¿Quieres que te ayude una persona?'],['*Regadera','Tenemos estas opciones']],
    [[$bed,'Que color maneja para macho'],['*Cojín','Color: Negro y Gris (agotado: Azul).'],['No encontré']],
    [[$bed,'La espuma no hay necesidad de lavarla cierto?'],['La ficha dice: ','Funda lavable.','¿Te sirve?'],['No encontré']],
    [[$bed,'Buena noche es posible que los puedan hacer de 80 X 80?'],['Solo manejamos las medidas publicadas','¿Quieres que te ayude una persona?'],['unidades','$']],
    [[$bed,'tienes mas pequeño ?'],['Solo manejamos las medidas publicadas'],['Fuente','Cama']],
    [[$bed,'que precio tiene la talla XL ?'],['No manejamos *Cojín ortopédico para asiento* en talla XL.','Solo manejamos las medidas publicadas'],['Sí, ']],
    [[$bed,'Usted me puede vender una funda de repuesto'],['En la tienda no aparece por separado.','¿Quieres que te ayude una persona?'],['Sí, ']],
    [[$bed,'quisiera de la segunda fila la primera de izquierda a derecha. La tienes disponible?'],['No puedo ver a cuál foto te refieres. Color: Negro y Gris'],['Sí, ']],
    [[$bed,'lo necesito en azul o en su defecto negro'],['Sí, hay *Cojín ortopédico para asiento* en color Negro: $116.900. En color Azul no nos queda.'],['No manejamos']],[[$bed,'en negro o en gris?'],['Color: Negro y Gris','¿Cuál quieres?'],['No ']],
    [[$bed,'un gato que pesa 6.5 cabe?'],['Esto dice la ficha'],['unidades','Fuente']],
    // What was not understood to its last word gets the page and a person, never a yes.
    [[$bed,'tienes alguno igual para exteriores?'],['Tenemos *Cojín','Esto dice la ficha','¿Quieres que te ayude una persona?'],['Sí, ']],
    [[$bed,'Si se quiere quitar la mancha se daña?'],['Esto dice la ficha','¿Quieres que te ayude una persona?'],['¿Te sirve?']],
    [[$bed,'es para mi perrita cuando se baja de la cama'],[],['Cama para perro']],[[$bed,'cuanto vale la cama'],['Cama para perro'],['Cojín']],
    [[$bag,'si la quiero dividida que hago?'],['Esto dice la ficha','¿Quieres que te ayude una persona?'],['pedirlo aquí']],[[$bag,'la quiero para mi tia'],['Puedes pedirlo aquí'],['Esto dice']],[[$bed,'es posible escoger el color, me gustaria poder seleccionar el color negro para una finca'],['Sí, hay *Cojín','¿Quieres pedirlo?'],['persona']],
    [[$bag,'Si me sirve. Solo hacer el pago y listo verdad. Quiero dos paquetes'],['2 unidades: $187.800','Medios de pago: Pago contra entrega.'],[]],
    [[$bag,'tienen filtro de carbon?'],['La ficha dice: Bebedero automático de 2 litros con filtro de carbón.','¿Te sirve?'],['No encontré']],
    [[$bag,'A qué hora del día se debe tomar?'],['¿Quieres que te ayude una persona?'],['horario','cualquier hora','Atendemos']],
    [[$bag,'lo vendes de 1.50?'],['Solo manejamos las medidas publicadas'],['Sí, ']],[[$bag,'vendes mas de 2m'],['Solo manejamos las medidas publicadas'],['Sí, ']],
    [[$bag,'la caja viene por 120 unidades?'],[],['No alcanzan']],[[$bag,'requiero 15 unidades'],['15 unidades: $1.408.500'],['No alcanzan']],
    [[$bag,'cuanto puede llegar a durar'],['¿Quieres que te ayude una persona?'],['El costo y el tiempo']],
    [[$bag,'no me queda claro como funciona'],[],['Todavía hay']],
    [[$bed,'es una cama?'],[],['Cama para perro']],[[$bed,'el negro tiene textura?'],['Esto dice la ficha','¿Quieres que te ayude una persona?'],['Sí, ']],
    [['tienen algo para perros?','necesito 2'],['¿Cuál te interesa?'],['pagar/']],
    [[$bag,'solicito 8,40 m2, cuantas necesito'],[],['pagar/']],[['la cama para un labrador'],['Cama para perro'],['opciones']],
    [[$bed,'manejan la referencia Joop?'],['No encontré joop en la ficha'],['Tenemos']],[['me interesa la regadera','la tienen en gris?'],['viene en una sola presentación'],['Sí, ']],
    [[$bed,'venden celulares?'],['No encontré celulares en la ficha de *Cojín ortopédico para asiento* ni en los productos de la tienda.'],['Sí, ']],
    [[$bed,'y la regadera cuanto vale?'],['*Regadera','$94.900'],['Cojín']],[[$bed,'tienen algo para perros?'],['Cama para perro','Fuente'],[]],
    [[$bag,'se puede mandar a hacer mas grande? gracias'],['Solo manejamos las medidas publicadas: Bebedero automático de 2 litros'],['¡Con gusto!']],
]);
// ---------------------------------------------------------------- Ready to pay is only exactly what they asked for
$check('buying',[
    [['quiero la cama talla S verde','la llevo'],['Puedes pedirlo aquí, eligiendo color'],['pagar/']],[['quiero la cama talla S','la llevo'],['Puedes pedirlo aquí, eligiendo color'],['pagar/']],[['quiero la cama talla S cafe','la llevo'],['pagar/?86:1'],[]],
    ['quiero comprar el cojin negro o verde',['En color verde no lo manejamos.','Puedes pedirlo aquí'],['pagar/']],['quiero comprar el cojin azul o negro',['En color Azul no nos queda.','Puedes pedirlo aquí'],['pagar/']],['quiero comprar el cojin negro',['pagar/?82:1'],[]],
    ['quiero la lampara y la regadera, 2 unidades en total',['desde su página'],['pagar/']],[['necesito 10 fuentes','quiero 1 en blanco'],['pagar/?77:1'],['77:10']],[['necesito 10 fuentes','quiero una foto','la llevo en blanco'],['pagar/?77:10'],[]],[['necesito 10 fuentes','dame una blanca'],['pagar/?77:1'],['77:10']],
    ['quiero la cama talla S verde',['en talla S','En color verde no lo manejamos.','Puedes pedirlo aquí'],['pagar/']],
    [['tienen fuentes?','quiero 2 en blanco'],['2 unidades: $187.800','pagar/?77:2'],[]],
    ['quiero 2 lamparas y 3 regaderas',["pagar/?93:2,80:3\n",'2 de Lámpara','3 de Regadera'],[]],['quiero 2 de cada una, la lampara y la regadera',["pagar/?93:2,80:2\n"],[]],
    [['cuanto vale la regadera','quiero la regadera en gris'],['no tiene colores ni tallas para elegir','Puedes pedirlo aquí: https://tienda.test/p/80'],['pagar/']],[['cuanto vale la regadera','quiero la regadera'],["pagar/?80:1\n"],[]],
    ['quiero 20 lamparas y una regadera',['desde su página'],['pagar/']],
    [['tienen fuentes?','necesito 16 unidades'],['No alcanzan para 16: quedan 15 unidades.'],['pagar/','$1.502.400']],[['tienen fuentes?','necesito 15 unidades'],['15 unidades: $1.408.500'],['No alcanzan']],
    [['necesito 10 fuentes','en blanco','la llevo'],['pagar/?77:10','10 unidades: $939.000'],['77:1 ']],[['necesito 14 fuentes','la blanca'],['No alcanzan para 14: quedan 12 unidades.'],[]],
    [['cuanto vale la regadera','quiero 2 pilas'],[],['pagar/','2 unidades']],[['cuanto vale la regadera','quiero 2 destornilladores'],[],['pagar/','2 unidades']],
    [['tienen el cojin?','quiero uno azul y uno negro'],['En color Azul no nos queda.'],['pagar/']],[['tienen el cojin?','lo necesito en azul o en su defecto negro','quiero comprarlo'],['pagar/?82:1'],[]],
]);
// ---------------------------------------------------------------- What is already in the name, a part that is changed and an option that has to be seen
$check('page',[
    [['tienen la regadera de alta presion?','la regadera viene con filtro'],['La ficha dice: Regadera de mano con 3 modos y filtro'],['No tengo ese dato']],
    [['cuanto vale la regadera','es de alta presion'],['*Regadera de alta presión con filtro*: $94.900.','Regadera de mano con 3 modos'],['No tengo ese dato','Sí']],
    [['cuanto vale la lampara','quiero 2 lamparas'],['pagar/?93:2'],[]],[['precio del organizador','quiero el organizador de 10 niveles'],['pagar/?94:1'],['No alcanzan']],
    [['cuanto vale el organizador de zapatos','el organizador es de 10 niveles'],['*Organizador de zapatos 10 niveles*: $74.900.'],['No tengo ese dato','Sí']],
    [['cuanto vale la fuente','se le puede cambiar el filtro de carbon?'],['La ficha dice: Bebedero automático de 2 litros con filtro de carbón.'],['cambios, devoluciones']],
    [['cuanto vale la fuente','a la fuente se le pueden cambiar las pilas?'],['¿Quieres que te ayude una persona?'],['cambios, devoluciones']],
    [['cuanto vale el cojin','cual es el color gris?'],['en color Gris: $116.900.','Las fotos están en su página: https://tienda.test/p/81'],[]],
    [['cuanto vale el cojin','y en gris?'],['en color Gris: $116.900.'],['Las fotos']],
]);
$pay=static fn(string $q):string=>(new Sales(new TestShop()))->payments((new Sales(new TestShop()))->read($q));
foreach(['Se cancela con tarjeta?','puedo cancelar con nequi','reciben tarjeta o en efectivo?'] as $q)at(str_starts_with($pay($q),'Por ahora el único medio de pago es contra entrega'),"payments: «{$q}» is not a yes: ".$pay($q));
foreach(['se cancela al recibir?','se cancela en efectivo?','manejan contra entrega'] as $q)at(str_starts_with($pay($q),'Sí, puedes pagar contra entrega'),"payments: «{$q}» is: ".$pay($q));
foreach([['me envias fotos de la lampara?',['photos']],['me puede enviar informacion de la fuente',['info']],['enviame el catalogo',['catalogue']],['me envias los colores que hay',['colours','stock']],['me envias el link de la regadera',['buy']],['me la envian a cali?',['shipping']],['me envias fotos y cuanto cuesta el envio?',['photos','shipping']],
    ['Hay stock de regaderas? Hacen envios a Cali? Y si me llega dañada?',['returns','shipping','stock']],['y si me llega dañado que pasa?',['returns']],['Y si me llega dañada por la transportadora?',['returns']],['si sale mala por culpa de la bateria que hago',['returns']],['puedo devolverlo si no sirve? cuanto demora el envio?',['returns','shipping']]] as [$q,$topics]){$found=Meaning::topics((new Sales(new TestShop()))->read($q));sort($found);at($found===$topics,"every question of the message: «{$q}»: ".implode(',',$found));}
foreach(['no me ha llegado el pedido y necesito la guia'=>'delivery_problem','no he recibido la guia'=>'','no he recibido por correo la guia'=>'','no me ha llegado el pedido ni la guia'=>'delivery_problem','no me han enviado el numero de guia'=>'','no he recibido la guia y tampoco me ha llegado el pedido'=>'delivery_problem','el pedido no ha llegado, tienen la guia?'=>'delivery_problem','no me ha llegado el correo con la guia'=>'','no he recibido el codigo de guia'=>'','no me ha llegado el codigo de rastreo de la guia'=>''] as $q=>$why)at(Meaning::forPerson((new Sales(new TestShop()))->read($q),$q)===$why,"a parcel that did not arrive and a number that did not: «{$q}»");
echo "BCC sales talk: OK\n";
