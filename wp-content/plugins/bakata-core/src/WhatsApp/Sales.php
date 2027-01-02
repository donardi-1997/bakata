<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * What to say about the products: which one they mean, what there is left of it, what its page answers and how to buy it.
 * It never affirms what it did not understand: then it shows the page and offers a person.
 */
final class Sales
{
    public const OFFER='¿Quieres que te ayude una persona?';
    public const CLOSE='¿Quieres pedirlo?';
    public const FITS='¿Te sirve?';
    public const WHICH='¿Cuál quieres?';
    public const WHICH_ONE='¿Cuál te interesa?';

    private ?Catalogue $catalogue=null;

    public function __construct(private Shop $shop) {}

    private function catalogue(): Catalogue { return $this->catalogue??=new Catalogue($this->shop->index()); }

    /** A message in plain words, without touching what is sold here: "toallas" are not "tallas". */
    public function read(string $text): string { return Words::read($text,$this->catalogue()); }

    /** Whether the text names something that is sold here. */
    public function knows(string $text): bool { return $this->find($text,false)[0]!==[]; }

    /**
     * @param list<string> $topics what they ask about
     * @param list<array{shop:bool,text:string,at:int}> $past the chat, newest first
     * @param string $ad the ad that opened the chat
     * @param bool $asking the message has a question mark
     * @param bool $offered the last thing they read was the offer of a person
     * @return array{0:list<string>,1:string} what to say, and the question that closes it
     */
    public function about(string $text,array $topics,array $past,string $ad,bool $asking,bool $offered): array
    {
        $asks=static fn(string ...$t):bool=>array_intersect($topics,$t)!==[];$others=$asks(...Meaning::GENERAL);$load=fn(array $ids):array=>array_values(array_filter(array_map($this->shop->product(...),$ids)));
        // The first ones that may fit, read again now: a big shop is not loaded for one message.
        $first=fn(callable $may,?callable $by=null):array=>$load(array_column(array_slice((static function(array $rows) use($by):array{if($by!==null)usort($rows,$by);return $rows;})(array_values(array_filter($this->catalogue()->rows,$may))),0,12),'id'));
        // "¿Con qué transportadora mandan?" is not about a pet carrier.
        [$ids,$unknown,$sought]=$this->find((string)preg_replace('/\b(?:que|cual(?:es)?) transportadoras?\b/',' ',$text),!$others);$before=$this->mentioned($past);$option=Words::colours($text)!==[]||Meaning::has($text,'^(?:y |pero )?(?:la |el |en |talla )*(?:xs|s|m|l|xl|xxl|pequen[oa]|median[oa]|grande)$');
        if($ids===[]&&count($before)>1&&($n=$this->ordinal($text,count($before)))!==null)$ids=[$before[$n]];
        $listed=count($before)>1&&array_intersect($before,$ids)!==[];if($listed)$ids=array_values(array_intersect($before,$ids));
        $about=count($before)===1?$this->shop->product($before[0]):null;
        // "¿Qué me recomiendas para un gato?" asks for a product, not for what the page of the one in the chat says.
        $pick=$ids!==[]&&Meaning::has($text,Meaning::PICK)&&!Meaning::has($text,'\btallas?\b|\btamanos?\b|\bcomo\b|\blava|\blimpi');
        if($pick)$topics=array_values(array_diff($topics,['details','info','stock']));
        if($about!==null&&!$pick&&!Meaning::has($text,'\balgo (?:para|de)\b|\botr[oa]s? (?:cosa|producto|articulo)|\b(?:que|algo) mas\b')&&!$asks('cheap','catalogue')){
            // While they talk about one product, another one has to be called by its name: "¿le entra agua?" is not about the water fountain.
            $ids=$this->renamed($text,$about,$ids);$thing=$ids===[]?$this->thing($text):'';
            if($thing!==''&&in_array(Words::root($thing),$this->unread($about,$text),true))return [['No encontré '.$thing.' en la ficha de *'.$about['name'].'* ni en los productos de la tienda.'],self::OFFER];
            // "¿Tienen filtro de carbón?" asks for a part of it, not whether there is any left.
            if($thing!==''&&$asks('stock')&&!$asks('details')&&Words::content($thing)!==[]&&Words::likeness(Words::root($thing),Catalogue::head($about['name']))<.7)$topics=[...array_diff($topics,['stock']),'details'];
            if($ids===[]&&$topics===[]&&!$option&&!$offered&&Words::content($text)!==[]&&($asking||substr_count($text,' ')>=4||Meaning::has($text,'^(?:que|cual|como|cuant[oa]s?|hasta|se|es)\b')))$topics=['details'];
            $asks=static fn(string ...$t):bool=>array_intersect($topics,$t)!==[];
        }
        $budget=SalesContext::budget($text);
        if($budget!==null&&Meaning::has($text,'\bmenos de|\bhasta|\bpresupuesto|\bmaximo|\bpor debajo|\btengo')){
            // The price that counts is the one of what they ask for: "la cama talla L por menos de 100 mil".
            $colours=Words::colours($text);$inside=function(array $p) use($budget,$text,$colours):bool{
                if($p['variants']===[])return $p['in_stock']&&$p['min']<=$budget&&($colours===[]||array_intersect($colours,Words::colours(Words::plain($p['name'].' '.$p['text'])))!==[]);
                $want=$this->wanted($p,$text);return $this->missing($p,$text)===[]&&array_filter($p['variants'],static fn(array $v):bool=>$v['in_stock']&&$v['price']<=$budget&&array_diff_assoc($want,$v['options'])===[])!==[];
            };
            $fit=array_values(array_filter($ids!==[]?$load($ids):$first(static fn(array $p):bool=>$p['in_stock']&&$p['min']<=$budget),$inside));
            return [[$fit===[]?'Por ahora no tenemos algo disponible en ese presupuesto.':"Dentro de ese presupuesto hay:\n".$this->list($fit)],''];
        }
        if($ids===[]&&$before!==[]&&$asks('dear')&&!$asks('offers'))$ids=array_slice($before,0,1);
        if($ids===[]&&$asks('offers','cheap','catalogue','dear')){
            $left=static fn(array $p):bool=>$p['in_stock'];$cheap=static fn(array $a,array $b):int=>$a['min']<=>$b['min'];
            if($asks('cheap')||$asks('catalogue')){
                $all=array_values(array_filter($first($left,$asks('cheap')?$cheap:null),$left));if($all===[])return [[$this->notSold([])],''];
                if($asks('cheap')){usort($all,$cheap);return [["Lo más económico que tenemos disponible:\n".$this->list(array_slice($all,0,3))],self::WHICH_ONE];}
                return [["Estos son algunos de nuestros productos:\n".$this->list($all)."\n\nLos ves todos en ".$this->shop->about()['url']],self::WHICH_ONE];
            }
            $sale=array_values(array_filter($first(static fn(array $p):bool=>$p['in_stock']&&$p['sale']),static fn(array $p):bool=>$p['in_stock']&&$p['before']>$p['min']));
            return [[$sale===[]?'Por ahora no hay promociones publicadas. Los precios de la tienda son los vigentes.':"Estas son las ofertas publicadas:\n".$this->list($sale)],''];
        }
        if($ids===[]&&$ad!==''&&$before===[]){$ids=$this->find($this->read($ad),false)[0];if($ids!==[])$topics[]='info';}
        $follow=!$pick&&($ids===[]||$ids===$before);
        if($ids===[]){
            $mine=['colours','sizes','price','stock','photos','details','measure','part','buy','dear',...($before!==[]?['info']:[])];
            if($about===null&&$unknown!==[]&&$sought&&!$others&&!$option&&$asks('stock','price','buy'))return [[$this->notSold([])],''];
            if(!$asks(...$mine)&&!$option)return [[],''];
            if($before===[]&&$others)return [[],'']; // the rest of the message has its own answer
            if($before===[]&&$asks('buy'))return [['Puedes comprar en '.$this->shop->about()['url'].': eliges el producto, llenas tus datos y confirmas el pedido. Si prefieres hacerlo por aquí, escribe *asesor*.'],'¿Qué producto buscas?'];
            if($before===[])return [['¿De qué producto me hablas? Por ejemplo: '.$this->names(array_slice(array_column($this->catalogue()->rows,'name'),0,3)).'.'],''];
            if(count($before)>1)return [["Tenemos estas opciones:\n".$this->list($load($before))],self::WHICH_ONE];
            $ids=$before;
        }elseif($about===null&&!$listed&&$unknown!==[]&&$sought&&!$others&&$asks('stock','price','buy'))return [[$this->notSold(array_slice($load($ids),0,2))],''];
        $found=$load($ids);usort($found,static fn(array $a,array $b):int=>$b['in_stock']<=>$a['in_stock']);$found=array_slice($found,0,4);if($found===[])return [[$this->notSold([])],''];
        if(count($found)>1&&$asks('buy')&&!($listed&&count($ids)===count($before))){
            $loose=Meaning::has($text,'\btotal\b|\b(?:\d{1,3}|dos|tres|cuatro|cinco|seis|diez) (?:unidad|und\b|paquet|caja|par(?:es)?\b)'); // of which one?
            $units=[];foreach($found as $p){$n=$loose?0:$this->quantity($text,$p)??1;$units[$p['id']]=$p['in_stock']&&$p['variants']===[]&&($p['stock']===null||$n<=$p['stock'])?$n:0;}
            $link=in_array(0,$units,true)?'':$this->shop->buyLink($units);$many=max($units)>1?' ('.$this->names(array_map(static fn(array $p):string=>$units[$p['id']].' de '.$p['name'],$found)).')':'';
            return [[$this->list($found)."\n".($link!==''?'Aquí quedan listos para confirmar tu compra'.$many.': '.$link:'Puedes pedir cada uno desde su página, o agregarlos todos al carrito.'),$this->payments()],''];
        }
        if(count($found)>1)return [["Tenemos estas opciones:\n".$this->list($found)],self::WHICH_ONE];
        $said=[];foreach($past as $m)if(!$m['shop']){$old=$this->read($m['text']);$said[]=$old;if(in_array($found[0]['id'],$this->find($old,false)[0],true))break;}
        return $this->tell($found[0],$text,$topics,$follow,$said,$asking);
    }

