<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftMedia.php';
use Bakata\Core\Commerce\DropifyDraftMedia;
final class ProductFixture {
    public function __construct(private $image,private array $gallery,private string $status='draft',private string $visibility='hidden',private bool $purchasable=false){}
    public function get_image_id(){return $this->image;}
    public function get_gallery_image_ids(){return $this->gallery;}
    public function get_status(){return $this->status;}
    public function get_catalog_visibility(){return $this->visibility;}
    public function is_purchasable(){return $this->purchasable;}
}
$m=new ReflectionMethod(DropifyDraftMedia::class,'matchesSavedMedia');
$ids=[22,23,24,25];
$cases=[
    [new ProductFixture('22',[23,24,25]),true],
    [new ProductFixture(22,['23','24','25']),true],
    [new ProductFixture(22,[23,24]),false],
    [new ProductFixture(99,[23,24,25]),false],
    [new ProductFixture(22,[25,24,23]),false],
    [new ProductFixture(22,[23,24,25],'publish'),false],
    [new ProductFixture(22,[23,24,25],'draft','visible'),false],
    [new ProductFixture(22,[23,24,25],'draft','hidden',true),false],
];
foreach($cases as [$p,$expected])if($m->invoke(null,$p,$ids)!==$expected)throw new RuntimeException('Media verification regression');
echo json_encode(['status'=>'PASS','media_cases'=>count($cases)]).PHP_EOL;
