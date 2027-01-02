<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Words as people write them in a chat: without accents, plurals, diminutives or small typos. */
final class Words
{
    public const COLOURS=['blanco','negro','gris','azul','rojo','verde','amarillo','rosado','rosa','morado','lila','violeta','naranja','beige','cafe','marron','plateado','dorado','vinotinto','celeste','turquesa','crema','transparente','fucsia'];
    private const SAME=['rosa'=>'rosado','marron'=>'cafe','violeta'=>'morado','lila'=>'morado'];
    private const SHORT=['q'=>'que','k'=>'que','qe'=>'que','ke'=>'que','xq'=>'por que','pq'=>'por que','porq'=>'por que','x'=>'por','d'=>'de','pa'=>'para','bn'=>'buen','tmb'=>'tambien','tb'=>'tambien','dnd'=>'donde','cto'=>'cuanto','cnto'=>'cuanto',
        'xfa'=>'por favor','xfavor'=>'por favor','porfa'=>'por favor','porfis'=>'por favor','porfavor'=>'por favor','bale'=>'vale','kiero'=>'quiero','kero'=>'quiero','info'=>'informacion','contraentrega'=>'contra entrega','asta'=>'hasta','aser'=>'hacer'];
    /** What the assistant listens for: a word written almost like one of these is read as it. */
    private const KEYS='precio cuesta cuanto envio envios envian enviar devolucion devoluciones devolver garantia color colores talla tallas disponible disponibles descuento promocion promociones oferta pedido catalogo factura tarjeta transferencia contraentrega direccion horario asesor cancelar comprar informacion';
    /** Words of their own that look like the ones above. */
    private const OTHERS='toalla toallas taza tazas tabla tablas talle calor caloras colar collar collares cesta cestas cuerda cuerdas cuarto cuento envase envases oferente perdido perdida perdidos medido comparar comprarse preciso precisa fractura tarjetero tarjeteros horno asado asador enviado enviada enviados directorio cancha cambiador coloreado';
    /** Never the name of a product. */
    private const COMMON='a aca ademas ahi ahora al algo alguien algun alguna algunas alguno algunos alla amigo amiga ante apartamento aqui asi aun barrio bien bendiciones bonita bonito buen buena buenas bueno buenos cada casa casi cliente clientes como con cual cuales cualquier cuando cuanta cuantas cuanto cuantos dale de del demas desde dia dias disculpa disculpe donde el ella ellos empresa en entonces entre era es esa esas ese eso esos esposa esposo esta estan estaba estas este esto estos estoy excelente favor feliz fue gente gracias ha habra hace hacen hacer haceme hacerme hago haria hasta hay he hey hice hijo hija hola holi hoy la las le les linda lindo listo lo local los mama mas me mi mira mire mirando mis mucha mucho muchos muy nada negocio ni ningun ninguna no nos o oiga ok otra otras otro otros oye par para pena perdon perfecto pero persona poco podria podrian por porque pueblo puede pueden puedes puedo pues que quien resto se sabe saben saber sabes sea ser sera seria serian si sin sobre son solo solamente soy su super sus tal tambien tampoco tan te tenga tener tengo todavia toda todas todo todos tu tus un una unas unica unicamente unico uno unos urgente usted ustedes adulta adulto amable amables caso cierto cual estilo hembra igual izquierda derecha fila luego macho modo necesidad elegir escoger seleccionar debo deberia cuenta poder puedan puedas pudiera quedaria llegaria diferente acuerdo claro confirma confirmame confirmar confirmarme confirme confirmeme confirmen confirmo defecto deseo ejemplo entiendo especial exacto final gustado idea incluso interes jueves lunes martes miercoles viernes sabado mes meses momento motivo navidad ojala pasar pensando preguntar pregunto prefiero primero razon recibir responder respuesta semana semanas seguro solicitar solicito supongo tema tiempo totalmente veces vez vivo opcion opciones parece posible realmente seleccion tambien verdad va van varias varios vecina vecino recomienda recomiendan recomiendame recomiendas recomendas recomendame recomendar recomendacion ver vi viendo vio voy y ya yo dos tres cuatro cinco seis diez mil pesos
        ciudad comprando comprar comprarla comprarlo compre compro compra cotizacion cotizar decir deme dame das dan dice dicen diga digame gusta gustaria gusto informacion interesa interesada interesado llevar llevarla llevarlo llevaria llevo manda mandan mandar mandas mande mostrar mostro muestra muestrame necesita necesito ofrecen orden ordenar pagina pedir pedirla pedirlo pedido pedidos pide pido queda quedan quedo queria quiere quieren quiero quisiera regala regalame regalan regalas regalo regalar tiene tienen tienes tendra tendran tienda trae traen venden vende viene vienen web whatsapp facebook instagram tiktok anuncio publicacion
        disponible disponibles disponibilidad stock existencia existencias unidad unidades precio precios valor vale valen cuesta cuestan costo costos cobra cobran cobrar sale salen saldria color colores tono tonos talla tallas tamano tamanos medida medidas modelo modelos referencia referencias producto productos articulo articulos catalogo foto fotos imagen imagenes video videos link enlace detalle detalles caracteristicas envio envios envia envian enviar envie entrega entregan entregas llega llegan llegar llego demora demoran tarda tardan domicilio domicilios vereda municipio pago pagos pagar contra efectivo tarjeta transferencia nequi daviplata pse descuento descuentos descuentico rebaja rebajas promocion promociones oferta ofertas combo combos barata baratas barato baratos cara caras carisima carisimo caro caros economica economico garantia devolucion devoluciones devolver cambio cambios cambiar dinero plata asesor asesora ayuda ayudame ayudar pregunta consulta duda sirve sirven funciona funcionan incluye maximo menor menos mayor presupuesto cerca manana rapido nuevo nueva nuevos nuevas original originales calidad tipo clase cosa cosas misma mismo siempre nunca grande grandes mediana mediano medianas pequena pequeno pequenas pequenos chiquita chiquito separa separame aparta apartame reserva reservar correo numero telefono nombre apellido uy ay noche noches tarde tardes saludos senor senora';
    private static ?array $common=null;