    /** Products named in the text, best first; words that name nothing we sell; and whether what they look for is one of these. @return array{list<int>,list<string>,bool} */
    private function find(string $text,bool $deep): array
    {
        $shop=$this->catalogue();$asked=array_slice(Words::content($text),0,40);if($shop->rows===[]||$asked===[])return [[],$asked,false];
        $score=[];$unknown=[];$unnamed=[];$whole=null;
        foreach($asked as $word){
            $hits=$shop->hits($word,$deep);if($hits===[]){$unknown[]=$word;continue;}
            $named=array_filter($hits,static fn(float $like):bool=>$like>=.7);if($named===[])$unnamed[]=$word;$whole=$whole===null?$named:array_intersect_key($whole,$named);
            foreach($hits as $i=>$like)$score[$i]=($score[$i]??0)+$like*log(1+count($shop->rows)/count($hits));
        }
        // "La fuente ¿viene con adaptador de pared?" is about the fountain, not about what goes on a wall.
        foreach([.95,.7] as $like)if(($called=$shop->called($asked,$like))!==[]){$score=array_intersect_key($score,$called);break;}
        $first=preg_match('/\b(?:tiene[ns]?|vende[ns]?|hay|manejan?|busco|buscando|necesito|quiero|precio de|vale|cuesta|consigo|quedan?|comprar) (.+)/',$text,$m)===1?(Words::content($m[1])[0]??''):'';
        if($score===[])return [[],$unknown,$first!==''];
        if($whole&&($all=array_intersect_key($score,$whole))!==[])$score=$all; // the one with every word asked for
        arsort($score);$top=reset($score);
        return [array_slice(array_map(static fn(int $i):int=>$shop->rows[$i]['id'],array_keys(array_filter($score,static fn(float $s):bool=>$s>=$top*.6))),0,12),[...$unknown,...$unnamed],in_array($first,[...$unknown,...$unnamed],true)];
    }

