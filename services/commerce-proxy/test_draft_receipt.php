<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftImport;
final class FixtureDB {
    public string $posts='wp_posts';
    public string $postmeta='wp_postmeta';
    public string $last_error='';
    public $post=null;
    public $count='0';
    public function prepare($sql,...$args){return $sql;}
    public function get_row($sql){return $this->post;}
    public function get_var($sql){return $this->count;}
}
$wpdb=new FixtureDB();
$options=[];$meta=[];$failDelete=false;$failArchive=false;
function get_option($key,$default=null){return $GLOBALS['options'][$key]??$default;}
function add_option($key,$value,$unused='',$autoload=false){
    if ($GLOBALS['failArchive']||array_key_exists($key,$GLOBALS['options']))return false;
    $GLOBALS['options'][$key]=$value;return true;
}
function delete_option($key){
    if ($GLOBALS['failDelete']||!array_key_exists($key,$GLOBALS['options']))return false;
    unset($GLOBALS['options'][$key]);return true;
}
function get_post_meta($id,$key,$single){return $GLOBALS['meta'][$id][$key]??'';}
function ck($condition,$message){if(!$condition)throw new RuntimeException($message);}
$key='bk_dropify_draft_2_99';$archive='bk_dropify_archived_receipt_2_99_20';
$receipt=['state'=>'succeeded','product_id'=>20,'source_id'=>99,'store_id'=>2];
$release=new ReflectionMethod(DropifyDraftImport::class,'retireDeletedReceipt');
$active=new ReflectionMethod(DropifyDraftImport::class,'requireNoActiveSource');
$cases=0;
foreach (['none','trash','deleted','existing_archive','draft','publish','private','pending','bad_identity','wrong_post_type','wrong_meta','db_failure','archive_conflict','archive_failure','delete_failure'] as $case) {
    $options=$case==='none'?[]:[$key=>$receipt];
    $meta=[20=>['_bakata_dropi_source_id'=>'99','_bakata_dropi_store_id'=>'2']];
    $wpdb->post=(object)['ID'=>20,'post_type'=>'product','post_status'=>'trash'];
    $wpdb->last_error='';$failDelete=false;$failArchive=false;
    switch($case){
        case 'deleted':$wpdb->post=null;break;
        case 'existing_archive':$options[$archive]=$receipt;break;
        case 'draft':case 'publish':case 'private':$wpdb->post->post_status=$case;break;
        case 'pending':$options[$key]=['state'=>'pending','source_id'=>99,'store_id'=>2];break;
        case 'bad_identity':$options[$key]['store_id']=3;break;
        case 'wrong_post_type':$wpdb->post->post_type='page';break;
        case 'wrong_meta':$meta[20]['_bakata_dropi_source_id']='100';break;
        case 'db_failure':$wpdb->post=null;$wpdb->last_error='fixture';break;
        case 'archive_conflict':$options[$archive]=['state'=>'other'];break;
        case 'archive_failure':$failArchive=true;break;
        case 'delete_failure':$failDelete=true;break;
    }
    $before=$options[$key]??null;$ok=true;
    try{$release->invoke(null,$key,2,99);}catch(RuntimeException $e){$ok=false;}
    $expected=in_array($case,['none','trash','deleted','existing_archive'],true);
    ck($ok===$expected,'Unexpected decision: '.$case);
    if($expected){
        ck(!isset($options[$key]),'Active receipt not cleared');
        if($case!=='none')ck($options[$archive]===$receipt,'History lost');
    }else ck(($options[$key]??null)===$before,'Unsafe receipt change: '.$case);
    ++$cases;
}
foreach ([['0','',true],['1','',false],[null,'',false],['0','error',false]] as [$count,$err,$expected]){
    $wpdb->count=$count;$wpdb->last_error=$err;$ok=true;
    try{$active->invoke(null,2,99);}catch(RuntimeException $e){$ok=false;}
    ck($ok===$expected,'Active source check mismatch');++$cases;
}
echo json_encode(['status'=>'PASS','receipt_cases'=>$cases]).PHP_EOL;
