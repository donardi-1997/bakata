<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
 || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
$panel=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
global $wpdb;
$table=$wpdb->prefix.'bakata_visible_catalog';
if ($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($table)))!==null) throw new RuntimeException('Fixture table already exists');
$before=wp_count_posts('product');
$orders=count(wc_get_orders(['limit'=>10,'return'=>'ids']));
$now=time();
$at=gmdate('Y-m-d\TH:i:s',$now).'.000Z';
$row=['external_id'=>'96','sku'=>'025216','title'=>'Producto á','display_price'=>'7.000','suggested_price'=>'17.000','display_stock'=>'0','category'=>'Otro','warehouse'=>'Bodega','store'=>'Tienda'];
$data=['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at,'rows'=>[$row]];
$decode=static fn($d)=>$panel::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
$ck=static function(bool $ok):void {if(!$ok) throw new RuntimeException('Persistence assertion');};
$first=$decode($data);
$ck($panel::persist($first,1)===['inserted'=>1,'replayed'=>0]);
$ck($panel::persist($first,1)===['inserted'=>0,'replayed'=>1]);
$changed=$data;$changed['captured_at']=gmdate('Y-m-d\TH:i:s',$now+1).'.000Z';$changed['rows'][0]['display_price']='8.000';
$ck($panel::persist($decode($changed),1)===['inserted'=>1,'replayed'=>0]);
$conflict=$data;$conflict['rows'][0]['display_price']='9.000';
$newRow=$row;$newRow['external_id']='97';array_unshift($conflict['rows'],$newRow);
try {$panel::persist($decode($conflict),1);throw new RuntimeException('Conflict accepted');} catch(InvalidArgumentException) {}
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table")===2);
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===1);
$last=$wpdb->get_var("SELECT payload FROM $table ORDER BY observed_at DESC LIMIT 1");
$ck(json_decode($last,true)['display_price']===8000);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Visible catalog persistence, replay, conflict rollback and WooCommerce invariants PASS\n";

/* Real archive reader used by deferred reconciliation: valid, digest, identity,
   amount and absence cases against the durable table (not a stub). The dedicated
   bakata.store row is deleted afterwards so later counts are unaffected. */