    /** Other products that the text calls by the first word of their name; none when they keep talking about $about. @param list<int> $found @return list<int> */
    private function renamed(string $text,array $about,array $found): array
    {
        $own=Words::content(Words::plain($about['name'].' '.$about['text']));$said=array_filter(Words::content($text),static fn(string $w):bool=>array_filter($own,static fn(string $o):bool=>Words::likeness($w,$o)>.7)===[]);$out=[];
        // "¿Y la regadera?", "¿tienen camas?"; not "para cuando se baja de la cama".
        if(Meaning::has($text,'^(?:y )?(?:es|son|como|parece)\b'))return [];
        $said=array_values($said);preg_match_all('/(?:^(?:[a-z]+ ){0,4}|\b(?:tiene[ns]?|vende[ns]?|manejan?s?|hay|quiero|quisiera|busco|buscando|necesito|interesan?|valen?|cuestan?|precio de|comprar|ver|cotizar) (?:[a-z]+ ){0,2})([a-z]+)/',$text,$m);$start=array_slice(explode(' ',$text),0,5);$called=Words::content(implode(' ',[...$start,...$m[0]]));
        foreach($found as $id){$head=$this->catalogue()->headOf($id);if($id!==$about['id']&&array_filter($said,static fn(string $w):bool=>Words::likeness($w,$head)>=.95&&in_array($w,$called,true))!==[])$out[]=$id;}
        return $out!==[]&&array_filter(Words::content($text),static fn(string $w):bool=>Words::likeness($w,Catalogue::head($about['name']))>.7)!==[]?[$about['id'],...$out]:$out;
    }

    /** What they ask for after the verb: "¿tienen celulares?", "¿manejan la referencia Joop?". */
    private function thing(string $text): string
    {
        if(preg_match('/\b(?:venden?|vendes|tienen|tienes|manejan?|manejas|hay|busco|consigo) (.+)/',$text,$m)!==1)return '';
        foreach(array_slice(explode(' ',$m[1]),0,6) as $word){
            if(strlen($word)>=4&&Words::content($word)!==[])return $word;
            if(!ctype_digit($word)&&preg_match('/^(?:l[ao]s?|el|un[ao]?s?|algun[ao]?s?|ustedes|tambien|referencia|marca|modelo|tipo|otr[ao]s?|est[ae]|es[ae]|y|o)$/',$word)!==1&&Words::content($word)===[])return '';
        }
        return '';
    }

    /** Products of the last message that named any, in the order they were named. @return list<int> */
    private function mentioned(array $past): array
    {
        foreach($past as $m){
            if($m['shop']&&str_contains($m['text'],'Por ejemplo: '))continue;
            $ids=[];foreach($this->catalogue()->rows as $p)if(($at=strpos($m['text'],$p['name']))!==false)$ids[$p['id']]=$at;
            asort($ids);$ids=array_keys($ids);if($ids===[]&&!$m['shop'])$ids=$this->find($this->read($m['text']),false)[0];
            if($ids!==[])return array_slice($ids,0,4);
        }
        return [];
    }

    /** "La segunda", "el 2", "la última". */
    private function ordinal(string $text,int $count): ?int
    {
        foreach(['primer','segund','tercer','cuart'] as $i=>$word)if(Meaning::has($text,'\b'.$word.'[oa]?\b'))return $i<$count?$i:null;
        if(Meaning::has($text,'\bultim[oa]\b'))return $count-1;
        return preg_match('/^(?:la |el |opcion |numero )*([1-4])$/',$text,$m)===1&&(int)$m[1]<=$count?(int)$m[1]-1:null;
    }

    private function notSold(array $near): string
    {
        $groups=array_values(array_unique(array_filter(array_column($this->catalogue()->rows,'group'))));
        return 'No encontré ese producto en la tienda.'.($near!==[]?" Lo más parecido:\n".$this->list($near)."\n\n":($groups!==[]?' Tenemos productos de '.$this->names(array_slice($groups,0,4)).'. ':' ')).'Puedes verlos todos en '.$this->shop->about()['url'];
    }

