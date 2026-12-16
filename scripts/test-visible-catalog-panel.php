<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
use Bakata\Core\Intelligence\VisibleCatalogPanel as Panel;
function ck(bool $ok): void {if(!$ok) throw new RuntimeException('Assertion failed');}
$now=time();
$at=gmdate('Y-m-d\TH:i:s',$now).'.000Z';
$row=['external_id'=>'96','sku'=>'025216','title'=>'Producto á','display_price'=>'7.000','suggested_price'=>'17.000','display_stock'=>'0','category'=>'Otro','warehouse'=>'Bodega','store'=>'Tienda'];
$data=['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at,'rows'=>[$row]];
$decode=static fn($d)=>Panel::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
$r=$decode($data)[0];
$v=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
ck($v['display_price']===7000 && $v['suggested_price']===17000 && $v['display_stock']===0 && $v['sku']==='025216');
ck($decode($data)===$decode($data));
foreach (['token'=>'secret','display_price'=>'-2','external_id'=>'0','store'=>'','display_stock'=>'10000001'] as $k=>$v) {
 $bad=$data;$bad['rows'][0][$k]=$v;
 try {$decode($bad);throw new RuntimeException('accepted invalid row');} catch(InvalidArgumentException) {}
}
$bad=$data;$bad['rows'][]=$row;
try {$decode($bad);throw new RuntimeException('accepted duplicate');} catch(InvalidArgumentException) {}
$bad=$data;$bad['captured_at']='2099-01-01T00:00:00.000Z';
try {$decode($bad);throw new RuntimeException('accepted future');} catch(InvalidArgumentException) {}
echo "Visible catalog decode PASS\n";

// Cross-view navigation carries only bounded, compatible GET filters.
ck(Panel::sharedFilters(['bk_q'=>'025216','bk_category'=>'Hogar','bk_warehouse'=>'Bodega','bk_stock'=>'positive','bk_sort'=>'price_low','bk_status'=>'review','bk_history'=>str_repeat('a',64),'bk_page'=>5,'page'=>'external'])===['bk_q'=>'025216','bk_category'=>'Hogar','bk_warehouse'=>'Bodega','bk_stock'=>'positive','bk_sort'=>'price_low']);
ck(Panel::sharedFilters(['bk_q'=>str_repeat('x',481),'bk_category'=>['bad'],'bk_warehouse'=>'','bk_stock'=>'invalid','bk_sort'=>'stock_low','redirect'=>'https://example.invalid'])===[]);
ck(Panel::sharedFilters([])===[]);
echo "Observed product shared filter contract PASS\n";

// browsePage needs only exists/COUNT/LIMIT-OFFSET from $wpdb; a minimal fake suffices.
if (!defined('ARRAY_A')) define('ARRAY_A','ARRAY_A');
$fakeWpdb=new class {
    public string $prefix='wp_';
    public string $last_error='';
    public bool $existsFlag=false;
    public $total=0;
    public function prepare($query,...$args) {
        $i=0;
        return preg_replace_callback('/%[sd]/',static function($m) use (&$i,$args) {
            $a=$args[$i++]??'';
            return $m[0]==='%d'?(string)(int)$a:"'".(string)$a."'";
        },(string)$query);
    }
    public function esc_like($s) { return addcslashes((string)$s,'%_\\'); }
    public function get_var($query=null) {
        return $this->existsFlag && is_string($query) && str_contains($query,'SHOW TABLES LIKE')
            ?'wp_bakata_visible_catalog':null;
    }
    public function get_results($query,$output=null) {
        if (str_contains((string)$query,'COUNT(*) AS total')) return [['total'=>(string)$this->total]];
        if (!preg_match('/LIMIT (\d+) OFFSET (\d+)/',(string)$query,$m)) return [];
        $rows=[];$end=min((int)$this->total,(int)$m[2]+(int)$m[1]);
        for($n=(int)$m[2];$n<$end;$n++) $rows[]=['identity'=>(string)($n+1)];
        return $rows;
    }
};
$GLOBALS['wpdb']=$fakeWpdb;
ck(Panel::browsePage([],7)===['total'=>0,'page'=>1,'pages'=>1,'rows'=>[]]);
$fakeWpdb->existsFlag=true;$fakeWpdb->total=120;
$p=Panel::browsePage([],999);
ck($p['total']===120&&$p['pages']===3&&$p['page']===3&&count($p['rows'])===20&&$p['rows'][0]['identity']==='101');
$p=Panel::browsePage([],0);
ck($p['page']===1&&$p['pages']===3&&count($p['rows'])===50);
$fakeWpdb->total=100;$p=Panel::browsePage([],99);
ck($p['pages']===2&&$p['page']===2&&count($p['rows'])===50);
$fakeWpdb->total='x';
try { Panel::browsePage([]); throw new RuntimeException('accepted non-numeric total'); }
catch (RuntimeException $e) { ck($e->getMessage()==='Count'); }
unset($GLOBALS['wpdb']);
echo "Visible catalog browsePage counts and clamped pagination PASS\n";

// Per-request memo: repeated aggregate reads must not re-query; exceptions replay.
// AdminPanel is required only for its CAPABILITY constant used by summary().
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminPanel.php';
if (!function_exists('current_user_can')) { function current_user_can(string $capability): bool { return true; } }
$memoDb=new class {
    public string $prefix='wp_';
    public string $last_error='';
    public bool $fail=false;
    public int $summaryQueries=0;
    public int $overviewQueries=0;
    public function suppress_errors(bool $v=true) { return false; }
    public function prepare($query,...$args) {
        $i=0;
        return preg_replace_callback('/%[sd]/',static function($m) use (&$i,$args) {
            $a=$args[$i++]??'';
            return $m[0]==='%d'?(string)(int)$a:"'".(string)$a."'";
        },(string)$query);
    }
    public function esc_like($s) { return addcslashes((string)$s,'%_\\'); }
    public function get_var($query=null) {
        $u=str_replace('\\_','_',(string)$query); // esc_like() escapes underscores in SHOW TABLES LIKE.
        return is_string($query) && str_contains($u,'wp_bakata_visible_catalog') ? 'wp_bakata_visible_catalog' : null;
    }
    public function get_row($query,$output=null) {
        $q=(string)$query;
        if (str_contains($q,'COUNT(*) observations')) {
            $this->summaryQueries++;
            if ($this->fail) { $this->last_error='boom'; return null; }
            $this->last_error='';
            return ['products'=>'3','observations'=>'5','latest'=>'2026-12-15T00:00:00.000Z'];
        }
        $this->overviewQueries++;
        if ($this->fail) { $this->last_error='boom'; return null; }
        $this->last_error='';
        return ['products'=>'3','review'=>'1','stale'=>'0','future'=>'0','stock_zero'=>'1','stock_unknown'=>'1','price_missing'=>'0'];
    }
};
$GLOBALS['wpdb']=$memoDb;
Panel::resetRequestCache();
$summary1=Panel::summary();
ck($summary1===['products'=>3,'observations'=>5,'latest'=>'2026-12-15T00:00:00.000Z','reference'=>9999]);
ck(Panel::summary()===$summary1 && $memoDb->summaryQueries===1);
$overviewNow=$now+3600;
$overview1=Panel::observedOverview($overviewNow);
ck($overview1!==null && $overview1['products']===3 && $overview1['review']===1 && $overview1['retained']===2 && $overview1['research']===null);
ck(Panel::observedOverview($overviewNow)===$overview1 && $memoDb->overviewQueries===1);
Panel::observedOverview($overviewNow+1);
ck($memoDb->overviewQueries===2);
Panel::resetRequestCache();
$memoDb->fail=true;
$thrown=0;
for($i=0;$i<2;$i++){ try { Panel::observedOverview($overviewNow); } catch (RuntimeException $e) { ck($e->getMessage()==='Read'); $thrown++; } }
ck($thrown===2 && $memoDb->overviewQueries===3);
$memoDb->fail=false; // Would succeed now, but the memoized exception must still replay.
try { Panel::observedOverview($overviewNow); throw new RuntimeException('memoized exception not replayed'); } catch (RuntimeException $e) { ck($e->getMessage()==='Read'); }
ck($memoDb->overviewQueries===3);
Panel::resetRequestCache();
ck(Panel::observedOverview($overviewNow)!==null && $memoDb->overviewQueries===4);
unset($GLOBALS['wpdb']);
echo "Visible catalog per-request memo PASS\n";

$req=['schema'=>'bakata-catalog-census-request-v1','request_id'=>'catalog-'.str_repeat('a',32),
 'operator_id'=>1,'requested_at'=>$now,'expires_at'=>$now+604800];
ck(Panel::censusRequestValid($req,$now));
ck(!Panel::censusRequestValid($req,$now+604800));
ck(!Panel::censusRequestValid($req,$now-1));
foreach (['operator_id'=>'1','request_id'=>'anything','expires_at'=>$now+604801,'schema'=>'other'] as $k=>$v) {
 $bad=$req;$bad[$k]=$v;ck(!Panel::censusRequestValid($bad,$now));
}
$bad=$req;$bad['command']='docker run';ck(!Panel::censusRequestValid($bad,$now));
echo "Catalog census request validation PASS\n";

$at=gmdate('Y-m-d\TH:i:s',$now).'+00:00';
$status=['schema'=>'bakata-catalog-capture-status-v1','published_at'=>$now,'source_sha'=>str_repeat('a',40),
 'capture'=>['discovered'=>130,'captured_pages'=>13,'captured_observations'=>130,'new'=>100,
  'updated'=>0,'unchanged'=>0,'pending_reference'=>9999-130,'failed_windows'=>0,
  'uncertain_windows'=>0,'duplicates'=>0,'repeated_observations'=>0,'stock_unknown'=>5,
  'speed_products_per_hour'=>4254.55,'last_checkpoint_at'=>$at,'eta_seconds'=>8354,
  'eta_basis'=>'reference','next_page'=>14,'state'=>'incomplete','reference_total'=>9999,
  'coverage_verified'=>false,'provider_total_verified'=>false,'global_snapshot'=>false],
 'history'=>[['window'=>1,'run'=>'pilot-abcdef','kind'=>'runtime','pages'=>10,'products'=>100,
  'captured_at'=>$at,'reader_state'=>'reader-disabled-verified','aws_services'=>['sts','rolesanywhere']]],
 'components'=>['reader'=>'disabled-verified','aws'=>['sts'=>'verified','rolesanywhere'=>'verified',
  'scheduler'=>'verified','secretsmanager'=>'unknown']]];
$statusDecode=static fn($d)=>Panel::decodeStatus(json_encode($d,JSON_THROW_ON_ERROR),$now);
ck($statusDecode($status)===$status);
foreach ([
 ['capture','reference_total',10000],['capture','coverage_verified',true],
 ['capture','provider_total_verified',true],['capture','global_snapshot',true],
 ['capture','state','Bad State'],['capture','next_page',0],['capture','uncertain_windows',2],
 ['capture','eta_basis','other'],['published_at',null,$now+301],['schema',null,'other'],
 ['source_sha',null,'xyz'],['components','reader','enabled'],
] as [$section,$key,$value]) {
 $bad=$status;
 if ($section==='published_at') $bad['published_at']=$value;
 elseif ($section==='schema') $bad['schema']=$value;
 elseif ($section==='source_sha') $bad['source_sha']=$value;
 else $bad[$section][$key]=$value;
 try {$statusDecode($bad);throw new RuntimeException('accepted invalid status');} catch(InvalidArgumentException) {}
}
$bad=$status;$bad['capture']['extra']=1;
try {$statusDecode($bad);throw new RuntimeException('accepted extra field');} catch(InvalidArgumentException) {}
$bad=$status;$bad['history'][0]['aws_services']=['ec2'];
try {$statusDecode($bad);throw new RuntimeException('accepted unknown service');} catch(InvalidArgumentException) {}
$bad=$status;$bad['history'][0]['window']=0;
try {$statusDecode($bad);throw new RuntimeException('accepted invalid window');} catch(InvalidArgumentException) {}
$bad=$status;$bad['history']=array_fill(0,21,$status['history'][0]);
try {$statusDecode($bad);throw new RuntimeException('accepted oversized history');} catch(InvalidArgumentException) {}
try {Panel::decodeStatus(str_repeat('x',32769),$now);throw new RuntimeException('accepted oversized status');} catch(InvalidArgumentException) {}
echo "Catalog capture status validation PASS\n";

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/FunnelPanel.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/RecommendationAuthorization.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CustomerServiceCatalogReader.php';
$reader=\Bakata\Core\Intelligence\CustomerServiceCatalogReader::class;
$fact=$reader::project($r,$now);
$payload=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
ck($fact['schema']==='bakata-customer-catalog-fact-v1' && $fact['display_price_minor']===7000
    && $fact['stock_reported']===0 && $fact['title']===$payload['title']);
ck($fact['commercial_authorized']===false && $fact['currency']===null && $fact['acquisition_cost_minor']===null);
ck(in_array('stock-reported-zero',$fact['flags'],true));
$rec=$reader::recommendations($now);
ck($rec['state']==='awaiting-authorization-criterion' && $rec['rows']===[] && $rec['published']===false);
$join=$reader::joinFact('dropi-1-96',$fact,'025216');
ck($join['exact']===false && $join['external_id_match']===true && $join['store_match']===false
   && $join['sku_match']===true && $join['reason']==='supplier-store-unbound');
ck($reader::joinFact('dropi-1-97',$fact)['reason']==='external-id-mismatch');
ck($reader::joinFact('bad',$fact)['reason']==='invalid-product-ref');
$bound=$fact;$bound['supplier_store_id']='1';
ck($reader::joinFact('dropi-1-96',$bound,'025216')['exact']===true);
ck($reader::joinFact('dropi-1-96',$bound)['exact']===true);
ck($reader::joinFact('dropi-1-96',$bound,'other')['reason']==='sku-mismatch');
$v2=$data;$v2['schema']='bakata-dropify-visible-v2';
foreach ($v2['rows'] as $index=>$row) $v2['rows'][$index]['supplier_store_id']='1';
$decodedV2=$decode($v2);
ck($decodedV2[0]['identity']===$r['identity']);
$factV2=$reader::project($decodedV2[0],$now);
ck($factV2['supplier_store_id']==='1');
ck($reader::joinFact('dropi-1-96',$factV2,'025216')['exact']===true);
$bad=$v2;unset($bad['rows'][0]['supplier_store_id']);
try {$decode($bad);throw new RuntimeException('accepted v2 without supplier store');} catch(InvalidArgumentException) {}
foreach (['0','abc',''] as $value) {
 $bad=$v2;$bad['rows'][0]['supplier_store_id']=$value;
 try {$decode($bad);throw new RuntimeException('accepted invalid supplier store');} catch(InvalidArgumentException) {}
}
foreach ([0,-1] as $at) {
 try {$reader::project($r,$at);throw new RuntimeException('accepted invalid time');} catch(InvalidArgumentException) {}
}
try {$reader::lookup('x',$now,0);throw new RuntimeException('accepted invalid limit');} catch(InvalidArgumentException) {}
echo "Customer service factual read-only reader PASS\n";

$auth=\Bakata\Core\Intelligence\RecommendationAuthorization::class;
$clock=1796830000;
$unapproved=['schema'=>'bakata-recommendation-policy-v2','criterion_version'=>'customer-recommendation-criterion-v1','approved'=>false,'approval_ref'=>null,
 'valid_until'=>null,'allowed_actions'=>[],'min_margin_bps'=>null,'allowed_risk_flags'=>[],'max_age_seconds'=>null];
$policy=['schema'=>'bakata-recommendation-policy-v2','criterion_version'=>'customer-recommendation-criterion-v1','approved'=>true,'approval_ref'=>'owner-policy-1',
 'valid_until'=>$clock+3600,'allowed_actions'=>['scale'],'min_margin_bps'=>2000,
 'allowed_risk_flags'=>['reviewed'],'max_age_seconds'=>3600];
$rec=['product_ref'=>'dropi-1-96','action'=>'scale','margin_bps'=>2500,
 'risk_flags'=>['reviewed'],'as_of'=>$clock-60,'evidence_as_of'=>$clock-120,
 'published'=>true,'commercially_authorized'=>true,'price_verified'=>true,
 'stock_verified'=>true,'availability_verified'=>true,
 'profitability_evidence_ref'=>'profit-1','logistics_evidence_ref'=>'logistics-1',
 'evidence_refs'=>['review-1','profit-1','logistics-1']];
ck($auth::evaluate($rec,$policy,$clock)['authorized']===true);
foreach ([['action'=>'hold'],['margin_bps'=>100],['risk_flags'=>['unreviewed']],
          ['as_of'=>$clock-7200],['as_of'=>$clock+60],['evidence_refs'=>[]]] as $bad) {
 $mut=$rec;foreach($bad as $k=>$value)$mut[$k]=$value;
 $check=$auth::evaluate($mut,$policy,$clock);
 ck($check['authorized']===false && $check['reasons']!==[]);
}
foreach ([['published','not-published'],['commercially_authorized','not-commercially-authorized'],
          ['price_verified','price-unverified'],['stock_verified','stock-unverified'],
          ['availability_verified','availability-unverified']] as [$field,$reason]) {
 $mut=$rec;$mut[$field]=false;
 $check=$auth::evaluate($mut,$policy,$clock);
 ck($check['authorized']===false && in_array($reason,$check['reasons'],true));
}
$mut=$rec;$mut['evidence_as_of']=$clock-7200;
ck(in_array('evidence-stale',$auth::evaluate($mut,$policy,$clock)['reasons'],true));
$mut=$rec;$mut['evidence_as_of']=$clock+60;
ck(in_array('evidence-future',$auth::evaluate($mut,$policy,$clock)['reasons'],true));
ck($auth::evaluate($rec,null,$clock)['reasons']===['policy-missing']);
ck($auth::evaluate($rec,$unapproved,$clock)['reasons']===['policy-unapproved']);
ck($auth::evaluate($rec,array_merge($policy,['valid_until'=>$clock-1]),$clock)['reasons']===['policy-expired']);
ck($auth::policy('{}')===null);
$second=$rec;$second['product_ref']='dropi-1-97';$second['action']='hold';
$approvedRows=$reader::recommendations($clock,[$rec,$second],$policy);
ck($approvedRows['state']==='authorized-for-read' && count($approvedRows['rows'])===1
   && $approvedRows['rejected']===1 && $approvedRows['policy_ref']==='owner-policy-1');
$none=$reader::recommendations($clock,[$second],$policy);
ck($none['state']==='no-authorized-recommendations' && $none['rows']===[] && $none['commercial_authorized']===false);
echo "Recommendation authorization mechanism PASS\n";

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/ObservedFunnelPublishedView.php';
$observedView=['schema'=>'bakata-bif-observed-view-v1','mode'=>'observed-bridge','as_of'=>$now,
 'store_id'=>'1','policy_digest'=>str_repeat('a',64),'input_digest'=>str_repeat('b',64),
 'evaluated'=>2,'counts'=>['blocked'=>0,'review'=>2,'excluded'=>0,'watch'=>0,'shortlisted'=>0],
 'shortlist'=>[],'ranking'=>[
   ['position'=>1,'candidate_id'=>'dropi-1-96','state'=>'review','reasons'=>['category-missing'],'stock_reported'=>0],
   ['position'=>2,'candidate_id'=>'dropi-1-97','state'=>'review','reasons'=>['stock-unknown'],'stock_reported'=>null]],
 'ranking_truncated'=>false,'coverage_verified'=>false,'commercial_authorized'=>false,'provider_queries'=>0];
$viewDecode=static fn($d)=>\Bakata\Core\Intelligence\ObservedFunnelPublishedView::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
ck($viewDecode($observedView)===$observedView);
foreach ([['coverage_verified',true],['commercial_authorized',true],['provider_queries',1],
          ['extra',1],['as_of',$now+301],['policy_digest','x'],
          ['counts',['blocked'=>1,'review'=>2,'excluded'=>0,'watch'=>0,'shortlisted'=>0]],
          ['ranking',[['position'=>3,'candidate_id'=>'dropi-1-96','state'=>'review','reasons'=>[],'stock_reported'=>0]]],
          ['ranking',[['position'=>1,'candidate_id'=>'dropi-1-96','state'=>'unknown','reasons'=>[],'stock_reported'=>0]]]] as [$key,$value]) {
 $bad=$observedView;$bad[$key]=$value;
 try {$viewDecode($bad);throw new RuntimeException('accepted invalid observed view');} catch(InvalidArgumentException) {}
}
echo "Observed funnel view validation PASS\n";

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/RecommendationPolicyPublishedView.php';
$policySha=str_repeat('a',64);
$dimensions=[];
foreach (['profitability','demand','competition','supplier','logistics','advertising'] as $name) {
    $dimensions[]=['dimension'=>$name,'score'=>null,'weight_bps'=>1000,'points_bps'=>null,'reason'=>'missing-evidence'];
}
$candidate=['schema'=>'bakata-commercial-candidate-v1','kind'=>'commercial-candidate',
 'policy_version'=>'rec-policy-2026-12-09-v1','policy_sha256'=>$policySha,
 'product_ref'=>'dropi-1-96','observed_at'=>$now-60,'as_of'=>$now,'state'=>'blocked',
 'band'=>null,'total'=>null,'dimensions'=>$dimensions,'blockers'=>['stock-unknown'],
 'missing'=>['demand'],'economics'=>['currency'=>'COP','unit'=>'minor-100-per-peso'],
 'sensitivity'=>null,'authorized_recommendation'=>false,'approved_for_publication'=>false,
 'commercial_authorized'=>false,'coverage_verified'=>false];
$report=['schema'=>'bakata-recommendation-report-v1','as_of'=>$now,
 'policy_version'=>'rec-policy-2026-12-09-v1','policy_sha256'=>$policySha,
 'candidates'=>[$candidate],
 'counts'=>['states'=>['ranked'=>0,'uncertain'=>0,'blocked'=>1],
            'bands'=>['priority-candidate'=>0,'validation-candidate'=>0,'further-research'=>0,
                      'low-priority'=>0,'discard'=>0,'unclassified'=>1]],
 'coverage_verified'=>false,'commercial_authorized'=>false];
$reportDecode=static fn($d)=>\Bakata\Core\Intelligence\RecommendationPolicyPublishedView::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
ck($reportDecode($report)===$report);
foreach ([['commercial_authorized',true],['coverage_verified',true],['as_of',$now+301],['extra',1]] as [$k,$value]) {
 $bad=$report;$bad[$k]=$value;
 try {$reportDecode($bad);throw new RuntimeException('accepted invalid report');} catch(InvalidArgumentException) {}
}
foreach ([['commercial_authorized',true],['band','priority-candidate'],['dimensions',array_slice($dimensions,0,5)]] as [$k,$value]) {
 $bad=$report;$bad['candidates'][0][$k]=$value;
 try {$reportDecode($bad);throw new RuntimeException('accepted invalid candidate');} catch(InvalidArgumentException) {}
}
$bad=$report;$bad['counts']['states']['blocked']=2;
try {$reportDecode($bad);throw new RuntimeException('accepted invalid counts');} catch(InvalidArgumentException) {}
echo "Recommendation policy report validation PASS\n";

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialFunnelPublishedView.php';
$funnelCandidate=['product_ref'=>'dropi-1-96','title'=>'Producto','category'=>'Hogar',
 'stock_reported'=>null,'base_price_reported'=>'6500.00','screening_state'=>'review',
 'screening_reasons'=>['category-missing'],'policy_state'=>'blocked','policy_band'=>null,
 'policy_total'=>null,'margin_bps'=>null,'max_cpa_minor'=>null,'break_even_price_minor'=>null,
 'blockers'=>['stock-unknown'],'missing'=>['demand']];
$funnel=['schema'=>'bakata-commercial-funnel-v1','as_of'=>$now,'store_id'=>'1',
 'quality'=>['identities'=>1,'stock'=>['known'=>0,'unknown'=>1,'zero'=>0,'positive'=>0],
   'missing'=>['title'=>0,'sku'=>0,'base_price'=>0,'suggested_price'=>0,'category'=>0,'warehouse'=>0],
   'unresolved_type'=>0,'distinct_categories'=>0,'stale'=>0,'future'=>0,'source_digest'=>str_repeat('a',64)],
 'screening'=>[],
 'policy'=>['version'=>'rec-policy-2026-12-09-v1','sha256'=>str_repeat('a',64),
   'counts'=>['states'=>['ranked'=>0,'uncertain'=>0,'blocked'=>1],
              'bands'=>['priority-candidate'=>0,'validation-candidate'=>0,'further-research'=>0,'low-priority'=>0,'discard'=>0,'unclassified'=>1]]],
 'candidates'=>[$funnelCandidate],'selection_ready'=>0,
 'coverage_verified'=>false,'commercial_authorized'=>false,'provider_queries'=>0];
$funnelDecode=static fn($d)=>\Bakata\Core\Intelligence\CommercialFunnelPublishedView::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
ck($funnelDecode($funnel)===$funnel);
foreach ([['commercial_authorized',true],['coverage_verified',true],['selection_ready',-1],['as_of',$now+301],['extra',1]] as [$k,$value]) {
 $bad=$funnel;$bad[$k]=$value;
 try {$funnelDecode($bad);throw new RuntimeException('accepted invalid funnel');} catch(InvalidArgumentException) {}
}
$bad=$funnel;$bad['candidates'][0]['policy_state']='ranked';
try {$funnelDecode($bad);throw new RuntimeException('accepted invalid candidate');} catch(InvalidArgumentException) {}
$bad=$funnel;$bad['policy']['counts']['states']['blocked']=-1;
try {$funnelDecode($bad);throw new RuntimeException('accepted invalid counts');} catch(InvalidArgumentException) {}
echo "Commercial funnel view validation PASS\n";

// FunnelPanel render hardening: bounded option lists, per-row isolation and long cursors.
if (!function_exists('sanitize_text_field')) { function sanitize_text_field(string $text): string { return trim(strip_tags($text)); } }
if (!function_exists('wp_unslash')) { function wp_unslash(mixed $value): mixed { return $value; } }
if (!function_exists('sanitize_key')) { function sanitize_key(string $key): string { return strtolower((string)preg_replace('/[^a-z0-9_\-]/i','',$key)); } }
$funnel=\Bakata\Core\Intelligence\FunnelPanel::class;
$optionSlice=new ReflectionMethod($funnel,'optionSlice');
$layers=[];
for ($i=1;$i<=120;$i++) $layers[$i]=$i*10;
$_GET=[];
$capped=$optionSlice->invoke(null,$layers);
ck(count($capped)===50 && array_key_first($capped)===1 && array_key_last($capped)===50);
ck(count($layers)===120 && array_sum($layers)===array_sum(array_map(static fn(int $i): int=>$i*10,range(1,120))), 'cap must not change source counts');
$_GET=['bk_options_all'=>'1'];
ck($optionSlice->invoke(null,$layers)===$layers);
$_GET=[];
echo "Funnel option lists bounded without changing counts PASS\n";

$payload=json_encode(['external_id'=>'96','sku'=>'025216','title'=>'Producto','display_price'=>7000,
    'suggested_price'=>17000,'display_stock'=>3,'category'=>'Hogar','warehouse'=>'Bodega','store'=>'Tienda'],JSON_THROW_ON_ERROR);
$validRow=['identity'=>hash('sha256',json_encode(['Tienda','96'],JSON_THROW_ON_ERROR)),
    'observed_at'=>gmdate('Y-m-d\TH:i:s',$now).'.000Z','digest'=>hash('sha256',$payload),'payload'=>$payload];
$isolate=new ReflectionMethod($funnel,'observedRowOrUnavailable');
$ok=$isolate->invoke(null,$validRow,$now);
ck(!isset($ok['unavailable']) && $ok['status']==='review' && $ok['title']==='Producto' && $ok['stock']===3);
$badDigest=$validRow;$badDigest['digest']=str_repeat('c',64);
$bad=$isolate->invoke(null,$badDigest,$now);
ck(($bad['unavailable']??false)===true && $bad['identity']===$validRow['identity']
    && $bad['reason']==='Digest de observación no coincide');
$sparsePayload=json_encode(['external_id'=>'96','store'=>'Tienda'],JSON_THROW_ON_ERROR);
$sparseRow=['identity'=>hash('sha256',json_encode(['Tienda','96'],JSON_THROW_ON_ERROR)),
    'observed_at'=>gmdate('Y-m-d\TH:i:s',$now).'.000Z','digest'=>hash('sha256',$sparsePayload),'payload'=>$sparsePayload];
set_error_handler(static function(int $severity,string $message): bool { throw new ErrorException($message,0,$severity); });
try { $sparse=$isolate->invoke(null,$sparseRow,$now); } finally { restore_error_handler(); }
ck(($sparse['unavailable']??false)===false && $sparse['stock']===null && $sparse['display_price']===null
    && in_array('stock-unknown',$sparse['flags'],true) && in_array('category-missing',$sparse['flags'],true));
echo "Funnel observed row isolation and missing-key defaults PASS\n";

$stage2Params=new ReflectionMethod($funnel,'stage2Params');
$tuple=['layer'=>4,'opportunity'=>'0.123456','confidence'=>'0.654321','risk'=>'0.111111',
    'store'=>str_repeat('😀',512),'external_id'=>str_repeat('9',30),'identity'=>str_repeat('a',64)];
$longCursor=rtrim(strtr(base64_encode(json_encode($tuple,JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES)),'+/','-_'),'=');
ck(strlen($longCursor)>1024 && strlen($longCursor)<=4096);
$_GET=['bk_stage2_cursor'=>$longCursor];
ck($stage2Params->invoke(null)['cursor']===$longCursor);
$_GET=['bk_stage2_cursor'=>str_repeat('a',4097)];
ck($stage2Params->invoke(null)['cursor']==='');
$_GET=[];
echo "Funnel long stage-2 cursor preserved within bound PASS\n";
