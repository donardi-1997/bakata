<?php
/** Read-only operator CLI for a single exact observation. */
if (!defined('WP_CLI') || !WP_CLI) throw new RuntimeException('CLI only');
if (get_current_user_id()<1 || !current_user_can(\Bakata\Core\Intelligence\AdminPanel::CAPABILITY)) {
    WP_CLI::error('Authorized Intelligence operator required.');
}
try {
    $raw=stream_get_contents(STDIN,1025);
    if (!is_string($raw)||strlen($raw)>1024) throw new InvalidArgumentException('Selection size');
    $binding=json_decode($raw,true,4,JSON_THROW_ON_ERROR);
    if (!is_array($binding)||count($binding)!==3
        || !is_string($binding['identity']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$binding['identity'])
        || !is_string($binding['observation_digest']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$binding['observation_digest'])
        || !is_string($binding['observed_at']??null)||!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$binding['observed_at']))
        throw new InvalidArgumentException('Selection');
    $id=$binding['identity'];$now=time();
    $catalog=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
    $funnel=\Bakata\Core\Intelligence\FunnelPanel::class;
    $research=\Bakata\Core\Intelligence\ObservedResearchRequest::class;
    $market=\Bakata\Core\Intelligence\ObservedMarketEvidence::class;
    $ledger=\Bakata\Core\Intelligence\ObservedCostReview::class;
    $row=$catalog::observedLatest($id);
    if (!$row||$row['observed_at']!==$binding['observed_at']||!hash_equals($row['digest'],$binding['observation_digest']))
        throw new InvalidArgumentException('Observation mismatch');
    $candidate=$funnel::observedCandidate($row,$now);
    $context=$research::dossierContext($row);
    if (!$context['available']) throw new RuntimeException('Research state unavailable');
    $quality=$market::referenceQuality($row,$market::entries($id));
    $reviewBinding=['observed_at'=>$row['observed_at'],'digest'=>$row['digest']];
    $cost=$ledger::current($id,$now,$reviewBinding);
    $missing=null;$unit=null;$campaign=null;
    if ($cost['review']!==null) {
        $missing=count(array_filter($cost['review']['inputs'],static fn(array $v):bool=>$v['value']===null));
        $unit=$ledger::currentResult($id,$reviewBinding,$cost['revision_id'],$now);
        $campaign=$ledger::currentCampaign($id,$reviewBinding,$cost['revision_id'],$now);
    }
    // Recheck current observation after reading dependent state. This is not a lease
    // or atomic cross-ledger snapshot; action-side checks remain mandatory.
    $latest=$catalog::observedLatest($id);
    if (!$latest||$latest['observed_at']!==$row['observed_at']||!hash_equals($row['digest'],$latest['digest']))
        throw new RuntimeException('Observation changed');
    echo json_encode([
        'schema'=>'bakata-observed-candidate-preflight-v1',
        'checked_at'=>gmdate('Y-m-d\TH:i:s\Z',$now),
        'binding'=>$binding,
        'catalog'=>['status'=>$candidate['status'],'flags'=>$candidate['flags']],
        'research'=>['request_registered'=>$context['request']!==null,'attempt_state'=>$context['attempt']['state']??null],
        'market'=>['quality'=>$quality,'equivalence_verified'=>false,'demand_verified'=>false],
        'economics'=>['review_status'=>$cost['status'],'missing_inputs'=>$missing,
            'unit_status'=>$unit['status']??null,'campaign_status'=>$campaign['campaign_status']??null],
        'provider_called'=>false,'dispatch_authorized'=>false,'commercial_authorized'=>false,'spend_authorized'=>false,
    ],JSON_THROW_ON_ERROR)."\n";
} catch (Throwable) {
    WP_CLI::error('Exact observed candidate readiness refused; inspect locally.');
}