    /** One product: first the exact answer, then where to see or buy it. @return array{0:list<string>,1:string} */
    private function tell(array $p,string $text,array $topics,bool $follow,array $said,bool $asking): array
    {
        $asks=static fn(string ...$t):bool=>array_intersect($topics,$t)!==[];$name='*'.$p['name'].'*';$lines=[];$doubt=$told=false;$n=$asks('measure')?null:$this->quantity($text,$p);
        $fits=static fn(array $want,bool $free):array=>array_values(array_filter($p['variants'],static fn(array $v):bool=>array_diff_assoc($want,$v['options'])===[]&&(!$free||$v['in_stock'])));
        $now=$want=$this->wanted($p,$text);$none=$this->missing($p,$text);$asked=$this->asked($p,$text);$gone=[];foreach($now as $k=>$v)foreach($asked[$k] as $x)if($x!==$v)$gone[]=mb_strtolower($k).' '.$x;
        // What was chosen before in the chat still counts, while there is any left.
        if($want!==[]||$asks('buy','price','stock')){$all=$want;foreach($said as $old)$all+=$this->wanted($p,$old);if($all!==$want&&$fits($all,true)!==[])$want=$all;}
        if($n===null&&!$asks('measure')&&($now!==[]||$asks('buy','price','stock')))foreach($said as $old)if(($n=$this->quantity($old,$p))!==null)break; // and how many
        $mixed=$n===0;$n=max(1,$n??1);$free=$fits($want,true);$some=$p['in_stock']&&($want===[]?$none===[]:$free!==[]);$cost=$this->price($want!==[]&&$free!==[]?['min'=>min(array_column($free,'price')),'max'=>max(array_column($free,'price')),'before'=>0]:$p);
        $stock=$p['variants']===[]?$p['stock']:(in_array(null,$units=array_column($free,'stock'),true)?null:array_sum($units));$sure=!$asks(...Meaning::GENERAL,...['details','dear','measure','part']);
        $letter=array_filter($none,static fn(string $x):bool=>str_starts_with($x,'talla '))!==[]&&!array_key_exists('Talla',$p['variants'][0]['options']??[]);$other=$letter||($asks('measure')&&!$this->published($p,$text));$unread=$asks(...Meaning::GENERAL)?[]:$this->unread($p,$text);
        // "Lo quiero dividido": the word after the verb is part of what they want; "lo quiero para mi tía" is not.
        if($asks('buy'))$unread=preg_match('/\b(?:quiero|necesito|llevo|compro) (?:l[ao]s? |una? |en )*([a-z]{4,})/',$text,$m)===1?array_values(array_intersect($unread,[Words::root($m[1])])):[];
        elseif($now!==[]&&count($unread)===1&&!$asks('details'))$unread=[];$picture=Meaning::has($text,Meaning::PICTURE)&&!$other&&$now===[]&&$none===[];$part=$asks('part')&&!Meaning::has(Words::plain($p['name']),'\brepuesto|\badicional|\bextra');

        $single=$p['variants']===[]&&($asks('colours','sizes')||Words::colours($text)!==[])&&!str_contains(Words::plain($p['name'].' '.$p['text']),Words::colours($text)[0]??'-');
        if($none!==[]&&$now===[])$lines[]='No manejamos '.$name.' en '.$this->names($none).'.'.($letter?'':$this->instead($p,[]));
        elseif($want!==[]&&$free===[])$lines[]=($fits($want,false)===[]?'No manejamos ':'Por ahora no nos queda ').$name.' en '.$this->called($want).'.'.$this->instead($p,$want);
        elseif(!$p['in_stock'])$lines[]='Por ahora no tenemos existencias de '.$name.'.'.$this->similar($p);
        elseif($now!==[]||($want!==[]&&!$follow))$lines[]=($unread!==[]||($asks('buy')&&!$asks('stock'))?'':'Sí, hay ').$name.' en '.$this->called($want).': '.$cost.'.'.($none!==[]?' En '.$this->names($none).' no lo manejamos.':'').($gone!==[]?' En '.$this->names($gone).' no nos queda.':'').($asks('buy')?'':($this->options($p,$want,false)?:$this->also($p,$want)));
        elseif($asks('dear'))$lines[]='El precio publicado de '.$name.' es '.$cost.'; no puedo aplicar descuentos que no estén en la tienda.';
        elseif($single)$lines[]=$name.' viene en una sola presentación: no tiene colores ni tallas para elegir.'.($asks('price')?' Precio: '.$cost.'.':'');
        elseif($asks('colours','sizes')||($asked!==[]&&$now===[]))$lines[]=$name.': '.$cost.'.'.$this->options($p,[],true);
        elseif($asks('stock')&&$sure&&$some&&!$picture)$lines[]=(Meaning::has($text,'\bagotad|\btodavia\b|\baun\b|\bquedan?\b')?'Todavía hay ':($unread===[]?'Sí, tenemos ':'Tenemos ')).$name.': '.$cost.'.'.$this->options($p,[],true);
        elseif(!$follow||$asks('price','info'))$lines[]=$name.($want!==[]?' en '.$this->called($want):'').': '.$cost.'.'.($want===[]?$this->options($p,[],true):'');

        if($some&&$stock!==null&&$n>$stock)$lines[]='No alcanzan para '.$n.': '.($stock===1?'queda 1 unidad.':'quedan '.$stock.' unidades.');
        elseif($some&&$stock!==null&&(($stock<=3&&$asks('stock','buy')&&($p['variants']===[]||$want!==[]))||Meaning::has($text,'\bcuant[oa]s? .{0,12}(?:queda|hay|tiene)')))$lines[]=$stock===1?'Queda 1 unidad.':($stock<=10?'Quedan '.$stock.' unidades.':'Hay más de 10 unidades.');
        elseif($some&&$n>1&&$p['min']===$p['max'])$lines[]=$n.' unidades: '.$this->price(['min'=>$p['min']*$n,'max'=>$p['min']*$n,'before'=>0,'prepaid'=>($p['prepaid']??0)*$n,'cod'=>$p['cod']??false]).', sin contar el envío.';
        if($asks('dear')&&!str_contains(implode('',$lines),'no puedo aplicar'))$lines[]='No puedo aplicar descuentos que no estén en la tienda.';
        if($other){
            $size=$this->options($p,array_diff_key($p['variants'][0]['options']??[],['Talla'=>1,'Tamaño'=>1,'Medida'=>1]),false);$page=implode(' ',array_unique(array_filter([$this->sentences($p,Meaning::SIZE),$this->detail($p,$text)])));
            $lines[]=$size===''&&$page!==''?'Solo manejamos las medidas publicadas: '.$page:'Solo manejamos las medidas publicadas.'.$size.($page!==''?' '.$page:'');$doubt=true;
        }
        if($part){$lines[]='En la tienda no aparece por separado.';$doubt=true;}
        // The page as shown ends before its first question: a question is never an answer.
        $intro=[];foreach($this->pageOf($p) as [$x]){if(self::isQuestion($x))break;$intro[]=$x;}
        $excerpt=mb_strimwidth(implode(' ',$intro),0,240,'…');
        if($asks('info')&&$excerpt!==''&&!$other)$lines[]=$excerpt;
        elseif(!$other&&!$part&&!$picture&&($asks('details')||Meaning::has($text,'\bgarant'))){
            $detail=$this->detail($p,$text,$open);$known=$detail===''&&!$open&&Words::content($text)!==[]&&array_diff(Words::content($text),Words::content(Words::plain($p['name'])))===[]&&!Meaning::has($text,'\bmedidas?\b|\bmaterial|\bpes[ao]\b|\bcaracteristic|\bincluye\b|\btrae\b');
            $doubt=$detail===''&&!$known&&!$asks(...Meaning::GENERAL);
            $told=$detail!=='';$doubt=$doubt||($told&&$unread!==[])||$open;if($told||$doubt)$lines[]=$told?'La ficha dice: '.$detail:($open?'Eso te lo confirma una persona del equipo.':($excerpt!==''?'Esto dice la ficha: '.$excerpt:'La ficha no trae ese dato.'));
            elseif($known&&$lines===[])$lines[]=$name.': '.$cost.'.'.($excerpt!==''?"\n".$excerpt:''); // its own name says it
        }
        // A question that was not understood to its last word gets what the page says and a person, never a yes.
        elseif(($follow||$asks('buy'))&&$unread!==[]&&!$other&&!$part&&!$picture&&$none===[]){$doubt=true;if($excerpt!=='')$lines[]='Esto dice la ficha: '.$excerpt;}
        if($asks('sizes')&&Meaning::has($text,'\b(?:cual|que) (?:talla|tamano) (?:me|le|seria|sirve|necesit|recom)|\brecomiend')){$doubt=true;$lines[]='La ficha no dice cuál talla conviene.';}
        if($picture)$lines[]='No puedo ver a cuál foto te refieres.'.$this->options($p,[],true);
        if(($asks('photos')||($now!==[]&&Meaning::has($text,'\b(?:cual|como) (?:es|se ve) (?:el|la|ese|esa) (?:color|tono|diseno|modelo|estampado|referencia)\b')))&&$p['url']!=='')$lines[]='Las fotos están en su página: '.$p['url'];
        elseif($asks('buy')&&$some&&!$doubt&&($stock===null||$n<=$stock)){
            $unit=$p['variants']===[]?$p['id']:(count($free)===1&&count($want)===count($free[0]['options'])?$free[0]['id']:0);$link=$unit>0&&!$mixed&&!$single&&$none===[]&&$gone===[]?$this->shop->buyLink([$unit=>$n]):''; // ready to pay is only what they chose, option by option; never the one that is left
            $lines[]=$link!==''?'Aquí queda listo para confirmar tu compra: '.$link:($mixed?'Para llevar varios distintos, agrégalos aquí':'Puedes pedirlo aquí').($p['variants']!==[]?', eligiendo '.$this->names(array_map(mb_strtolower(...),array_keys(array_diff_key($p['variants'][0]['options'],$want)?:$p['variants'][0]['options']))):'').': '.$p['url'];
            return [[implode("\n",$lines),$this->payments().' Si prefieres que te tomemos el pedido por aquí, escribe *asesor*.'],''];
        }elseif(!$follow&&$p['url']!==''&&$p['in_stock'])$lines[]='Míralo aquí: '.$p['url'];
        $open=$p['variants']!==[]&&(count($free)>1||!$some);
        return [[implode("\n",$lines)],$doubt?self::OFFER:(!$p['in_stock']||$asks('dear')?'':($told&&$now===[]?self::FITS:($open?self::WHICH:self::CLOSE)))];
    }

