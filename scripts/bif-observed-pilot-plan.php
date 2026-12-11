<?php
/** Private, read-only operator CLI: no reserve, provider, payload or dispatch. */
if (!defined('WP_CLI') || !WP_CLI) throw new RuntimeException('CLI only');
if (get_current_user_id()<1 || !current_user_can(\Bakata\Core\Intelligence\AdminPanel::CAPABILITY))
    WP_CLI::error('Authorized Intelligence operator required.');
try {
    $raw=stream_get_contents(STDIN,32);
    $page=is_string($raw)?trim($raw):'';
    if (!preg_match('/\A[1-9][0-9]{0,3}\z/D',$page)||(int)$page>5000) throw new InvalidArgumentException('Page');
    echo json_encode(\Bakata\Core\Intelligence\ObservedResearchRequest::pilotPlan((int)$page,time()),JSON_THROW_ON_ERROR)."\n";
} catch (Throwable) {
    WP_CLI::error('Observed pilot plan unavailable; inspect locally.');
}
