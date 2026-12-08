<?php
/** Private owner CLI, aggregate only; no provider, dispatch or mutation. */
if (!defined('WP_CLI') || !WP_CLI) throw new RuntimeException('CLI only');
if (!current_user_can(\Bakata\Core\Intelligence\AdminPanel::CAPABILITY)) {
    WP_CLI::error('Authorized Intelligence operator required.');
}
try {
    $catalog=\Bakata\Core\Intelligence\VisibleCatalogPanel::observedOverview(time());
    $status=$catalog===null?'catalog-not-initialized':($catalog['products']===0?'catalog-empty':
        ($catalog['review']===0?'no-current-candidates':'candidates-for-review'));
    echo json_encode([
        'schema'=>'bakata-observed-pilot-preflight-v1',
        'status'=>$status,
        'catalog'=>$catalog,
        'provider_called'=>false,
        'dispatch_authorized'=>false,
        'commercial_authorized'=>false,
        'spend_authorized'=>false,
    ],JSON_THROW_ON_ERROR)."\n";
} catch (Throwable) {
    WP_CLI::error('Observed catalog readiness unavailable; inspect locally.');
}
