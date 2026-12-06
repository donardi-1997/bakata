<?php
declare(strict_types=1);
// Copy only into the isolated live image's MU directory. Never into storefront.
defined('ABSPATH') || exit;
if (!defined('WP_CLI') || !WP_CLI || !defined('BAKATA_RESEARCH_LIVE_PILOT') || BAKATA_RESEARCH_LIVE_PILOT!==true) {
    exit(1);
}
require_once '/opt/bakata/live-catalog-http-gate.php';
$GLOBALS['bakata_live_catalog_http_gate']=new BakataLiveCatalogHttpGate();
$GLOBALS['bakata_live_catalog_http_gate']->install();