$candidateRow=['external_id'=>'98167','sku'=>'S-98167','title'=>'Candidato archivo','display_price'=>'7000','suggested_price'=>'17000','display_stock'=>'0','category'=>'Otro','warehouse'=>'Bodega','store'=>'bakata.store'];
$candidateData=['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\TH:i:s',$now+2).'.000Z','rows'=>[$candidateRow]];
$candidateIdentity=hash('sha256',json_encode(['bakata.store','98167'],JSON_THROW_ON_ERROR));
$ck($panel::persist($decode($candidateData),1)===['inserted'=>1,'replayed'=>0]);
$candidateExpected=['external_id'=>'98167','sku'=>'S-98167','title'=>'Candidato archivo','display_price'=>'7000','suggested_price'=>'17000','display_stock'=>'0','category'=>'Otro','warehouse'=>'Bodega','store'=>'bakata.store'];
$ck($panel::archivedCandidateRow('98167')===$candidateExpected);
$stored=$wpdb->get_row($wpdb->prepare("SELECT payload,digest FROM $table WHERE identity=%s ORDER BY observed_at DESC LIMIT 1",$candidateIdentity),ARRAY_A);
$ck(is_array($stored)&&is_string($stored['payload']??null)&&is_string($stored['digest']??null));
$restoreCandidate=static function() use ($wpdb,$table,$candidateIdentity,$stored,$ck):void {
    $ck($wpdb->query($wpdb->prepare("UPDATE $table SET payload=%s,digest=%s WHERE identity=%s",$stored['payload'],$stored['digest'],$candidateIdentity))===1);
};
$tamperCandidate=static function(callable $mutate) use ($wpdb,$table,$candidateIdentity,$stored,$ck):void {
    $data=json_decode($stored['payload'],true,12,JSON_THROW_ON_ERROR);
    $mutate($data);
    $payload=json_encode($data,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
    $ck($wpdb->query($wpdb->prepare("UPDATE $table SET payload=%s,digest=%s WHERE identity=%s",$payload,hash('sha256',$payload),$candidateIdentity))===1);
};
$rejectCandidate=static function(string $externalId) use ($panel):void {
    try {$panel::archivedCandidateRow($externalId);throw new LogicException('Archived candidate accepted');} catch(RuntimeException) {}
};
$ck($wpdb->query($wpdb->prepare("UPDATE $table SET digest=%s WHERE identity=%s",str_repeat('0',64),$candidateIdentity))===1);
$rejectCandidate('98167');
$restoreCandidate();
$ck($panel::archivedCandidateRow('98167')===$candidateExpected);
$tamperCandidate(static function(array &$data):void {$data['external_id']='98208';});
$rejectCandidate('98167');
$restoreCandidate();
$tamperCandidate(static function(array &$data):void {$data['display_price']='abc';});
$rejectCandidate('98167');
$restoreCandidate();
$ck($panel::archivedCandidateRow('98167')===$candidateExpected);
$ck($panel::archivedCandidateRow('98208')===null);
$ck($wpdb->query($wpdb->prepare("DELETE FROM $table WHERE identity=%s",$candidateIdentity))===1);
$ck((int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM $table WHERE identity=%s",$candidateIdentity))===0);
echo "Archived candidate reader valid, digest, identity, amount and absence PASS\n";

$second=$changed;$second['rows'][0]['external_id']='98';$second['rows'][0]['sku']='00098';$second['rows'][0]['title']='Candidato nuevo';$second['rows'][0]['category']='Hogar';$second['rows'][0]['warehouse']='Norte';$second['rows'][0]['display_price']='2.000';$second['rows'][0]['suggested_price']='20.000';$second['rows'][0]['display_stock']='15';
$ck($panel::persist($decode($second),1)['inserted']===1);
$rows=$panel::browse(['bk_sort'=>'price_low']);$ck(count($rows)===2 && (int)$rows[0]['price']===2000 && (int)$rows[1]['price']===8000);
$ck((int)$rows[1]['price_delta']===1000 && (int)$rows[1]['stock_delta']===0 && $rows[0]['price_delta']===null);
$ck(count($panel::browse(['bk_q'=>'025216']))===1);
$ck(count($panel::browse(['bk_q'=>'%']))===0);
$ck(count($panel::browse(['bk_category'=>'Hogar','bk_warehouse'=>'Norte','bk_stock'=>'positive']))===1);
$ck(count($panel::browse(['bk_stock'=>'zero']))===1);
$ck(count($panel::browse(['bk_stock'=>'unknown']))===0);
$ck(count($panel::browse([],2))===0);
$ck((int)$panel::browse(['bk_sort'=>'spread'])[0]['spread']===18000);
$ck((int)$panel::browse(['bk_sort'=>'price_change'])[0]['price_delta']===1000);
$third=$changed;$third['captured_at']=gmdate('Y-m-d\TH:i:s',$now+2).'.000Z';$third['rows'][0]['title']='Nombre actualizado';$third['rows'][0]['display_price']='';$third['rows'][0]['display_stock']='—';
$ck($panel::persist($decode($third),1)['inserted']===1);
$ck(count($panel::browse(['bk_q'=>'Producto á']))===0);
$unknown=$panel::browse(['bk_stock'=>'unknown']);$ck(count($unknown)===1 && $unknown[0]['price']===null && $unknown[0]['stock_delta']===null);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Visible catalog filters, latest-only search, sort, null and deltas PASS\n";

$observed=\Bakata\Core\Intelligence\FunnelPanel::class;
$rows=$panel::observedPage();
$ck(count($rows)===2);
foreach($rows as $row) {
    $c=$observed::observedCandidate($row,$now+3);
    $ck($c['mode']==='observed-visible' && $c['commercial_authorized']===false && $c['currency']===null && $c['acquisition_cost_minor']===null);
    $ck($c['payload_sha256']===hash('sha256',$row['payload']));
    $ck($c['status']===($c['external_id']==='98'?'review':'blocked'));
    $ck(in_array('market-evidence-missing',$c['flags'],true) && in_array('shipping-cost-unknown',$c['flags'],true));
    $ck(in_array('acquisition-cost-unknown',$c['flags'],true));
    $evidenced=$observed::observedCandidate($row,$now+3,true,true,true);
    $ck(!in_array('market-evidence-missing',$evidenced['flags'],true) && !in_array('shipping-cost-unknown',$evidenced['flags'],true)
        && !in_array('acquisition-cost-unknown',$evidenced['flags'],true));
    $costed=$observed::observedCandidate($row,$now+3,false,false,true);
    $ck(!in_array('acquisition-cost-unknown',$costed['flags'],true) && in_array('market-evidence-missing',$costed['flags'],true));
    $stale=$observed::observedCandidate($row,$now+86410);
    $ck($stale['status']==='blocked' && in_array('stale-observation',$stale['flags'],true));
    $future=$observed::observedCandidate($row,$now-60);
    $ck($future['status']==='blocked' && in_array('future-observation',$future['flags'],true));
}
$ck(count($panel::observedPage(2))===0);
$overview=$panel::observedOverview($now+3);
$ck($overview['products']===2 && $overview['review']===1 && $overview['retained']===1);
$ck($overview['reasons']===['stale'=>0,'future'=>0,'stock_zero'=>0,'stock_unknown'=>1,'price_missing'=>1]);
$ck($overview['review']===$panel::observedSearch(['bk_status'=>'review'],1,$now+3)['total']);
$ck($overview['retained']===$panel::observedSearch(['bk_status'=>'blocked'],1,$now+3)['total']);
foreach ([$now+3,$now+86410,$now-60] as $clock) {
    $reasonOverview=$panel::observedOverview($clock);
    foreach ($reasonOverview['reasons'] as $reason=>$count) {
        $ck($panel::observedSearch(['bk_status'=>'blocked','bk_reason'=>$reason],1,$clock)['total']===$count);
    }
}
$ck($panel::retentionReason('stock_unknown')==='stock_unknown');
$ck($panel::retentionReason(['stock_zero'])==='');
$ck($panel::retentionReason('price IS NULL OR 1=1')==='');
$ck($panel::observedSearch(['bk_reason'=>'unknown'],1,$now+3)['total']===$overview['products']);
$ck($panel::observedOverview($now+86410)['reasons']['stale']===2);
$ck($panel::observedOverview($now-60)['reasons']['future']===2);
echo "Observed funnel evidence separation and blockers PASS\n";

$market=\Bakata\Core\Intelligence\ObservedMarketEvidence::class;
$current=$panel::observedPage()[0];
$latest=$panel::observedLatest($current['identity']);
$ck($latest!==null && $latest['observed_at']===$current['observed_at']);
$in=['source'=>'Tienda ejemplo','title'=>'Anuncio comparable','url'=>'https://shop.example.com/producto','price'=>'39900','availability'=>'unknown','notes'=>'Variante no confirmada'];
$ck($market::record($latest['identity'],$latest['observed_at'],$latest['digest'],$in,1)==='saved');
$ck($market::record($latest['identity'],$latest['observed_at'],$latest['digest'],$in,1)==='replay');
$items=$market::entries($latest['identity']);$ck(count($items)===1);
$ev=json_decode($items[0]['payload'],true);
$ck($ev['price_cop']===39900 && $ev['equivalence']==='unreviewed' && $ev['provenance']==='operator-entered');
foreach(['http://shop.example.com/a','https://shop.example.com/a?token=x','https://user:pass@shop.example.com/a','https://127.0.0.1/a'] as $url) {
 $bad=$in;$bad['url']=$url;
 try {$market::normalize($bad);throw new RuntimeException('Unsafe URL accepted');} catch(InvalidArgumentException) {}
}
try {$market::record($latest['identity'],$latest['observed_at'],str_repeat('0',64),$in,1);throw new RuntimeException('Digest mismatch accepted');} catch(InvalidArgumentException) {}
$ck(count($market::entries($latest['identity']))===1);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Observed market evidence save, replay, URL and binding PASS\n";

$extra=$data;$extra['rows']=[];
for($i=200;$i<223;$i++){
 $r=$data['rows'][0];$r['external_id']=(string)$i;$r['sku']='S-'.$i;$r['title']='Prueba paginada '.$i;$r['category']='Cocina';$r['warehouse']='Sur';$r['display_stock']=$i===200?'0':'10';$extra['rows'][]=$r;
}
$ck($panel::persist($decode($extra),1)['inserted']===23);
$p1=$panel::observedSearch([],1,$now+3);$p2=$panel::observedSearch([],2,$now+3);
$ck($p1['total']===25 && $p1['pages']===2 && count($p1['rows'])===20 && count($p2['rows'])===5);
$ck(!array_intersect(array_column($p1['rows'],'identity'),array_column($p2['rows'],'identity')));
$ck($panel::observedSearch([],999,$now+3)['page']===2);
$ck($panel::observedSearch(['bk_q'=>'S-222'],1,$now+3)['total']===1);
$ck($panel::observedSearch(['bk_q'=>'%'],1,$now+3)['total']===0);
$ck($panel::observedSearch(['bk_status'=>'review'],1,$now+3)['total']===23);
$ck($panel::observedSearch(['bk_status'=>'blocked'],1,$now+3)['total']===2);
$ck($panel::observedSearch(['bk_stock'=>'unknown'],1,$now+3)['total']===1);
$ck($panel::observedSearch(['bk_stock'=>'zero'],1,$now+3)['total']===1);
$ck($panel::observedSearch(['bk_status'=>'review','bk_category'=>'Cocina','bk_warehouse'=>'Sur','bk_stock'=>'positive'],1,$now+3)['total']===22);
$ck($panel::observedSearch(['bk_status'=>'review'],1,$now+86410)['total']===0);
$ck($panel::observedSearch(['bk_status'=>'blocked'],1,$now-60)['total']===25);
$ck((int)$panel::observedSearch(['bk_sort'=>'stock_low'],1,$now+3)['rows'][0]['stock']===0);
$ck(count($market::entries($latest['identity']))===1);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Observed funnel global search, filters, status and pagination PASS\n";

$request=\Bakata\Core\Intelligence\ObservedResearchRequest::class;
$eligible=$panel::observedSearch(['bk_q'=>'00098'],1,$now+3)['rows'][0];
$target=$panel::observedLatest($eligible['identity']);
$ck($request::current($target['identity'],$target['observed_at'],$target['digest'])===null);
$ck($request::request($target['identity'],$target['observed_at'],$target['digest'],1,$now+3)==='saved');
$ck($request::request($target['identity'],$target['observed_at'],$target['digest'],1,$now+4)==='replay');
$intent=$request::current($target['identity'],$target['observed_at'],$target['digest']);
$ck($intent['state']==='pending_integration' && (int)$intent['requested_at']===$now+3);
foreach([$now-60,$now+86410] as $badNow){
 try {$request::request($target['identity'],$target['observed_at'],$target['digest'],1,$badNow);throw new RuntimeException('Invalid time accepted');} catch(InvalidArgumentException) {}
}
try {$request::request($target['identity'],$target['observed_at'],str_repeat('0',64),1,$now+3);throw new RuntimeException('Digest mismatch accepted');} catch(InvalidArgumentException) {}
$held=$panel::observedSearch(['bk_stock'=>'zero'],1,$now+3)['rows'][0];
$held=$panel::observedLatest($held['identity']);
try {$request::request($held['identity'],$held['observed_at'],$held['digest'],1,$now+3);throw new RuntimeException('Held candidate accepted');} catch(InvalidArgumentException) {}
$updated=$second;$updated['captured_at']=gmdate('Y-m-d\TH:i:s',$now+4).'.000Z';
$ck($panel::persist($decode($updated),1)['inserted']===1);
try {$request::request($target['identity'],$target['observed_at'],$target['digest'],1,$now+5);throw new RuntimeException('Stale observation accepted');} catch(InvalidArgumentException) {}
$new=$panel::observedLatest($target['identity']);
$ck($request::current($new['identity'],$new['observed_at'],$new['digest'])===null);
$ck(count($market::entries($latest['identity']))===1);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Research intent save, replay, stale/digest/held rejection and no commercial writes PASS\n";

$ck($request::snapshot($target['identity'],$now+5)===null);
$ck($request::request($new['identity'],$new['observed_at'],$new['digest'],1,$now+5)==='saved');
$snapshot=$request::snapshot($new['identity'],$now+5);
$ck($snapshot!==null && $snapshot['schema']==='bakata-local-research-snapshot-v1' && $snapshot['commercial_authorized']===false && $snapshot['dispatch_authorized']===false);
$ck($snapshot['observation_digest']===hash('sha256',$snapshot['payload']) && $snapshot['requested_at']===$now+5);
$ck(!isset($snapshot['operator_id']));
$ck($request::snapshot($new['identity'],$now+86410)===null);
echo "Local research snapshot latest-only and no dispatch PASS\n";

$attempt=\Bakata\Core\Intelligence\ObservedResearchAttempt::class;
$claim=$attempt::claim($new['identity'],$snapshot['request_id'],$now+5);
$ck($claim['snapshot']===$snapshot && $attempt::current($snapshot['request_id'])['state']==='reserved');
try {$attempt::claim($new['identity'],$snapshot['request_id'],$now+5);throw new RuntimeException('Duplicate claim');} catch(InvalidArgumentException) {}
try {$attempt::finish($snapshot['request_id'],str_repeat('0',64),'completed',3,1,$now+6);throw new LogicException('Wrong attempt');} catch(RuntimeException) {}
$ck($attempt::current($snapshot['request_id'])['state']==='reserved');
$attempt::finish($snapshot['request_id'],$claim['attempt_id'],'completed',3,1,$now+6);
$done=$attempt::current($snapshot['request_id']);
$ck($done['state']==='completed' && (int)$done['returned_count']===3 && (int)$done['reference_count']===1);
try {$attempt::claim($new['identity'],$snapshot['request_id'],$now+7);throw new RuntimeException('Replay');} catch(InvalidArgumentException) {}
$more=$panel::observedSearch(['bk_q'=>'Prueba paginada','bk_status'=>'review'],1,$now+7)['rows'];
foreach(array_slice($more,0,3) as $i=>$row){
 $row=$panel::observedLatest($row['identity']);
 $ck($request::request($row['identity'],$row['observed_at'],$row['digest'],1,$now+7)==='saved');
 $p=$request::snapshot($row['identity'],$now+7);
 if($i===2){
  try {$attempt::claim($row['identity'],$p['request_id'],$now+7);throw new RuntimeException('Budget exceeded');} catch(InvalidArgumentException) {}
 }else{
  $c=$attempt::claim($row['identity'],$p['request_id'],$now+7);
  $attempt::finish($p['request_id'],$c['attempt_id'],'uncertain',null,null,$now+8);
  $ck($attempt::current($p['request_id'])['state']==='uncertain');
 }
}
$ck(count($market::entries($latest['identity']))===1);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Discovery pilot claim, terminal states and lifetime quota PASS\n";

$ck($market::groundingReferences($new['identity'],$snapshot['request_id'],$now+7)===[]);
$ref=$in;$ref['title']='Comparable vigente';
$ck($market::record($new['identity'],$new['observed_at'],$new['digest'],$ref,1)==='saved');
$g=$market::groundingReferences($new['identity'],$snapshot['request_id'],$now+7);
$ck(count($g)===1 && $g[0]===['observed_at'=>$new['observed_at'],'observation_digest'=>$new['digest'],'title'=>'Comparable vigente','provenance'=>'operator-entered']);
try {$market::groundingReferences($new['identity'],str_repeat('0',64),$now+7);throw new RuntimeException('Wrong request accepted');} catch(InvalidArgumentException) {}
try {$market::groundingReferences($new['identity'],$snapshot['request_id'],$now+86410);throw new RuntimeException('Stale request accepted');} catch(InvalidArgumentException) {}
echo "Grounded reference projection current-only and minimal PASS\n";

/* Dossier summary: exact observation binding, no synthetic profitability and escaped text. */
$entries=$market::entries($new['identity']);
$ck($market::referenceSummary($new,$entries)===['current'=>1,'historical'=>0]);
$older=$entries[0];$older['observation_digest']=str_repeat('0',64);
$ck($market::referenceSummary($new,[$entries[0],$older])===['current'=>1,'historical'=>1]);
$c=$observed::observedCandidate($new,$now+7);
$c['title']='<script>hostile</script>';
$markup=$market::productOverview($new,$c,[$entries[0],$older]);
$ck(!str_contains($markup,'<script>') && str_contains($markup,'&lt;script&gt;'));
$ck(str_contains($markup,'Sin autorización comercial') && str_contains($markup,'Sin verificar'));
$ck(str_contains($markup,'Moneda sin verificar') && str_contains($markup,'Historial del producto'));
$ck(str_contains($markup,'#bk-product-research') && str_contains($markup,'#bk-product-references'));
$ck($market::referenceSummary($new,[])===['current'=>0,'historical'=>0]);
$q=$market::referenceQuality($new,[$entries[0],$older]);
$ck($q===['current'=>1,'historical'=>1,'listings'=>1,'hosts'=>1,'price_reported'=>1,'availability_reported'=>0,'conflicting'=>0]);
$duplicate=$entries[0];$v=json_decode($duplicate['payload'],true,12,JSON_THROW_ON_ERROR);
$v['notes']='Otra nota para el mismo anuncio';$duplicate['payload']=json_encode($v,JSON_THROW_ON_ERROR);
$ck($market::referenceQuality($new,[$entries[0],$duplicate])['listings']===1);
$v['price_cop']=49900;$v['availability']='available';$duplicate['payload']=json_encode($v,JSON_THROW_ON_ERROR);
$q=$market::referenceQuality($new,[$entries[0],$duplicate]);
$ck($q['current']===2 && $q['listings']===1 && $q['price_reported']===0 && $q['availability_reported']===1 && $q['conflicting']===1);
$another=$duplicate;$v['url']='https://shop.example.com/otro';$another['payload']=json_encode($v,JSON_THROW_ON_ERROR);
$q=$market::referenceQuality($new,[$entries[0],$duplicate,$another,$older]);
$ck($q['listings']===2 && $q['hosts']===1 && $q['price_reported']===1 && $q['historical']===1);
$v['url']='https://market.example.com/otro';$another['payload']=json_encode($v,JSON_THROW_ON_ERROR);
$ck($market::referenceQuality($new,[$entries[0],$another])['hosts']===2);
$ck($market::referenceQuality($new,[])===['current'=>0,'historical'=>0,'listings'=>0,'hosts'=>0,'price_reported'=>0,'availability_reported'=>0,'conflicting'=>0]);
$v['equivalence']='confirmed';$another['payload']=json_encode($v,JSON_THROW_ON_ERROR);
try {$market::referenceQuality($new,[$another]);throw new LogicException('Unverified provenance accepted');} catch(RuntimeException) {}
$ck(str_contains($market::productOverview($new,$c,[$another]),'Calidad de evidencia no disponible'));
$ck(str_contains($markup,'#bk-product-reference-quality') && str_contains($markup,'Equivalencia, demanda y cobertura de mercado siguen sin verificar'));
$context=$request::dossierContext($new);
$ck($context['available']===true && $context['request']['request_id']===$snapshot['request_id'] && $context['attempt']['state']==='completed');
$progress=$market::dossierProgress($new,$c,$entries,$context);
$ck(count($progress)===6 && $progress[0]['value']==='Por investigar' && $progress[1]['value']==='Búsqueda finalizada · por revisar');
$ck($progress[2]['value']==='Referencias manuales por validar' && $progress[3]['value']==='Sin evaluación vinculada' && $progress[4]['value']==='Sin autorización comercial' && $progress[5]['value']==='Sin resultados vinculados');
$ck($market::dossierProgress($new,$c,[$older],$context)[2]['value']==='Sin comparables actuales');
$ck($market::dossierProgress($new,$c,$entries,['available'=>false])[1]['value']==='Estado no disponible');
$ck($market::dossierProgress($new,$c,$entries,['available'=>true,'request'=>$context['request'],'attempt'=>['state'=>'uncertain']])[1]['value']==='Resultado incierto');
$ck($market::dossierProgress($new,$c,$entries,['available'=>true,'request'=>$context['request'],'attempt'=>['state'=>'reserved']])[1]['value']==='Intento reservado · sin confirmar');
$ck($market::dossierProgress($new,$c,$entries,['available'=>true,'request'=>$context['request'],'attempt'=>null])[1]['value']==='Solicitud registrada · no enviada');
$ck($market::dossierProgress($new,$c,[$another],$context)[2]['value']==='Evidencia no disponible');
$badCandidate=$c;$badCandidate['payload_sha256']=str_repeat('0',64);
try {$market::dossierProgress($new,$badCandidate,$entries,$context);throw new LogicException('Wrong observation accepted');} catch(InvalidArgumentException) {}
$progressMarkup=$market::productOverview($new,$c,$entries,$context);
$ck(str_contains($progressMarkup,'id="bk-product-progress"') && str_contains($progressMarkup,'Búsqueda finalizada · por revisar'));
$ck(str_contains($progressMarkup,'no se enlazan por nombre o SKU'));
echo "Observed product dossier presentation and evidence binding PASS\n";

/* Bounded current-observation research states; old requests are not carried forward. */
$batch=$request::pageRequests([$observed::observedCandidate($new,$now+7)]);
$ck(count($batch)===1 && $batch[$new['identity']]['request_id']===$snapshot['request_id']);
$batchAttempts=$attempt::pageAttempts(array_column($batch,'request_id'));
$ck($batchAttempts[$snapshot['request_id']]['state']==='completed');
$ck($observed::researchPresentation($batch[$new['identity']],$batchAttempts[$snapshot['request_id']])['label']==='Búsqueda finalizada · por revisar');
$ck($observed::researchPresentation(null,null)['label']==='Sin solicitud');
$ck($observed::researchPresentation(null,null,false)['label']==='Estado no disponible');
$ck($observed::researchPresentation($batch[$new['identity']],['state'=>'reserved'])['tone']==='warning');
$ck($observed::researchPresentation($batch[$new['identity']],['state'=>'uncertain'])['tone']==='error');
$ck($request::pageRequests([])===[] && $attempt::pageAttempts([])===[]);
$beforeOverview=$panel::observedOverview($now+7);
$ck($beforeOverview['research']!==null && $beforeOverview['research']['completed']===1);
$ck($beforeOverview['research']['manual']>=1);
$notRequested=$second;$notRequested['captured_at']=gmdate('Y-m-d\TH:i:s',$now+8).'.000Z';
$ck($panel::persist($decode($notRequested),1)['inserted']===1);
$next=$panel::observedLatest($new['identity']);
$ck($request::pageRequests([$observed::observedCandidate($next,$now+9)])===[]);
$afterOverview=$panel::observedOverview($now+9);
$ck($afterOverview['research']['completed']===0);
$ck($afterOverview['research']['requested']===$beforeOverview['research']['requested']-1);
$ck($afterOverview['research']['manual']===$beforeOverview['research']['manual']-1);
$nextContext=$request::dossierContext($next);
$ck($nextContext===['available'=>true,'request'=>null,'attempt'=>null]);
$nextProgress=$market::dossierProgress($next,$observed::observedCandidate($next,$now+9),$market::entries($next['identity']),$nextContext);
$ck($nextProgress[1]['value']==='Sin solicitud' && $nextProgress[2]['value']==='Sin comparables actuales');
$ck($nextProgress[3]['value']==='Sin evaluación vinculada');


try {$request::pageRequests(array_fill(0,21,$observed::observedCandidate($next,$now+9)));throw new LogicException('Unbounded request batch');} catch(InvalidArgumentException) {}
try {$attempt::pageAttempts(array_fill(0,21,$snapshot['request_id']));throw new LogicException('Unbounded attempt batch');} catch(InvalidArgumentException) {}
$bad=$next;$bad['digest']=str_repeat('0',64);
try {$observed::observedCandidate($bad,$now+9);throw new LogicException('Bad digest accepted');} catch(RuntimeException) {}
echo "Observed funnel batch research states and stale request separation PASS\n";

/* Local bulk registration: exact binding, partial rejection, replay and whole-selection validation. */
$token=static fn(array $r):string=>$r['identity'].'|'.$r['observed_at'].'|'.$r['digest'];
$bulkRows=$panel::observedSearch(['bk_q'=>'Prueba paginada','bk_status'=>'review'],1,$now+9)['rows'];
$bulkRows=array_values(array_filter($bulkRows,static fn(array $row):bool=>$request::current($row['identity'],$row['observed_at'],$row['digest'])===null));
$ck(count($bulkRows)>=3);
$bulkTokens=[$token($bulkRows[0]),$token($bulkRows[1])];
$ck($request::current($bulkRows[0]['identity'],$bulkRows[0]['observed_at'],$bulkRows[0]['digest'])===null);
foreach ( [[],[$bulkTokens[0],$bulkTokens[0]],array_fill(0,21,$bulkTokens[0]),[$bulkTokens[0],'bad'],['key'=>$bulkTokens[0]]] as $invalidSelection) {
    try {$request::requestBatch($invalidSelection,1,static fn():int=>$now+9);throw new LogicException('Invalid batch accepted');} catch(InvalidArgumentException) {}
}
$ck($request::current($bulkRows[0]['identity'],$bulkRows[0]['observed_at'],$bulkRows[0]['digest'])===null);
$badToken=$bulkRows[2];$badToken['digest']=str_repeat('0',64);
$selection=[$bulkTokens[0],$token($held),$token($badToken),$bulkTokens[1]];
$ck($request::requestBatch($selection,1,static fn():int=>$now+9)===['saved'=>2,'replay'=>0,'invalid'=>2,'unconfirmed'=>0,'not_attempted'=>0]);
$ck($request::requestBatch($selection,1,static fn():int=>$now+10)===['saved'=>0,'replay'=>2,'invalid'=>2,'unconfirmed'=>0,'not_attempted'=>0]);
$ck($request::requestBatch($bulkTokens,1,static function():int {throw new RuntimeException('Unconfirmed fixture');})===['saved'=>0,'replay'=>0,'invalid'=>0,'unconfirmed'=>1,'not_attempted'=>1]);
$ck($request::requestBatch([$token($new)],1,static fn():int=>$now+9)['invalid']===1);
foreach (array_slice($bulkRows,0,2) as $row) {
    $intent=$request::current($row['identity'],$row['observed_at'],$row['digest']);
    $ck($intent['state']==='pending_integration'&&$attempt::current($intent['request_id'])===null);
}
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Local bounded research batch and replay PASS\n";

/* Advisory pilot inventory must not reserve or invoke, even with pending work. */
wp_set_current_user(0);
try {$request::pilotPlan(1,$now+10);throw new LogicException('Unauthorized plan accepted');} catch(RuntimeException) {}
wp_set_current_user(1);
$quota=$attempt::pilotQuota();
$ck($quota===['lifetime_limit'=>3,'used'=>3,'remaining'=>0,'states'=>['reserved'=>0,'completed'=>1,'uncertain'=>2]]);
$allPending=[];$scanned=0;
for ($page=1;$page<=2;$page++) {
    $plan=$request::pilotPlan($page,$now+10);
    $ck($plan['schema']==='bakata-observed-pilot-plan-v1' && $plan['page']===$page && $plan['scanned']<=20);
    $ck(array_sum($plan['counts'])===$plan['scanned']&&$plan['quota']===$quota);
    $ck(!$plan['provider_called']&&!$plan['dispatch_authorized']&&!$plan['commercial_authorized']&&!$plan['spend_authorized']);
    foreach ($plan['pending'] as $item) {
        $ck(!isset($item['payload'])&&!isset($item['operator_id'])&&$attempt::current($item['request_id'])===null);
        $ck($request::snapshot($item['identity'],$now+10)['request_id']===$item['request_id']);
        $allPending[]=$item['identity'];
    }
    $scanned+=$plan['scanned'];
}
$ck($scanned===23 && count($allPending)===3 && count(array_unique($allPending))===3);
$ck(!in_array($new['identity'],$allPending,true));
$ck($request::pilotPlan(1,$now+86410)['pending']===[]);
$ck($attempt::pilotQuota()===$quota);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Read-only pilot plan and exhausted quota PASS\n";

/* Read-only fixture market return: a dedicated domain/key, never a production import. */
require_once WP_PLUGIN_DIR.'/bakata-core/src/Intelligence/ObservedMarketReturn.php';
$return=\Bakata\Core\Intelligence\ObservedMarketReturn::class;
$packet=$request::snapshot($bulkRows[0]['identity'],$now+10);
$binding=array_intersect_key($packet,array_flip(['identity','request_id','observed_at','observation_digest','requested_at']));
$key=str_repeat('k',32);
$body=['schema'=>'bakata-fixture-market-return-v1','batch_id'=>str_repeat('b',64),'binding'=>$binding,
    'closed_at'=>$now+10,'issued_at'=>$now+10,'fixture_only'=>true,'transport_verified'=>false,'coverage_verified'=>false,
    'commercial_authorized'=>false,'dispatch_authorized'=>false,'spend_authorized'=>false,'persistence_authorized'=>false,
    'slots'=>[['source'=>'easy','state'=>'ok','journal_receipt_sha256'=>str_repeat('a',64),'response_sha256'=>str_repeat('c',64),
        'returned'=>1,'references'=>[['external_id'=>'fixture-1','title'=>'Termo acero <script>fixture</script>','url'=>'https://www.easy.com.co/termo/p',
            'price_minor'=>3990000,'currency'=>'COP','available'=>true,'equivalence'=>'unreviewed']]]]];
$sign=static function(array $value,string $domain="bakata-fixture-market-return-v1\0") use ($key):string {
    $raw=json_encode($value,JSON_THROW_ON_ERROR);
    return json_encode(['payload'=>$raw,'mac'=>hash_hmac('sha256',$domain.$raw,$key)],JSON_THROW_ON_ERROR);
};
$rejectMarket=static function(callable $fn):void {
    try {$fn();} catch(InvalidArgumentException) {return;}
    throw new LogicException('Invalid market return accepted');
};
$envelope=$sign($body);
wp_set_current_user(0);
$rejectMarket(static fn()=>$return::verify($envelope,$key,$now+10));
wp_set_current_user(1);
$verified=$return::verify($envelope,$key,$now+10);
$ck($verified['binding']===$binding&&$verified['slots'][0]['references'][0]['price_minor']===3990000);
$ck(!$verified['persistence_authorized']&&!$verified['commercial_authorized']);
$ck($verified===$return::verify($envelope,$key,$now+10));
$rejectMarket(static fn()=>$return::verify($envelope,str_repeat('x',32),$now+10));
$rejectMarket(static fn()=>$return::verify($sign($body,"bakata-cost-return-v1\0"),$key,$now+10));
$rejectMarket(static fn()=>$return::verify($envelope,$key,$now+71));
foreach (['fixture_only'=>false,'commercial_authorized'=>true,'persistence_authorized'=>true] as $field=>$value) {
    $bad=$body;$bad[$field]=$value;
    $rejectMarket(static fn()=>$return::verify($sign($bad),$key,$now+10));
}
$bad=$body;$bad['binding']['observation_digest']=str_repeat('0',64);
$rejectMarket(static fn()=>$return::verify($sign($bad),$key,$now+10));
$bad=$body;$bad['slots'][0]['references'][0]['url']='https://example.com/product';
$rejectMarket(static fn()=>$return::verify($sign($bad),$key,$now+10));
$bad=$body;$bad['slots'][0]['state']='unconfirmed';
$rejectMarket(static fn()=>$return::verify($sign($bad),$key,$now+10));
$ck($attempt::pilotQuota()===$quota);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Authenticated fixture market return read-only verification PASS\n";

/* Isolated fixture receipt: no write to the real market evidence ledger. */
require_once WP_PLUGIN_DIR.'/bakata-core/src/Intelligence/ObservedMarketFixtureReceipt.php';
$receipt=\Bakata\Core\Intelligence\ObservedMarketFixtureReceipt::class;
$rt=$wpdb->prefix.'bakata_fixture_market_receipt';
$ck($receipt::inspect($binding['request_id'],$now+10)===null);
$rejectMarket(static fn()=>$receipt::accept($envelope,str_repeat('x',32),$now+10));
$ck($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($rt)))===null);
wp_set_current_user(0);
$rejectMarket(static fn()=>$receipt::accept($envelope,$key,$now+10));
$rejectMarket(static fn()=>$receipt::inspect($binding['request_id'],$now+10));
wp_set_current_user(1);
$ck($receipt::accept($envelope,$key,$now+10)==='saved');
$record=$receipt::inspect($binding['request_id'],$now+10);
$ck($record['state']==='current-fixture'&&$record['fixture_only']&&!$record['commercial_authorized']);
$ck($record['evidence']['slots'][0]['references'][0]['price_minor']===3990000);
$ck($receipt::accept($envelope,$key,$now+10)==='replay');
$again=$body;$again['issued_at']=$now+11;
$ck($receipt::accept($sign($again),$key,$now+11)==='replay');
$ck($receipt::inspect($binding['request_id'],$now+11)===$record);
$bad=$again;$bad['slots'][0]['references'][0]['price_minor']=4000000;
$rejectMarket(static fn()=>$receipt::accept($sign($bad),$key,$now+11));
$bad=$again;$bad['batch_id']=str_repeat('d',64);
$rejectMarket(static fn()=>$receipt::accept($sign($bad),$key,$now+11));
$rejectMarket(static fn()=>$receipt::accept($envelope,$key,$now+71));
$ck($receipt::inspect($binding['request_id'],$now+86410)['state']==='historical-fixture');
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $rt")===1);
$wpdb->query($wpdb->prepare("UPDATE $rt SET payload_sha256=%s WHERE request_id=%s",str_repeat('0',64),$binding['request_id']));
try {$receipt::inspect($binding['request_id'],$now+11);throw new LogicException('Corrupt fixture accepted');} catch(RuntimeException) {}
$wpdb->query($wpdb->prepare("UPDATE $rt SET payload_sha256=%s WHERE request_id=%s",$record['payload_sha256'],$binding['request_id']));
$ck($receipt::inspect($binding['request_id'],$now+11)===$record);
$ck($attempt::pilotQuota()===$quota);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Durable isolated fixture market receipt and reissued replay PASS\n";

/* Actual receipt presentation, never loaded from a production dossier. */
$evidence=\Bakata\Core\Intelligence\ObservedMarketEvidence::class;
$preview=$receipt::preview($binding['request_id'],$now+11);
$ck(str_contains($preview,'SOLO PRUEBAS · NO ES EVIDENCIA COMERCIAL'));
$ck(str_contains($preview,'39.900,00 COP')&&str_contains($preview,'Disponible (declarada)'));
$ck(str_contains($preview,'Termo acero &lt;script&gt;fixture&lt;/script&gt;')&&!str_contains($preview,'<script>'));
$ck(str_contains($preview,'Sin confirmar')&&!str_contains($preview,'href='));
$ck(str_contains($preview,'Vinculada a la observación actual de prueba.'));
$historical=$receipt::preview($binding['request_id'],$now+86410);
$ck(str_contains($historical,'Histórica · no corresponde a la observación vigente de prueba.'));
$normal=$evidence::automatedMarketMarkup();
$ck(str_contains($normal,'Integración operativa no habilitada')&&!str_contains($normal,'39.900,00 COP')&&!str_contains($normal,'fixture'));
wp_set_current_user(0);
$rejectMarket(static fn()=>$receipt::preview($binding['request_id'],$now+11));
$rejectMarket(static fn()=>$evidence::automatedMarketMarkup($record));
wp_set_current_user(1);
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $rt")===1);
$ck($attempt::pilotQuota()===$quota);
echo "Isolated dossier receipt presentation and production fence PASS\n";

/* D9 plane barrier (P4) + latest capacity gate (P5) on real MariaDB.
 * Appended last: earlier sections assert exact table counts. v1/v2 rows here
 * use the shared bakata.store identity namespace of session vs host census. */
$d9Row=static function(string $id,string $plane,string $supplier='1'):array {
    $row=['external_id'=>$id,'sku'=>'S-'.$id,'title'=>'D9 fixture '.$id,'display_price'=>'1.000','suggested_price'=>'2.000','display_stock'=>'5','category'=>'Cocina','warehouse'=>'Sur','store'=>'bakata.store'];
    if($plane==='v2') $row['supplier_store_id']=$supplier;
    return $row;
};
$d9Decode=static function(string $id,string $at,string $plane,string $supplier='1') use ($d9Row,$decode) {
    return $decode(['schema'=>$plane==='v2'?'bakata-dropify-visible-v2':'bakata-dropify-visible-v1','captured_at'=>$at,'rows'=>[$d9Row($id,$plane,$supplier)]]);
};
$d9Expect=static function(callable $fn,string $message,string $label) use ($ck):void {
    try {$fn();} catch(InvalidArgumentException $e) {$ck($e->getMessage()===$message,$label);return;}
    throw new RuntimeException($label.': rejection missing');
};
$d9BaseDistinct=(int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table");
$d9At=static fn(int $offset):string=>gmdate('Y-m-d\TH:i:s',$now+$offset).'.000Z';
$ck($panel::persist($d9Decode('98201',$d9At(20),'v1'),1)===['inserted'=>1,'replayed'=>0],'D9 v1 seed');
$d9Expect(static fn()=>$panel::persist($d9Decode('98201',$d9At(21),'v2'),1),'D9-PLANE-MIX','D9 v1->v2 rejected on MariaDB');
$ck($panel::persist($d9Decode('98202',$d9At(20),'v2'),1)===['inserted'=>1,'replayed'=>0],'D9 v2 seed');
$d9Expect(static fn()=>$panel::persist($d9Decode('98202',$d9At(21),'v1'),1),'D9-PLANE-MIX','D9 v2->v1 rejected on MariaDB');
$mixedBatch=array_merge($d9Decode('98203',$d9At(21),'v1'),$d9Decode('98204',$d9At(21),'v2'));
$d9Expect(static fn()=>$panel::persist($mixedBatch,1),'D9-PLANE-MIX','D9 mixed batch rejected on MariaDB');
$d9Id=static fn(string $id):string=>hash('sha256',json_encode(['bakata.store',$id],JSON_THROW_ON_ERROR));
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table WHERE identity=".$wpdb->prepare('%s',$d9Id('98203')))===0,'D9 mixed batch wrote nothing for v1 identity');
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table WHERE identity=".$wpdb->prepare('%s',$d9Id('98204')))===0,'D9 mixed batch wrote nothing for v2 identity');
$ck($panel::observedLatest($d9Id('98201'))['observed_at']===$d9At(20),'D9 v1 latest not substituted');
$ck($panel::observedLatest($d9Id('98202'))['observed_at']===$d9At(20),'D9 v2 latest not substituted');
echo "D9 plane barrier on MariaDB (both directions, mixed batch) PASS\n";

/* Supplier-per-identity (SubQ option B): v2 supplier 91 fixes identity 98205;
 * the same identity with supplier 1 must reject with zero new rows (identity,
 * total observations and distinct latest all unchanged), and an exact replay
 * of supplier 91 stays idempotent. */
$d9TotalBefore=(int)$wpdb->get_var("SELECT COUNT(*) FROM $table");
$d9DistinctBefore=(int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table");
$ck($panel::persist($d9Decode('98205',$d9At(20),'v2','91'),1)===['inserted'=>1,'replayed'=>0],'D9 v2 supplier 91 seed');
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table WHERE identity=".$wpdb->prepare('%s',$d9Id('98205')))===1,'D9 supplier seed wrote one row');
$d9Expect(static fn()=>$panel::persist($d9Decode('98205',$d9At(21),'v2','1'),1),'D9-PLANE-MIX','D9 same identity 91->1 rejected on MariaDB');
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table WHERE identity=".$wpdb->prepare('%s',$d9Id('98205')))===1,'D9 91->1 wrote no new row for identity');
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table")===$d9TotalBefore+1,'D9 91->1 total observations unchanged');
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===$d9DistinctBefore+1,'D9 91->1 distinct latest unchanged');
$ck($panel::observedLatest($d9Id('98205'))['observed_at']===$d9At(20),'D9 91->1 latest not substituted');
$ck($panel::persist($d9Decode('98205',$d9At(20),'v2','91'),1)===['inserted'=>0,'replayed'=>1],'D9 same supplier 91 replay idempotent on MariaDB');
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table")===$d9TotalBefore+1,'D9 replay wrote no new observation');
echo "D9 supplier-per-identity barrier on MariaDB (91 seed, 91->1 rejection, replay) PASS\n";

/* P5: seed direct rows to 9999 distinct latest, then 2 new must reject whole
 * batch and 1 new must pass; replay at capacity inserts nothing. Direct
 * inserts only seed pre-existing latest identities; the gate itself is
 * exercised through persist below. */
$d9Distinct=(int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table");
$seedPayload=static function(string $id) use ($d9Row):array {
    $row=$d9Row($id,'v1');
    $row['display_price']=1000;$row['suggested_price']=2000;$row['display_stock']=5;
    return $row;
};
$seedIdentities=[];
for($i=0;$i<9999-$d9Distinct;$i++){
    $payload=json_encode($seedPayload((string)(990000+$i)),JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
    $seedIdentity=$d9Id((string)(990000+$i));
    $seedIdentities[]=$seedIdentity;
    $ck($wpdb->insert($table,['identity'=>$seedIdentity,'observed_at'=>$d9At(15),'digest'=>hash('sha256',$payload),'payload'=>$payload,'operator_id'=>1])===1,'P5 seed row');
}
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===9999,'P5 seeded to 9999 latest');
$twoNew=array_merge($d9Decode('98301',$d9At(22),'v1'),$d9Decode('98302',$d9At(22),'v1'));
$d9Expect(static fn()=>$panel::persist($twoNew,1),'CAPACITY-WP-LATEST','P5 9999 + 2 new rejected on MariaDB');
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===9999,'P5 rejection wrote nothing');
$ck($panel::persist($d9Decode('98301',$d9At(22),'v1'),1)===['inserted'=>1,'replayed'=>0],'P5 9999 + 1 new passes on MariaDB');
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===10000,'P5 now at 10000 latest');
$ck($panel::persist($d9Decode('98301',$d9At(22),'v1'),1)===['inserted'=>0,'replayed'=>1],'P5 replay at capacity is idempotent');
echo "P5 latest capacity gate on MariaDB PASS\n";

/* Fixture cleanup (disposable DB only): delete exactly the identities this
 * D9/P5 section inserted (98201, 98202, 98205, 98301 and the 990000+ seeds, one
 * row each) so later workflow steps see the pre-section table. Without
 * this, ~10k newest review rows starve the pilotPlan pages 1-2 scan in
 * the market-return export step, which then finds no pending snapshot. */
$d9CleanupIdentities=array_merge([$d9Id('98201'),$d9Id('98202'),$d9Id('98205'),$d9Id('98301')],$seedIdentities);
foreach(array_chunk($d9CleanupIdentities,1000) as $chunk){
    $placeholders=implode(',',array_fill(0,count($chunk),'%s'));
    $deleted=$wpdb->query($wpdb->prepare("DELETE FROM $table WHERE identity IN ($placeholders)",...$chunk));
    $ck($deleted===count($chunk),'D9/P5 fixture cleanup chunk');
}
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===$d9BaseDistinct,'D9/P5 cleanup restores pre-section latest count');
echo "D9/P5 fixture identities cleanup PASS\n";