    /** Lowercase, without accents, emojis or punctuation, and with the short forms of a chat written out. */
    public static function plain(string $text): string
    {
        $text=strtr(mb_strtolower(strip_tags($text),'UTF-8'),['á'=>'a','é'=>'e','í'=>'i','ó'=>'o','ú'=>'u','ü'=>'u','ñ'=>'n']);
        $text=(string)preg_replace(['/(\d),(\d{1,2})(?!\d)/','/[^a-z0-9@.$%+#\s-]+/u','/(?<!\d)\.|\.(?!\d)/'],['$1.$2',' ',' '],$text);
        $text=(string)preg_replace('/\s+/',' ',$text);
        $text=(string)preg_replace('/\b(color|modelo|diseno|opcion|referencia|talla|letra|tipo) ([a-z])(?![a-z0-9])/','$1 $2_',$text); // "el color D" is a letter, not "de"
        return trim((string)preg_replace(['/\s+/','/_/'],[' ',''],(string)preg_replace_callback('/(?<![a-z0-9])[a-z]+(?![a-z0-9_])/',static fn(array $m):string=>self::SHORT[$m[0]]??$m[0],$text)));
    }

    /** A message of a customer: as plain(), and with the words that matter spelled right, except the ones that name something of the shop. Its first thousand letters say enough. */
    public static function read(string $text,?Catalogue $shop=null): string
    {
        static $others=null;$others??=array_flip(explode(' ',self::OTHERS));$keys=explode(' ',self::KEYS);
        return (string)preg_replace_callback('/[a-z]{5,}/',static function(array $m) use($keys,$others,$shop):string{
            if(isset($others[$m[0]])||isset(self::common()[$m[0]])||$shop?->names($m[0]))return $m[0];$best=$m[0];$most=.5;
            foreach($keys as $key)if(($like=self::likeness($m[0],$key))>$most){$most=$like;$best=self::SHORT[$key]??$key;}return $best;
        },self::plain(mb_substr($text,0,1000)));
    }

    /** The part of a word that plurals, gender and diminutives do not change. */
    public static function root(string $word): string
    {
        static $known=[];if(isset($known[$word]))return $known[$word];if(count($known)>8000)$known=[];
        return $known[$word]=self::cut($word);
    }

    private static function cut(string $word): string
    {
        if(strlen($word)<=3||ctype_digit($word))return $word;
        if(preg_match('/^(.{2,})ces$/',$word,$m)===1)return $m[1].'z';
        if(preg_match('/^(.{3,}[^aeiou])es$/',$word,$m)===1)$word=$m[1];
        elseif(strlen($word)>4&&str_ends_with($word,'s'))$word=substr($word,0,-1);
        if(preg_match('/^(.{3,})it[oa]$/',$word,$m)===1)return $m[1];
        return (string)preg_replace('/^(.{3,})[oa]$/','$1',$word);
    }

    /** @return list<string> roots of the words that could name something, from a text already plain */
    public static function content(string $text): array
    {
        $common=self::common();preg_match_all('/(?<![a-z0-9])[a-z][a-z0-9]{2,}/',$text,$m);
        return array_values(array_unique(array_map(self::root(...),array_filter($m[0],static fn(string $w):bool=>!isset($common[$w])&&!isset($common[(string)preg_replace('/s$/','',$w)])&&!isset(self::tints()[self::root($w)])))));
    }

    private static function common(): array { return self::$common??=array_flip([...preg_split('/\s+/',self::COMMON),...self::COLOURS]); }