    /** Words of the question that belong neither to this product nor to anything the assistant knows how to answer. @return list<string> */
    private function unread(array $p,string $text): array
    {
        foreach([...Meaning::TOPICS,...array_keys(Meaning::FEATURES),Meaning::PICTURE] as $rx)$text=(string)preg_replace('/(?:'.$rx.')[a-z]*/',' ',$text);
        $own=Words::content(Words::plain($p['name'].' '.$p['group'].' '.$p['text'].' '.implode(' ',array_map(static fn(array $v):string=>implode(' ',$v['options']),$p['variants']))));
        return array_values(array_filter(Words::content($text),static fn(string $w):bool=>array_filter($own,static fn(string $o):bool=>Words::likeness($w,$o)>.7)===[]));
    }

    /** Whether the size they ask for is the one in the name or the page: "la de 70x100". */
    private function published(array $p,string $text): bool
    {
        preg_match_all('/\d+/',$text,$asked);preg_match_all('/\d+/',Words::plain($p['name'].' '.$p['text']),$has);
        return $asked[0]!==[]&&array_diff(array_map('intval',$asked[0]),array_map('intval',$has[0]))===[]&&!Meaning::has($text,'\bmand\w+ a hacer|\ba (?:la |su |mi )?medida\b|\bmas (?:grande|pequen|de|larg|anch)');
    }

    /** Options of this product chosen in the text: ['Color'=>'Gris']. Between two values, the one that is left; if both are, none is chosen yet. @return array<string,string> */
    private function wanted(array $p,string $text): array
    {
        $want=[];foreach($this->asked($p,$text) as $name=>$values){$left=array_values(array_filter($values,static fn(string $x):bool=>array_filter($p['variants'],static fn(array $v):bool=>$v['in_stock']&&$v['options'][$name]===$x)!==[]));if(count($values)===1||count($left)===1)$want[$name]=$left[0]??$values[0];}
        return $want;
    }

