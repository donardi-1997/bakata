<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
 || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
/* Commercial stage-2 persistence on disposable MariaDB+WP.
 * Mirrors test-commercial-prequalification-persistence-ci.php gating
 * exactly, plus the administrator lookup (install() is
 * manage_options-gated). Runs in ci.yml store_runtime immediately
 * after the prequalification persistence step, so the visible-catalog
 * and prequalification fixtures from that step may already exist; the
 * stage-2 table must still start absent and this suite seeds its own
 * additional catalog rows (accented/emoji) before re-running stage 1. */
$panel=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
$engine=\Bakata\Core\Intelligence\CommercialPrequalification::class;
$prequalStoreClass=\Bakata\Core\Intelligence\CommercialPrequalificationStore::class;
$stage2StoreClass=\Bakata\Core\Intelligence\CommercialStage2Store::class;
global $wpdb;
$ck=static function(bool $ok,string $label=''):void {if(!$ok) throw new RuntimeException('Stage-2 persistence assertion'.($label!==''?': '.$label:''));};
$stage2Table=$wpdb->prefix.'bakata_stage2_result_v1';
$ck($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($stage2Table)))===null,'fixture stage-2 table starts absent');
$before=wp_count_posts('product');
$orders=count(wc_get_orders(['limit'=>10,'return'=>'ids']));
$admins=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
$ck($admins!==[],'CI administrator missing');
$previousUser=get_current_user_id();
wp_set_current_user((int)$admins[0]);
$ck(current_user_can('manage_options'),'administrator holds manage_options');
$ck(($wpdb->charset??'')==='utf8mb4','CI wpdb connection charset is utf8mb4 (required for 4-byte fixture text)');
try {
    $prequalStore=new $prequalStoreClass($wpdb);
    $prequalStore->install(); // creates on a standalone fresh DB; verifies the existing table after the prequal step
    $stage2Store=new $stage2StoreClass($wpdb);

    $now=time();
    $at0=gmdate('Y-m-d\TH:i:s',$now-3600).'.000Z';
    $decode=static fn(array $d)=>$panel::decode(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE),$now);
    // S2A dominates S2B in their own stratum (amount 30000 vs 24000,
    // ratio 1/3 vs 4/15, stock 100 vs 50) regardless of any earlier
    // fixture population; S2C (stock 0) is stage-1 descartado and must
    // never reach a stage-2 row.
    $rowA2=['external_id'=>'9701','sku'=>'STAGE2-A1','title'=>'Lámpara etapa dos áéí 😀','display_price'=>'60.000','suggested_price'=>'90.000','display_stock'=>'100','category'=>'Etapa Dos Única 🎪','warehouse'=>'Bodega áéí','store'=>'Tienda áéí 🚀','supplier_store_id'=>'91'];
    $rowB2=$rowA2;$rowB2['external_id']='9702';$rowB2['sku']='STAGE2-B1';$rowB2['title']='Termo etapa dos áéí 🎪';$rowB2['display_price']='66.000';$rowB2['display_stock']='50';
    $rowC2=$rowA2;$rowC2['external_id']='9703';$rowC2['sku']='STAGE2-C1';$rowC2['title']='Olla etapa dos áéí 🎪';$rowC2['display_stock']='0';
    $decoded=$decode(['schema'=>'bakata-dropify-visible-v2','captured_at'=>$at0,'rows'=>[$rowA2,$rowB2,$rowC2]]);
    $ck($panel::persist($decoded,1)===['inserted'=>3,'replayed'=>0],'stage-2 fixture catalog rows persisted');
    $bySku=[];foreach($decoded as $r){$payload=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);$bySku[$payload['sku']]=$r;}
    $idA2=$bySku['STAGE2-A1']['identity'];$idB2=$bySku['STAGE2-B1']['identity'];$idC2=$bySku['STAGE2-C1']['identity'];
    $payloadA2=json_decode($bySku['STAGE2-A1']['payload'],true,12,JSON_THROW_ON_ERROR);
    $ck($payloadA2['title']==='Lámpara etapa dos áéí 😀'&&$payloadA2['category']==='Etapa Dos Única 🎪','accented/emoji fixture text survives catalog decode');

    $s1Run=$prequalStore->runAll(2);
    $ck($s1Run['done']===true&&$s1Run['changed']===3,'stage-1 evaluates exactly the 3 new seed rows: '.json_encode($s1Run));
    $ck($prequalStore->getResult($idA2)['status']==='apto'&&$prequalStore->getResult($idB2)['status']==='apto','stage-2 seeds A/B are stage-1 aptos');
    $ck($prequalStore->getResult($idC2)['status']==='descartado_temporal'&&$prequalStore->getResult($idC2)['primary_reason']==='stock_cero','stage-2 seed C is descartado_temporal');
    $expectedAptos=$prequalStore->countsByStatus('prequal-1.1.0')['apto'];
    $ck($expectedAptos>=2,'stage-1 apto count includes the stage-2 seeds');

    // Declared test profitability config (same cost shape as the unit
    // suite): unit costs are declared only for the two new aptos, by
    // identity. Hand arithmetic for S2A (P=60000, unit 35000):
    // fee 875+1000=1875, C_acq=36875; COD 3000+1800+2000=6800;
    // CM0=825, base CM=-4175, E=-10933 (conservative -17476,
    // favorable -6691). S2B (P=66000, unit 38000): C_acq=39950,
    // COD=6980, base CM=-1430, E=-8967.
    $stage2Cfg=[
        'schema'=>'bakata-stage2-config-v1',
        'profitability'=>[
            'schema'=>'bakata-commercial-profitability-v1',
            'config_version'=>'profitability-1.0.0',
            'acquisition'=>['mode'=>'sale_price_payable','platform_fee_pct_bps'=>250,'platform_fee_fixed_cop'=>1000],
            'acquisition_unit_costs_cop'=>[$idA2=>35000,$idB2=>38000],
            'logistics'=>['default'=>['outbound_cop'=>12000,'return_freight_cop'=>10000,'cod_fixed_cop'=>3000,'cod_pct_bps'=>300,'insurance_cop'=>2000],'by_warehouse'=>[]],
            'handling'=>['packaging_cop'=>2000,'handling_cop'=>1500],
            'scenarios'=>[
                'conservative'=>['refusal_bps'=>3000,'return_bps'=>1000,'cac_cop_per_dispatched'=>8000,'recovery_pct_bps'=>5000],
                'base'=>['refusal_bps'=>2000,'return_bps'=>500,'cac_cop_per_dispatched'=>5000,'recovery_pct_bps'=>5000],
                'favorable'=>['refusal_bps'=>1500,'return_bps'=>200,'cac_cop_per_dispatched'=>3000,'recovery_pct_bps'=>6000],
            ],
            'prepaid_mix_bps'=>0,
            'gateway'=>null,
            'provisional'=>false,
        ],
        'bos'=>['version'=>'bos-1.0.0','floor_confidence'=>null,'ceiling_risk'=>null],
    ];
    $ck($stage2Store->saveConfig($stage2Cfg)===true,'declared stage-2 config saves');
    $ck($stage2StoreClass::loadConfig()===$stage2StoreClass::validateConfig($stage2Cfg),'saved stage-2 config loads back validated');

    $stage2Store->install();
    $stage2Store->install(); // existing-table verification path must also pass
    $createRow=$wpdb->get_row("SHOW CREATE TABLE `$stage2Table`",ARRAY_A);
    $ck(is_array($createRow),'SHOW CREATE TABLE returns the fresh stage-2 table');
    $createSql=(string)($createRow['Create Table']??'');
    $ck(preg_match('/DEFAULT (?:CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci|CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci)/',$createSql)===1,'pinned utf8mb4 table default');
    $ck(preg_match('/json_valid\s*\(\s*`gates`\s*\)/i',$createSql)===1&&preg_match('/json_valid\s*\(\s*`profitability`\s*\)/i',$createSql)===1,'MariaDB gates/profitability json_valid CHECKs present');
    $meta=$wpdb->get_results($wpdb->prepare(
        "SELECT COLUMN_NAME,COLUMN_TYPE,CHARACTER_SET_NAME,COLLATION_NAME FROM information_schema.COLUMNS "
        ."WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION ASC",$stage2Table),ARRAY_A);
    $ck(is_array($meta)&&count($meta)===17,'information_schema returns all 17 stage-2 columns');
    foreach($meta as $col){
        $ck(($col['CHARACTER_SET_NAME']??null)===null || strtolower((string)$col['CHARACTER_SET_NAME'])==='utf8mb4','every column is utf8mb4 (or numeric): '.$col['COLUMN_NAME']);
        if(in_array($col['COLUMN_NAME'],['identity','prequal_evaluation_id','prequal_config_sha256','population_sha256','stage2_config_sha256'],true))
            $ck(strtolower((string)$col['COLLATION_NAME'])==='utf8mb4_bin','hash column utf8mb4_bin: '.$col['COLUMN_NAME']);
    }
    echo "Stage-2 install on fresh utf8mb4 schema PASS\n";

    $run=$stage2Store->runAll(100);
    $ck($run['scanned']===$expectedAptos&&$run['changed']===$expectedAptos&&$run['done']===true,'stage-2 first run evaluates every apto once: '.json_encode($run));
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$stage2Table`")===$expectedAptos,'one stage-2 row per apto on MariaDB');
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$stage2Table` WHERE stage1_status <> 'apto'")===0,'stage-2 rows are apto snapshots only');
    $ck($stage2Store->getResult($idC2)===null,'non-apto seed C has no stage-2 row');

    $rowA=$stage2Store->getResult($idA2);
    $ck($rowA!==null&&$rowA['stage1_status']==='apto'&&$rowA['bos_version']==='bos-1.0.0','S2A stage-2 row stored as apto snapshot');
    $ck($rowA['pareto_layer']===1&&$rowA['pareto_stratum']==='etapa dos única 🎪'&&$rowA['pareto_track']==='stock_known','S2A hand-checked Pareto layer/stratum/track');
    foreach(['opportunity','confidence','risk'] as $idxKey)
        $ck(is_numeric($rowA[$idxKey])&&(float)$rowA[$idxKey]>=0.0&&(float)$rowA[$idxKey]<=100.0,'S2A BOS '.$idxKey.' present within 0..100');
    $ck($rowA['gates']===['G0'=>true,'G1'=>'not_configured','G2'=>'not_configured'],'S2A gates: G0 passthrough, floors unconfigured');
    $baseA=$rowA['profitability']['base'];
    $ck($baseA['status']==='computed','S2A base profitability computed from declared costs');
    $ck($baseA['components']['acquisition_cop']===36875&&$baseA['components']['cod_fee_cop']===6800&&$baseA['components']['CM_kept_cop']===-4175&&$baseA['E_CM_ship_cop']===-10933,'S2A hand-checked base scenario');
    $ck($rowA['profitability']['conservative']['E_CM_ship_cop']===-17476&&$rowA['profitability']['favorable']['E_CM_ship_cop']===-6691,'S2A hand-checked conservative/favorable scenarios');
    $ck($rowA['commercial_authorized']===false,'S2A record stays unauthorized');

    $rowB=$stage2Store->getResult($idB2);
    $ck($rowB!==null&&$rowB['pareto_layer']===2&&$rowB['pareto_stratum']==='etapa dos única 🎪','S2B dominated by S2A in the same stratum (layer 2)');
    $baseB=$rowB['profitability']['base'];
    $ck($baseB['status']==='computed'&&$baseB['components']['acquisition_cop']===39950&&$baseB['components']['cod_fee_cop']===6980&&$baseB['components']['CM_kept_cop']===-1430&&$baseB['E_CM_ship_cop']===-8967,'S2B hand-checked base scenario');

    // Apto rows from the earlier prequalification step have no
    // declared unit cost in this config: honest insufficient data.
    $oldAptos=array_values(array_filter($prequalStore->listByStatus('apto',null,null,null,500),static fn(array $r):bool=>!in_array($r['identity'],[$idA2,$idB2,$idC2],true)));
    if($oldAptos!==[]){
        $oldRow=$stage2Store->getResult($oldAptos[0]['identity']);
        $ck($oldRow!==null&&$oldRow['profitability']['base']['status']==='insufficient_cost_data','pre-existing apto without declared unit cost stays insufficient_cost_data');
    }

    $ck(array_sum($stage2Store->countsByLayer())<=$expectedAptos,'countsByLayer buckets (unrankable aptos excluded) never exceed the apto total');
    $summary=$stage2Store->summarize();
    $ck($summary['total_aptos_evaluated']===$expectedAptos,'summarize total matches the apto count');
    $ck($summary['profitability_availability']===['computed'=>2,'insufficient_cost_data'=>$expectedAptos-2],'only the two declared-cost seeds compute profitability');
    // Equality proof of the payload-free SQL aggregate against the exact
    // PHP reduction over raw MariaDB rows (the legacy algorithm).
    $rawSummaryRows=$wpdb->get_results("SELECT pareto_layer,opportunity,confidence,risk,gates,profitability FROM `$stage2Table`",ARRAY_A);
    $ck(is_array($rawSummaryRows),'raw summary rows readable for the equality proof');
    $expLayers=[];$expGates=['G1_fail'=>0,'G2_fail'=>0,'not_configured'=>0];$expIndex=['O'=>0,'C'=>0,'R'=>0];$expProfit=0;
    foreach($rawSummaryRows as $rawRow){
        $rawLayer=$rawRow['pareto_layer']===null?null:(int)$rawRow['pareto_layer'];
        if($rawLayer!==null&&$rawLayer>=1) $expLayers[$rawLayer]=($expLayers[$rawLayer]??0)+1;
        $rawGates=json_decode((string)$rawRow['gates'],true,12);
        $rawGates=is_array($rawGates)?$rawGates:[];
        if(($rawGates['G1']??null)==='fail') ++$expGates['G1_fail'];
        if(($rawGates['G2']??null)==='fail') ++$expGates['G2_fail'];
        if(($rawGates['G1']??null)==='not_configured'||($rawGates['G2']??null)==='not_configured') ++$expGates['not_configured'];
        foreach(['O'=>'opportunity','C'=>'confidence','R'=>'risk'] as $idxKey=>$idxCol) if($rawRow[$idxCol]!==null) ++$expIndex[$idxKey];
        $rawProfit=json_decode((string)$rawRow['profitability'],true,12);
        if(is_array($rawProfit)&&is_array($rawProfit['base']??null)&&($rawProfit['base']['status']??null)==='computed') ++$expProfit;
    }
    ksort($expLayers);
    $ck($summary['layers']===$expLayers,'SQL aggregate layers equal the PHP reduction over raw rows');
    $ck($summary['gates']===$expGates,'SQL aggregate gates equal the PHP reduction over raw rows');
    $ck($summary['index_availability']===$expIndex,'SQL aggregate O/C/R availability equals the PHP reduction over raw rows');
    $ck($summary['profitability_availability']===['computed'=>$expProfit,'insufficient_cost_data'=>$expectedAptos-$expProfit],'SQL aggregate profitability equals the PHP reduction over raw rows');
    $queueIds=array_map(static fn(array $r):string=>(string)$r['identity'],$stage2Store->listQueue(null,null,'91',null,10));
    $ck($queueIds===[$idA2,$idB2],'listQueue provider_key 91 returns S2A (layer 1) before S2B (layer 2)');
    $categoryKey=hash('sha256',mb_strtolower('Etapa Dos Única 🎪','UTF-8'));
    $queueIdsCat=array_map(static fn(array $r):string=>(string)$r['identity'],$stage2Store->listQueue(null,$categoryKey,null,null,10));
    $ck($queueIdsCat===[$idA2,$idB2],'listQueue category_key returns the stage-2 stratum in queue order');
    // Two-phase paging equality: the concatenation of 10-row pages (cursor
    // continuation) must equal the single full read, and every page row
    // must carry the full table columns (phase B), not just the sort keys.
    $queueFull=array_map(static fn(array $r):string=>(string)$r['identity'],$stage2Store->listQueue(null,null,null,null,500));
    $ck(count($queueFull)===$expectedAptos,'full queue read returns every apto once');
    $paged=[];$cursor=null;
    do {
        $page=$stage2Store->listQueue(null,null,null,$cursor,10);
        foreach($page as $pageRow){
            $ck(array_key_exists('gates',$pageRow)&&array_key_exists('profitability',$pageRow)&&array_key_exists('record_payload',$pageRow),'page row carries the full column shape from phase B');
            $paged[]=(string)$pageRow['identity'];
        }
        $cursor=$page===[]?null:$stage2StoreClass::queueCursorForRow($page[count($page)-1]);
    } while($cursor!==null&&count($paged)<$expectedAptos);
    $ck($paged===$queueFull,'cursor paging concatenates exactly to the full queue order');
    echo "Stage-2 MariaDB runAll, apto-only rows, hand-checked Pareto/profitability PASS\n";

    $run2=$stage2Store->runAll(100);
    $ck($run2['scanned']===$expectedAptos&&$run2['changed']===0&&$run2['done']===true,'replay runAll is idempotent (changed=0)');
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$stage2Table`")===$expectedAptos,'replay writes no extra rows');

    $checkpointRaw=get_option($stage2StoreClass::CHECKPOINT_OPTION,false);
    $ck(is_string($checkpointRaw),'stage-2 checkpoint option stored');
    $checkpoint=json_decode((string)$checkpointRaw,true,12,JSON_THROW_ON_ERROR);
    $ck(($checkpoint['done']??null)===true,'checkpoint records completion');
    $ck(!array_key_exists('cursor_identity',$checkpoint),'checkpoint carries no cursor field (completion record only)');
    $ck(($checkpoint['prequal_rules_version']??null)==='prequal-1.1.0','checkpoint records the prequal rules version');
    $ck(($checkpoint['population_sha256']??null)===$rowA['population_sha256']&&($checkpoint['config_sha256']??null)===$rowA['stage2_config_sha256'],'checkpoint hashes match the stored rows');
    // P1-3 equality proof: the population hash produced by the materialized
    // identity snapshot must equal the hash of the legacy latest-per-identity
    // CTE over the raw catalog (one line per identity, as the run keeps the
    // first row of a duplicated latest observation and flags the rest).
    $catalogTable=$wpdb->prefix.'bakata_visible_catalog';
    $legacyLatest=$wpdb->get_results(
        "SELECT t.identity,t.observed_at,t.digest FROM `$catalogTable` t"
        ." JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$catalogTable` GROUP BY identity) l"
        ." ON l.identity=t.identity AND l.latest_at=t.observed_at",ARRAY_A);
    $ck(is_array($legacyLatest),'legacy latest-per-identity CTE readable for the equality proof');
    $legacyById=[];
    foreach($legacyLatest as $legacyRow)
        $legacyById[$legacyRow['identity']]??=$legacyRow['identity'].'|'.$legacyRow['observed_at'].'|'.$legacyRow['digest'];
    $legacyLines=array_values($legacyById);
    sort($legacyLines,SORT_STRING);
    $ck(hash('sha256',implode("\n",$legacyLines))===$rowA['population_sha256'],'P1-3 population hash equals the legacy CTE (no evaluated population changed)');
    echo "Stage-2 replay and checkpoint PASS\n";

    // Snapshot prune on MariaDB: a newer stock-0 observation demotes
    // S2A at stage 1; the next stage-2 pass must prune its stale row.
    // The demotion timestamp is newer than the seed capture ($now-3600)
    // yet within the decode/stage-1 freshness windows at rerun time.
    $rowA2Demoted=$rowA2;$rowA2Demoted['display_stock']='0';
    $atDemoted=gmdate('Y-m-d\TH:i:s',$now-60).'.000Z';
    $decodedDemoted=$decode(['schema'=>'bakata-dropify-visible-v2','captured_at'=>$atDemoted,'rows'=>[$rowA2Demoted]]);
    $ck($decodedDemoted[0]['identity']===$idA2,'demotion observation keeps the S2A identity');
    $ck($panel::persist($decodedDemoted,1)===['inserted'=>1,'replayed'=>0],'demotion observation persisted');
    $s1Demoted=$prequalStore->runAll(100);
    $ck($s1Demoted['done']===true,'stage-1 rerun after demotion completes: '.json_encode($s1Demoted));
    $ck($prequalStore->getResult($idA2)['status']!=='apto','S2A demoted from apto by the stock-0 observation');
    $pruneRun=$stage2Store->runAll(100);
    $ck($pruneRun['scanned']===$expectedAptos-1&&$pruneRun['done']===true,'stage-2 rerun after demotion scans one fewer apto: '.json_encode($pruneRun));
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$stage2Table`")===$expectedAptos-1,'stage-2 stale row pruned on MariaDB (row count drops)');
    $ck($stage2Store->getResult($idA2)===null,'demoted S2A no longer readable from the stage-2 store');
    $ck($stage2Store->getResult($idB2)!==null,'remaining apto S2B survives the prune');
    echo "Stage-2 snapshot prune on MariaDB PASS\n";

    $ck((array)wp_count_posts('product')===(array)$before&&count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
} finally {
    wp_set_current_user($previousUser);
}
echo "Commercial stage-2 persistence on disposable MariaDB PASS\n";
