<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
 || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
/* Commercial-prequalification persistence on disposable MariaDB+WP.
 * Mirrors test-visible-catalog-persistence-ci.php gating exactly, plus the
 * administrator lookup used by test-webhook-ledger-ci.php (install() is
 * manage_options-gated). Runs in ci.yml store_runtime, where no earlier
 * step has created the visible-catalog or prequalification tables. */
$panel=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
$engine=\Bakata\Core\Intelligence\CommercialPrequalification::class;
$storeClass=\Bakata\Core\Intelligence\CommercialPrequalificationStore::class;
global $wpdb;
$ck=static function(bool $ok,string $label=''):void {if(!$ok) throw new RuntimeException('Prequalification persistence assertion'.($label!==''?': '.$label:''));};
$prequalTable=$wpdb->prefix.'bakata_prequal_result_v1';
$catalogTable=$wpdb->prefix.'bakata_visible_catalog';
if ($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($prequalTable)))!==null) throw new RuntimeException('Fixture prequalification table already exists');
$ck($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($catalogTable)))===null,'fixture catalog table starts absent');
$before=wp_count_posts('product');
$orders=count(wc_get_orders(['limit'=>10,'return'=>'ids']));
$admins=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
$ck($admins!==[],'CI administrator missing');
$previousUser=get_current_user_id();
wp_set_current_user((int)$admins[0]);
$ck(current_user_can('manage_options'),'administrator holds manage_options');
$ck(($wpdb->charset??'')==='utf8mb4','CI wpdb connection charset is utf8mb4 (required for 4-byte fixture text)');
try {
    $store=new $storeClass($wpdb);
    $store->install();
    $store->install(); // existing-table verification path must also pass
    // Fresh schema is the pinned homogeneous utf8mb4 shape (MariaDB renders
    // JSON as longtext + json_valid CHECK and DEFAULT CHARSET=...).
    $createRow=$wpdb->get_row("SHOW CREATE TABLE `$prequalTable`",ARRAY_A);
    $ck(is_array($createRow),'SHOW CREATE TABLE returns the fresh table');
    $createSql=(string)($createRow['Create Table']??'');
    $ck(preg_match('/DEFAULT (?:CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci|CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci)/',$createSql)===1,'pinned utf8mb4 table default');
    $ck(preg_match('/json_valid\s*\(\s*`reasons`\s*\)/i',$createSql)===1,'MariaDB reasons json_valid CHECK present');
    $meta=$wpdb->get_results($wpdb->prepare(
        "SELECT COLUMN_NAME,COLUMN_TYPE,CHARACTER_SET_NAME,COLLATION_NAME FROM information_schema.COLUMNS "
        ."WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION ASC",$prequalTable),ARRAY_A);
    $ck(is_array($meta)&&count($meta)===13,'information_schema returns all 13 columns');
    foreach($meta as $col){
        $ck(($col['CHARACTER_SET_NAME']??null)===null || strtolower((string)$col['CHARACTER_SET_NAME'])==='utf8mb4','every column is utf8mb4 (or numeric): '.$col['COLUMN_NAME']);
        if(in_array($col['COLUMN_NAME'],['identity','observed_at','digest','config_sha256','category_key'],true))
            $ck(strtolower((string)$col['COLLATION_NAME'])==='utf8mb4_bin','hash column utf8mb4_bin: '.$col['COLUMN_NAME']);
    }
    echo "Prequalification install on fresh utf8mb4 schema PASS\n";

    $now=time();
    $at0=gmdate('Y-m-d\TH:i:s',$now-3600).'.000Z';
    $decode=static fn(array $d)=>$panel::decode(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE),$now);
    $baseRow=['external_id'=>'9601','sku'=>'PREQUAL-A1','title'=>'Lámpara áéí 😀','display_price'=>'7.000','suggested_price'=>'80.000','display_stock'=>'50','category'=>'Hogar áéí 🎪, Camping','warehouse'=>'Bodega áéí','store'=>'Tienda áéí 🚀','supplier_store_id'=>'1'];
    $rowB=$baseRow;$rowB['external_id']='9602';$rowB['sku']='PREQUAL-B1';$rowB['display_stock']='0';
    $rowC=$baseRow;$rowC['external_id']='9603';$rowC['sku']='PREQUAL-C1';$rowC['display_stock']='5';
    $rowD=$baseRow;$rowD['external_id']='9604';$rowD['sku']='PREQUAL-D1';$rowD['display_price']='';
    $capture=['schema'=>'bakata-dropify-visible-v2','captured_at'=>$at0,'rows'=>[$baseRow,$rowB,$rowC,$rowD]];
    $decoded=$decode($capture);
    $ck($panel::persist($decoded,1)===['inserted'=>4,'replayed'=>0],'fixture catalog rows persisted');
    $ck($panel::persist($decoded,1)===['inserted'=>0,'replayed'=>4],'fixture catalog replay is idempotent');
    // v1 capture (no supplier_store_id): provider_key falls back to the
    // emoji store text, exercising the VARCHAR provider column round-trip.
    $rowE=['external_id'=>'9605','sku'=>'PREQUAL-E1','title'=>'Termo áéí 🎪','display_price'=>'7.000','suggested_price'=>'80.000','display_stock'=>'50','category'=>'Cocina áéí 🚀','warehouse'=>'Norte','store'=>'Proveedora áéí 🎪'];
    $ck($panel::persist($decode(['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at0,'rows'=>[$rowE]]),1)===['inserted'=>1,'replayed'=>0],'v1 provider-fallback fixture persisted');
    $bySku=[];foreach($decoded as $r){$payload=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);$bySku[$payload['sku']]=$r;}
    $idA=$bySku['PREQUAL-A1']['identity'];$idB=$bySku['PREQUAL-B1']['identity'];
    $idC=$bySku['PREQUAL-C1']['identity'];$idD=$bySku['PREQUAL-D1']['identity'];
    $idEPayload=json_decode($decode(['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at0,'rows'=>[$rowE]])[0]['payload'],true,12,JSON_THROW_ON_ERROR);
    $idE=$decode(['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at0,'rows'=>[$rowE]])[0]['identity'];
    $ck($idEPayload['store']==='Proveedora áéí 🎪','v1 fixture store survives decode');

    $run=$store->runAll(2);
    $ck($run['scanned']===5&&$run['changed']===5&&$run['done']===true&&$run['batches']===3,'runAll(2) evaluates the 5-row fixture: '.json_encode($run));
    $ck($store->countsByStatus('prequal-1.1.0')===['apto'=>2,'en_observacion'=>2,'descartado_temporal'=>1],'countsByStatus after first run');
    $rowA=$store->getResult($idA);
    $ck($rowA!==null&&$rowA['status']==='apto'&&$rowA['primary_reason']===null&&$rowA['reasons']==='[]','apto row A stored');
    $ck($rowA['category']==='Hogar áéí 🎪, Camping','accented/emoji category round-trips through VARCHAR(512)');
    $ck($rowA['provider_key']==='1','provider_key prefers supplier_store_id');
    $recordA=json_decode((string)$rowA['record_payload'],true,12,JSON_THROW_ON_ERROR);
    $payloadA=json_decode($bySku['PREQUAL-A1']['payload'],true,12,JSON_THROW_ON_ERROR);
    $ck($payloadA['title']==='Lámpara áéí 😀'&&$recordA['store']==='Tienda áéí 🚀'&&$recordA['commercial_authorized']===false,'accented/emoji title (catalog payload) and store round-trip (record_payload)');
    $ck($store->getResult($idB)['status']==='descartado_temporal'&&$store->getResult($idB)['primary_reason']==='stock_cero','stock-zero row discarded');
    $ck($store->getResult($idC)['status']==='en_observacion'&&$store->getResult($idC)['primary_reason']==='stock_bajo','low-stock row observed');
    $ck($store->getResult($idD)['status']==='en_observacion'&&$store->getResult($idD)['primary_reason']==='precio_mostrado_ausente','missing-price row observed');
    $rowEResult=$store->getResult($idE);
    $ck($rowEResult!==null&&$rowEResult['status']==='apto'&&$rowEResult['provider_key']==='Proveedora áéí 🎪','emoji provider_key round-trips through VARCHAR(64)');
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$prequalTable`")===5,'five result rows written on MariaDB');
    echo "Prequalification MariaDB runAll, counts and UTF-8 round-trip PASS\n";

    $run2=$store->runAll(2);
    $ck($run2['scanned']===5&&$run2['changed']===0&&$run2['done']===true,'replay runAll(2) is idempotent (changed=0)');
    $ck($store->countsByStatus('prequal-1.1.0')===['apto'=>2,'en_observacion'=>2,'descartado_temporal'=>1],'counts unchanged after replay');
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$prequalTable`")===5,'replay writes no extra rows');

    // Newer observation for identity B: same identity, stock now positive.
    // This exercises INSERT ... ON DUPLICATE KEY UPDATE (VALUES() syntax).
    $at1=gmdate('Y-m-d\TH:i:s',$now-1800).'.000Z';
    $rowB2=$rowB;$rowB2['display_stock']='50';
    $ck($panel::persist($decode(['schema'=>'bakata-dropify-visible-v2','captured_at'=>$at1,'rows'=>[$rowB2]]),1)===['inserted'=>1,'replayed'=>0],'newer catalog observation persisted');
    $run3=$store->runAll(2);
    $ck($run3['scanned']===5&&$run3['changed']===1&&$run3['done']===true,'newer observation re-evaluates exactly one identity');
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$prequalTable`")===5,'duplicate-key path updates in place (still 5 rows)');
    $rowBNew=$store->getResult($idB);
    $ck($rowBNew['status']==='apto'&&$rowBNew['observed_at']===$at1,'identity B updated to apto at the newer observed_at');
    $ck($store->countsByStatus('prequal-1.1.0')===['apto'=>3,'en_observacion'=>2,'descartado_temporal'=>0],'countsByStatus after duplicate-key update');
    echo "Prequalification replay and duplicate-key update PASS\n";

    $checkpointRaw=get_option(\Bakata\Core\Intelligence\CommercialPrequalificationStore::CHECKPOINT_OPTION,false);
    $ck(is_string($checkpointRaw),'checkpoint option stored');
    $checkpoint=json_decode((string)$checkpointRaw,true,12,JSON_THROW_ON_ERROR);
    $ck(($checkpoint['done']??null)===true&&($checkpoint['cursor']??null)===null,'checkpoint is done with a cleared cursor');

    // Forced failure: an upsert seam that throws must never advance the
    // checkpoint (checkpoint is saved only after a successful upsert).
    $fakeIdentity=hash('sha256','prequal-ci-forced-failure');
    $fakePayload=['external_id'=>'9699','sku'=>'PREQUAL-FAIL','title'=>'Fallo forzado','display_price'=>7000,'suggested_price'=>80000,'display_stock'=>50,'category'=>'Hogar','warehouse'=>'Norte','store'=>'Tienda','supplier_store_id'=>'1'];
    $fakeEncoded=json_encode($fakePayload,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
    $fakeRow=['identity'=>$fakeIdentity,'observed_at'=>$at1,'digest'=>hash('sha256',$fakeEncoded),'payload'=>$fakeEncoded];
    $failingStore=new $storeClass($wpdb,[
        'latestChunk'=>static fn(?string $cursor,int $limit):array=>[$fakeRow],
        'loadExisting'=>static fn(array $identities):array=>[],
        'upsert'=>static function(array $rows):void {throw new RuntimeException('Forced CI failure');},
        'duplicateCounts'=>static fn(array $chunkRows):array=>[$fakeIdentity=>1],
        'config'=>$engine::defaultConfig(),
        'now'=>static fn():int=>$now,
    ]);
    try {$failingStore->runAll();throw new RuntimeException('Forced failure was swallowed');} catch(RuntimeException $e) {$ck($e->getMessage()==='Forced CI failure','forced upsert failure propagates');}
    $ck(get_option(\Bakata\Core\Intelligence\CommercialPrequalificationStore::CHECKPOINT_OPTION,false)===$checkpointRaw,'forced failure does not advance the checkpoint');
    $ck($store->getResult($fakeIdentity)===null,'forced failure writes no result row');
    $ck($store->countsByStatus('prequal-1.1.0')===['apto'=>3,'en_observacion'=>2,'descartado_temporal'=>0],'counts unchanged after forced failure');
    echo "Prequalification checkpoint-after-success / forced-failure PASS\n";

    $ck((array)wp_count_posts('product')===(array)$before&&count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
} finally {
    wp_set_current_user($previousUser);
}
echo "Commercial prequalification persistence on disposable MariaDB PASS\n";