    /** Values of its options that the text names. @return array<string,list<string>> */
    private function asked(array $p,string $text): array
    {
        $want=[];$colours=Words::colours($text);
        preg_match_all('/\b(?:tallas?|tamano|medida|la|el|en|una?) (xs|s|m|l|xl|xxl)\b|^(xs|s|m|l|xl|xxl)$/',$text,$m);$letters=array_map('strtoupper',array_filter([...$m[1],...$m[2]]));
        foreach(['pequen'=>'S','chiquit'=>'S','median'=>'M','grand'=>'L'] as $word=>$size)if(Meaning::has($text,'\b'.$word))$letters[]=$size;
        foreach($p['variants'] as $v)foreach($v['options'] as $name=>$value){
            if(preg_match('/^(?:XS|S|M|L|XL|XXL)$/i',$value)===1)$is=in_array(strtoupper($value),$letters,true);
            else{$said=Words::plain('modelo '.$value);$said=substr($said,7);$colour=Words::colours($said);$is=$colour!==[]?array_intersect($colour,$colours)!==[]:preg_match('/'.(strlen($said)===1?'\b(?:color|modelo|diseno|opcion|referencia|talla|letra|tipo) ':'\b').preg_quote($said,'/').'\b/',$text)===1;}
            if($is)$want[$name][$value]=1;
        }
        return array_map(static fn(array $v):array=>array_map('strval',array_keys($v)),$want);
    }

    /** Colours and letter sizes asked that this product does not have: ["color verde","talla XL"]. @return list<string> */
    private function missing(array $p,string $text): array
    {
        if($p['variants']===[])return Meaning::has($text,'\btallas? (?:xs|s|m|l|xl|xxl)\b')?array_map(static fn(string $x):string=>'talla '.strtoupper($x),array_slice(explode(' ',(string)strstr($text,'talla ')),1,1)):[];
        $has=Words::colours(Words::plain($p['name']));$sizes=[];foreach($p['variants'] as $v)foreach($v['options'] as $value){$has=[...$has,...Words::colours(Words::plain($value))];$sizes[]=strtoupper($value);}
        // Every colour is an option asked, except the one of another thing: "la bolita transparente".
        $asked=[];$words=explode(' ',$text);$name=[...Words::content(Words::plain($p['name'])),...array_map(Words::root(...),array_map(Words::plain(...),$sizes))];
        foreach($words as $i=>$word)if(($c=Words::colours($word))!==[]){$last=Words::content($words[$i-1]??'');if($last===[]||array_filter($name,static fn(string $x):bool=>Words::likeness($last[0],$x)>.7)!==[])$asked[]=$c[0];}
        $out=array_map(static fn(string $c):string=>'color '.$c,array_values(array_unique(array_diff($asked,$has))));
        if(preg_match('/\b(?:tallas?|tamano) (xs|s|m|l|xl|xxl)\b/',$text,$m)===1&&!in_array(strtoupper($m[1]),$sizes,true))$out[]='talla '.strtoupper($m[1]);
        return $out;
    }

    /** What is left to choose once something was chosen: " Color: Blanco y Gris (agotado: Rosado)." */
    private function options(array $p,array $fixed,bool $soldOut): string
    {
        $out='';$rows=array_filter($p['variants'],static fn(array $v):bool=>array_diff_assoc($fixed,$v['options'])===[]);
        foreach(array_keys($p['variants'][0]['options']??[]) as $name){
            if(isset($fixed[$name]))continue;$yes=[];$no=[];
            foreach($rows as $v)if($v['in_stock'])$yes[$v['options'][$name]]=1;
            foreach($rows as $v)if(!$v['in_stock']&&!isset($yes[$v['options'][$name]]))$no[$v['options'][$name]]=1;
            if($yes!==[])$out.=' '.$name.': '.$this->names(array_keys($yes)).($soldOut&&$no!==[]?' (agotado: '.$this->names(array_keys($no)).')':'').'.';
        }
        return $out;
    }

    /** What there is close to a choice that cannot be: " En talla L hay color Gris. En color Café hay talla S y M." */
    private function instead(array $p,array $want): string
    {
        $say=static fn(string $options):string=>mb_strtolower(mb_substr(trim($options),0,1)).str_replace(': ',' ',mb_substr(trim($options),1));$out='';
        if(count($want)>1)foreach($want as $name=>$value)if(($left=$this->options($p,[$name=>$value],false))!=='')$out.=' En '.$this->called([$name=>$value]).' hay '.$say($left);
        return $out!==''?$out:(($all=$this->options($p,[],false))!==''?' Hay en '.$say($all):'');
    }

    /** Other values in stock of what was asked: " También hay en color Gris." */
    private function also(array $p,array $want): string
    {
        $name=(string)array_key_first($want);$rest=array_diff_key($want,[$name=>1]);$more=[];
        foreach($p['variants'] as $v)if($v['in_stock']&&array_diff_assoc($rest,$v['options'])===[]&&$v['options'][$name]!==$want[$name])$more[$v['options'][$name]]=1;
        return $more===[]?'':' También hay en '.mb_strtolower($name).' '.$this->names(array_keys($more)).'.';
    }

    /** "talla L y color Café" */
    private function called(array $want): string { return implode(' y ',array_map(static fn(string $name,string $value):string=>mb_strtolower($name).' '.$value,array_keys($want),$want)); }