    /** From 0 to 1: one wrong letter in a word, two in a long one or two swapped, and the first one right. Under .7 it may be another word: "cocina" and "cojín". */
    public static function likeness(string $a,string $b): float { return $a===$b?1.0:self::alike(self::sound($a),self::sound($b)); }

    /** The same for two words already turned into their sound. */
    public static function alike(string $a,string $b): float
    {
        if($a===$b)return .95;
        $long=strlen($a);$other=strlen($b);$short=min($long,$other);if($short<5||abs($long-$other)>2||$short>40||$a[0]!==$b[0])return 0.0;$far=levenshtein($a,$b);
        if($far===1)return $short>5||$long!==$other?.75:.6;
        return $far===2&&($short>=9||($long===$other&&count_chars($a,1)===count_chars($b,1)))?.75:0.0;
    }

    /** Letters that sound the same in Colombia are the same letter. */
    public static function sound(string $w): string
    {
        static $known=[];if(count($known)>8000)$known=[];
        return $known[$w]??=(string)preg_replace(['/m(?=[bpv])/','/h/','/v/','/z/','/c(?=[ei])/','/ll/','/g(?=[ei])/','/qu(?=[ei])/','/c/'],['n','','b','s','s','y','j','k','k'],$w);
    }

    /** @return list<string> colours in a plain text, each with one name */
    public static function colours(string $text): array
    {
        preg_match_all('/[a-z]+/',$text,$m);$out=[];foreach($m[0] as $word)if(isset(self::tints()[$root=self::root($word)]))$out[self::tints()[$root]]=1;
        return array_keys($out);
    }

    /** @return array<string,string> root => the name used for that colour */
    private static function tints(): array
    { static $tints=[];if($tints===[])foreach(self::COLOURS as $colour)$tints[self::root($colour)]=self::SAME[$colour]??$colour;return $tints; }
}

/** Products by the words they are called and described with, prepared once: a chat cannot wait for every page to be read again. */
final class Catalogue
{
    /** @var list<array{id:int,name:string,group:string,text:string,min:int,sale:bool,in_stock:bool}> */
    public readonly array $rows;
    /** @var array<int,int> id => place in $rows */
    private array $places=[];
    /** @var list<string> */
    private array $heads=[];
    /** Places of each word, by its first letter. @var array<string,array<string,array<int,int>>> */
    private array $names=[];
    private ?array $pages=null;

    public function __construct(array $rows)
    {
        $this->rows=array_values($rows);
        foreach($this->rows as $i=>$p){$this->places[$p['id']]=$i;$this->heads[$i]=self::head($p['name']);self::add($this->names,$p['name'].' '.$p['group'],$i);}
    }

    private static function add(array &$list,string $text,int $i): void
    { foreach(Words::content(Words::plain($text)) as $word){$sound=Words::sound($word);if($sound!=='')$list[$sound[0]][$sound][$i]=$i;} }

    /** The word a product is called by: "Mini lavadora plegable" is a lavadora. */
    public static function head(string $name): string
    { foreach(Words::content(Words::plain($name)) as $word)if(!in_array($word,['mini','set','kit','jueg','comb','par','paquet','pack','super','nuev'],true))return $word;return ''; }

    public function headOf(int $id): string { return isset($this->places[$id])?$this->heads[$this->places[$id]]:''; }

    /** Places of the products called by one of these words. @param list<string> $words @return array<int,int> */
    public function called(array $words,float $like): array
    {
        $out=[];$sounds=array_map(Words::sound(...),$words);
        foreach($this->heads as $i=>$head)foreach($sounds as $sound)if($head!==''&&Words::alike($sound,Words::sound($head))>=$like){$out[$i]=$i;break;}
        return $out;
    }

    /** Whether something of the shop is called like this, letter by letter. */
    public function names(string $word): bool { $sound=Words::sound(Words::root($word));return $sound!==''&&isset($this->names[$sound[0]][$sound]); }

    /** How much each product has to do with a word: 1 in its name, a third in its page. @return array<int,float> */
    public function hits(string $word,bool $deep): array
    {
        if($deep&&$this->pages===null){$this->pages=[];foreach($this->rows as $i=>$p)self::add($this->pages,$p['text'],$i);}
        $out=[];$sound=Words::sound($word);if($sound==='')return [];
        foreach([[1.0,$this->names],[.35,$deep?$this->pages:[]]] as [$weight,$list]){
            $same=isset($list[$sound[0]][$sound]); // then the ones that only look like it hardly count
            foreach($list[$sound[0]]??[] as $other=>$places)if(($like=Words::alike($sound,(string)$other)*$weight*($same&&$other!==$sound?.4:1))>0)foreach($places as $i)if($like>($out[$i]??0))$out[$i]=$like;
        }
        return $out;
    }
}
