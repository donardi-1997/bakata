<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftImport;
function sanitize_text_field($s){return trim(strip_tags($s));}
function v($id,$label,$value){return (object)['id'=>$id,'attribute_values'=>[(object)['attribute_name'=>$label,'value'=>$value]]];}
$m=new ReflectionMethod(DropifyDraftImport::class,'singleOptionLabel');
$cases=[
 [[v(1,null,'Gris claro grande'),v(2,'','Lila pequeña')],[],'Opción'],
 [[v(1,null,'Gris claro grande'),v(2,'','Lila pequeña')],[(object)['description'=>'Diseño']],'Diseño'],
 [[v(1,'Color', 'Rojo'),v(2,null,'Azul')],[],'Color'],
 [[v(1,'Color','Rojo'),v(2,'Talla','S')],[],''],
 [[v(1,null,'Rojo'),v(2,null,'Azul')],[(object)['description'=>'Color'],(object)['description'=>'Talla']],''],
 [[v(1,'Color','Rojo'),v(2,null,'Azul')],[(object)['description'=>'Talla']],''],
 [[v(1,null,'Rojo')],[],''],
 [[(object)['id'=>1,'attribute_values'=>[(object)['value'=>'Rojo'],(object)['value'=>'S']]],v(2,null,'Azul')],[],''],
];
foreach($cases as [$variants,$attrs,$expected]){
 if($m->invoke(null,(object)['variations'=>$variants,'attributes'=>$attrs],[1,2])!==$expected)throw new RuntimeException('single option label regression');
}
$c=new ReflectionMethod(DropifyDraftImport::class,'sourceCategories');
$names=$c->invoke(null,(object)['categories'=>[(object)['name'=>'Mascotas'],(object)['name'=>''],(object)['name'=>[]],(object)['name'=>str_repeat('x',201)],(object)['name'=>'Mascotas'],(object)['name'=>'Hogar']]]);
if($names!==['Mascotas','Hogar'])throw new RuntimeException('optional category regression');
echo "OPTIONAL_SOURCE_FIELDS_PASS ".(count($cases)+1).PHP_EOL;