    private function price(array $p): string
    {
        $was=$p['before']>$p['min']?' (antes '.CatalogResponder::money($p['before']).')':'';
        // Two prices of a product: each one goes with its way to pay.
        if(($p['prepaid']??0)>0)return CatalogResponder::money($p['prepaid']).' pagando por anticipado'.($p['cod']?' o '.CatalogResponder::money($p['min']).' contra entrega':'').($was);
        return $p['min']===$p['max']?CatalogResponder::money($p['min']).($was!==''?' en oferta'.$was:''):'desde '.CatalogResponder::money($p['min']).$was.' hasta '.CatalogResponder::money($p['max']);
    }

    private function similar(array $p): string
    {
        $out=[];foreach($this->catalogue()->rows as $o)if($o['in_stock']&&$o['id']!==$p['id']&&$o['group']===$p['group']&&count($out)<2&&($x=$this->shop->product($o['id']))!==null&&$x['in_stock'])$out[]=$x;
        return $out===[]?'':" Te puede servir:\n".$this->list($out);
    }

    /** The sentences of its page that speak about what was asked, or ''. $open: it asks something there that it does not answer. */
    private function detail(?array $p,string $text,?bool &$open=null): string
    {
        $open=false;
        if($p===null||$p['text']==='')return '';
        $asked=Words::content($text);$own=Words::content(Words::plain($p['name']));$left=array_diff($asked,$own);$looks=array_values(array_filter(Meaning::FEATURES,static fn(string $said):bool=>Meaning::has($text,$said),ARRAY_FILTER_USE_KEY));
        if(Meaning::has($text,'\bgarant'))$looks[]='\bgarant';$out=[];$match=fn(array $words,string $sentence):bool=>array_filter(Words::content(Words::plain($sentence)),static fn(string $word):bool=>array_filter($words,static fn(string $a):bool=>Words::likeness($a,$word)>=.95||(strlen($a)>=4&&str_starts_with($word,substr($a,0,max(4,strlen($a)-2)))))!==[])!==[];
        foreach($this->pageOf($p) as [$sentence,$says])if(($looks!==[]&&Meaning::has(Words::plain($sentence),implode('|',$looks)))||$match($looks!==[]||$left!==[]?$left:$asked,$sentence)){$open=$open||$says===[];foreach($says as $x)$out[$x]=1;}
        return $out===[]?'':mb_strimwidth(implode(' ',array_slice(array_keys($out),0,3)),0,280,'…');
    }

    /** Each sentence of its page with what is told when it matches: itself, or what follows a question until the next one. @return list<array{0:string,1:list<string>}> */
    private function pageOf(array $p): array
    {
        $out=[];
        foreach(explode("\n",$p['text']) as $part){
            $all=preg_split('/(?<=[.!?;])\s+/u',$part,-1,PREG_SPLIT_NO_EMPTY);
            $hide=false;
            foreach($all as $i=>$x){
                // Only what clearly states the warranty or its term is quoted about it: anything else is answered by a person.
                $asks=self::isQuestion($x);$plain=Words::plain($x);
                if($asks||preg_match('/^(?:[a-z]+ (?:y |e |de )?(?:la )?)?garantias?(?: (?:y|e) [a-z]+)?$/',$plain)===1){
                    $hide=false;
                    if(self::ofWarranty($x)){
                        $bare=$asks&&Meaning::has($plain,'^(?:(?:este|el|la) [a-z]+ )?(?:tiene|cuenta con|viene con|incluye|trae|hay|manejan?|ofrecen) (?:una )?garantia$');
                        $twisted=$asks&&Meaning::has($plain,self::EXCLUDES.'|\b(?:no|sin)\b');
                        for($j=$i+1;isset($all[$j])&&!self::isQuestion($all[$j]);$j++)$hide=$hide||$twisted||!self::answersWarranty($all[$j],$bare);
                    }
                    if($hide)$out[]=['?',[]]; // the bare mark still ends what is shown of the page
                }
                if($hide||(!$asks&&!self::quotable($x)))continue;
                if(!$asks){$out[]=[$x,[$x]];continue;}
                $says=[];for($j=$i+1;isset($all[$j])&&!self::isQuestion($all[$j]);$j++)if(self::ofWarranty($x)||self::quotable($all[$j]))$says[]=$all[$j];
                $out[]=[$x,$says];
            }
        }
        return $out;
    }

    private const TERM='(?:\d+|un|una|dos|tres|cuatro|cinco|seis|doce|treinta|noventa) (?:dias?|mes(?:es)?|anos?|semanas?)';
    private const TAIL='(?: (?:del? fabricante|de fabrica|(?:por|contra) defectos(?: de (?:fabrica|fabricacion))?|directa|con nosotros|con la tienda))*';
    private const EXCLUDES='\b(?:exclu\w*|pierde\w*|perd(?:er|era|ida)\w*|anul\w*|venc\w*|cubre\w*|aplica\w*|valid\w*)';

    private static function ofWarranty(string $sentence): bool { return Meaning::has(Words::plain($sentence),'\bgarant'); }

    /** A plain clause that says there is a warranty, or how long it lasts, and nothing else. */
    private static function states(string $clause): bool
    {
        $term=self::TERM;
        return Meaning::has($clause,'^(?:si )?(?:(?:(?:este|el|la) [a-z]+ )?(?:tambien )?(?:tiene|cuenta con|incluye|viene con|trae|ofrecemos|damos) (?:una? )?(?:'.$term.' de )?garantia(?: (?:de|por) '.$term.')?'
            .'|(?:con )?(?:'.$term.' de garantia|(?:la |una )?garantia(?: es)?(?: de| por)? '.$term.'))'.self::TAIL.'$');
    }

    /** A sentence of the page: whatever it says about the warranty is clearly positive. Another fact in it does not count against it. */
    private static function quotable(string $sentence): bool
    {
        if(!self::ofWarranty($sentence))return true;
        if(Meaning::has(Words::plain($sentence),self::EXCLUDES))return false;
        foreach(preg_split('/,?\s+(?:y|e|pero|aunque)\s+(?=(?:no|cuenta|tiene|incluye|viene|trae|ofrecemos|damos|es|hace|se|la garant)\b)/iu',$sentence)?:[$sentence] as $clause)
            if(self::ofWarranty($clause)&&!self::states(Words::plain($clause)))return false;
        return true;
    }

