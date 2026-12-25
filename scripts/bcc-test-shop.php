<?php
declare(strict_types=1);
use Bakata\Core\WhatsApp\Shop;

// The shop of the assistant's tests, shared by them. It is not a test.
/** A small shop: options, sold out, on sale, one unit left. */
final class TestShop implements Shop
{
    public array $stale=[];public array $payments=['Pago contra entrega'];public bool $cod=true;public array $orders=['573150000001'=>[97],'573150000002'=>[98]];
    private array $all;
    public function __construct()
    {
        $v=static fn(int $id,array $o,int $price,int $stock):array=>['id'=>$id,'options'=>$o,'price'=>$price*100,'in_stock'=>$stock>0,'stock'=>$stock];
        $this->all=[];
        $this->add(94,'Organizador de zapatos 10 niveles','Hogar',74900,1);$this->add(93,'Lámpara LED de escritorio recargable','Hogar',59900,18);
        $this->add(92,'Manguera extensible para jardín 15 metros','Hogar',69900,25,'',[],89900);$this->add(91,'Correa retráctil para perro 5 metros','Mascotas',45900,0);
        $this->add(85,'Cama para perro acolchada','Mascotas',0,null,'',[$v(86,['Talla'=>'S','Color'=>'Café'],79900,5),$v(87,['Talla'=>'M','Color'=>'Café'],99900,2),$v(88,['Talla'=>'L','Color'=>'Café'],129900,0),$v(89,['Talla'=>'M','Color'=>'Gris'],99900,7),$v(90,['Talla'=>'L','Color'=>'Gris'],129900,4)]);
        $this->add(81,'Cojín ortopédico para asiento','Hogar',0,null,'Cojín de espuma con memoria para silla de oficina o carro. Funda lavable. Garantía de 3 meses.',[$v(82,['Color'=>'Negro'],116900,40),$v(83,['Color'=>'Azul'],116900,0),$v(84,['Color'=>'Gris'],116900,8)]);
        $this->add(80,'Regadera de alta presión con filtro','Hogar',94900,300,'Regadera de mano con 3 modos y filtro de esferas minerales. Rosca estándar de media pulgada.');
        $this->add(76,'Fuente de agua para gatos y perros','Mascotas',0,null,'Bebedero automático de 2 litros con filtro de carbón. Funciona por cable USB de 5 V; no incluye enchufe.',[$v(77,['Color'=>'Blanco'],93900,12),$v(78,['Color'=>'Rosado'],93900,0),$v(79,['Color'=>'Gris'],93900,3)]);
    }
    private function add(int $id,string $name,string $group,int $price,?int $stock,string $text='',array $variants=[],int $before=0): void
    {
        $prices=$variants===[]?[$price*100]:array_column($variants,'price');
        $this->all[$id]=['id'=>$id,'name'=>$name,'group'=>$group,'url'=>'https://tienda.test/p/'.$id,'min'=>min($prices),'max'=>max($prices),'before'=>$before*100,
            'in_stock'=>$variants===[]?$stock>0:in_array(true,array_column($variants,'in_stock'),true),'stock'=>$stock,'text'=>$text,'variants'=>$variants];
    }
    public function index(): array { return array_values(array_map(fn(array $p):array=>array_intersect_key($p,['id'=>1,'name'=>1,'group'=>1,'text'=>1,'min'=>1,'in_stock'=>1])+['sale'=>$p['before']>0||in_array($p['id'],$this->stale,true)],$this->all)); }
    public function product(int $id): ?array { return $this->all[$id]??null; }
    public function about(): array { return ['name'=>'Bakatá','url'=>'https://tienda.test','payments'=>$this->payments,'on_delivery'=>$this->cod]; }
    public function buyLink(array $units): string { return 'https://tienda.test/pagar/?'.implode(',',array_map(static fn(int $id,int $n):string=>"$id:$n",array_keys($units),$units)); }
    public function ordersOf(string $phone): array { return $this->orders[$phone]??[]; }
}