    /** A sentence under a question or heading about the warranty. "Sí" counts only when the question was whether there is one. */
    private static function answersWarranty(string $sentence,bool $bare): bool
    {
        $plain=Words::plain($sentence);
        return self::states($plain)||Meaning::has($plain,'^(?:si )?(?:es )?(?:de |por )?'.self::TERM.self::TAIL.'$')||($bare&&Meaning::has($plain,'^(?:si|claro)(?: claro| senor)?$'));
    }

    private static function isQuestion(string $sentence): bool { return preg_match('/\?["\'»)\s]*$/u',$sentence)===1; }

    /** Sentences of the page that match, as they are written; never its questions. */
    private function sentences(array $p,string $rx): string
    { return mb_strimwidth(implode(' ',array_slice(array_column(array_filter($this->pageOf($p),static fn(array $x):bool=>!self::isQuestion($x[0])&&Meaning::has(Words::plain($x[0]),$rx)),0),0,3)),0,280,'…'); }

    /** How many units they want: "quiero 2", "3 regaderas", "dos blancas"; never "6.5 kilos" or "a los 5 días". Null when they do not say; 0 when it is not clear or they want several of each: "2 rojas y 1 negra". */
    private function quantity(string $text,array $p): ?int
    {
        preg_match_all('/\d+ [a-z]+/',Words::plain($p['name']),$own);foreach($own[0] as $x)$text=(string)preg_replace('/\b'.preg_quote($x,'/').'\b/',' ',$text); // "el organizador de 10 niveles" is one
        $n='(\d{1,3}|una?|dos|tres|cuatro|cinco|seis|diez)';$many=[];$number=static fn(string $x):int=>['un'=>1,'una'=>1,'dos'=>2,'tres'=>3,'cuatro'=>4,'cinco'=>5,'seis'=>6,'diez'=>10][$x]??max(1,(int)$x);
        if(preg_match('/(?<![\d.a-z])'.$n.' (?:de|por) cada\b/',$text,$m)===1)return $number($m[1]);
        $name=[...Words::content(Words::plain($p['name'])),'unidad','und','paquet','roll','caj','par','jueg','set','pack','kit'];$text=(string)preg_replace('/\b(?:vienen? (?:por|con|de|en)|traen?|incluyen?|(?:set|caja|paquete|pack|kit) (?:de|por)) \d+/',' ',$text);preg_match_all('/(?<![\d.a-z])'.$n.' (?:de (?:es[ao]s|est[ao]s|ell[ao]s)\b|([a-z]{3,}))/',$text,$all,PREG_SET_ORDER);
        foreach($all as $m){$word=Words::root($m[2]??'');if($word===''||Words::colours($word)!==[]||array_filter($name,static fn(string $x):bool=>Words::likeness($word,$x)>.7)!==[])$many[$word.$m[1]]=$number($m[1]);}
        if($many!==[])return count($many)>1?0:reset($many);
        if(preg_match('/\b(?:quiero|necesito|requiero|solicito|deseo|llev\w+|serian|dame|deme|das?|comprar|pedir|hay)(?: como| unas| unos)? '.$n.'(?![\d.])(?: ([a-z]+))?/',$text,$m)!==1)return null;
        // "Quiero 2 en blanco" is clear; "quiero 2 pilas" may be of something else.
        if(!isset($m[2])||preg_match('/^(?:en|de|del|con|y|o|para|por|que|mas|iguales|gracias|pero|si|ya|talla)$/',$m[2])===1)return $number($m[1]);
        return in_array($m[1],['un','una'],true)?null:0; // "quiero una foto" is not a quantity
    }

    private function list(array $products): string
    { return implode("\n",array_map(fn(array $p):string=>'• '.$p['name'].': '.$this->price($p).($p['in_stock']?'':' (sin existencias por ahora)').($p['url']!==''?' · '.$p['url']:''),array_slice($products,0,4))); }

    /** "Blanco, Gris y Negro" */
    private function names(array $names): string
    { $names=array_values(array_map('strval',$names));$last=array_pop($names);return $names===[]?(string)$last:implode(', ',$names).' y '.$last; }

    /** The published ways to pay, starting with the one they ask for. */
    public function payments(string $text=''): string
    {
        $about=$this->shop->about();$ways=$about['payments'];if($ways===[])return 'Los medios de pago te los confirma una persona del equipo.';
        $list='Medios de pago: '.$this->names($ways).'.';
        $named=preg_match('/\b(nequi|daviplata|pse|tarjeta|transferencia|addi|sistecredito|cuotas)\b/',$text,$m)===1;
        if(!$named&&Meaning::has($text,'\bcontra entrega|\bal recibir|\befectivo|\bcancel'))return $about['on_delivery']?'Sí, puedes pagar contra entrega: pagas cuando recibes el pedido.'.(count($ways)>1?' '.$list:''):'Por ahora no manejamos pago contra entrega. '.$list;
        if(!$named)return $list;
        foreach($ways as $way)if(str_contains(Words::plain($way),$m[1]))return 'Sí, puedes pagar con '.$way.'. '.$list;
        if($about['on_delivery']&&count($ways)===1)return 'Por ahora el único medio de pago es contra entrega: pagas cuando recibes el pedido.';
        return $list.' Si al pagar no ves '.(['nequi'=>'Nequi','daviplata'=>'Daviplata','pse'=>'PSE','addi'=>'Addi','sistecredito'=>'Sistecrédito'][$m[1]]??$m[1]).', escribe *asesor*.';
    }
}
