<?php
declare(strict_types=1);
// WP-CLI eval-file in the reviewed independent live image only.
// The MU loader installs the gate before this script. No secret on argv.
defined('ABSPATH') || exit;
if (!defined('WP_CLI') || !WP_CLI) { exit(1); }
try {
    if (count($args)!==4 || !preg_match('/\A[1-3]\z/D',$args[2]??'')
        || !is_string($args[0]) || !is_string($args[1]) || !is_string($args[3])) {
        throw new RuntimeException('Invalid pilot invocation.');
    }
    [$run,$store,$page,$attempt]=$args;
    $scope=['run'=>$run,'store'=>$store,'page'=>(int)$page,'until'=>BAKATA_DROPIFY_BATCH_UNTIL,'attempt'=>$attempt];
    $gate=$GLOBALS['bakata_live_catalog_http_gate']??null;
    if (!$gate instanceof BakataLiveCatalogHttpGate || !current_user_can('manage_options')
        || !class_exists('SQLite3') || !defined('BAKATA_RESEARCH_LIVE_PILOT') || BAKATA_RESEARCH_LIVE_PILOT!==true
        || !function_exists('bakata_catalog_batch_scope') || !bakata_catalog_batch_scope($run,$store,(int)$page)) {
        throw new RuntimeException('Live reader not ready.');
    }
    // This path is fixed, mounted read-only from the coordinator's authoritative
    // ledger by the reviewed launcher. Never accept a ledger supplied by input.
    $verify=static function(array $s): bool {
        $path='/run/bakata-pilot/ledger.sqlite';
        if (!is_file($path) || is_link($path)) return false;
        $db=new SQLite3($path,SQLITE3_OPEN_READONLY);
        $db->enableExceptions(true);
        try {
            $db->busyTimeout(1000);
            $db->exec('PRAGMA query_only=ON');
            if ($db->querySingle('PRAGMA application_id')!==0x424B4C50 || $db->querySingle('PRAGMA user_version')!==1) return false;
            $q=$db->prepare("SELECT p.run,p.store,p.until,p.last,p.state,p.next_page,r.attempt,r.reserved_at,r.state AS page_state FROM pilot p JOIN pages r ON r.page=p.next_page WHERE p.slot=1 AND r.page=:page");
            $q->bindValue(':page',$s['page'],SQLITE3_INTEGER);
            $rows=$q->execute();
            $r=$rows->fetchArray(SQLITE3_ASSOC);
            return is_array($r) && $rows->fetchArray(SQLITE3_ASSOC)===false
                && $r['run']===$s['run'] && $r['store']===$s['store'] && $r['until']===$s['until']
                && $r['last']===BAKATA_DROPIFY_BATCH_LAST && $r['next_page']===$s['page']
                && $r['state']==='reserved' && $r['page_state']==='reserved'
                && $r['attempt']===$s['attempt'] && is_int($r['reserved_at'])
                && $r['reserved_at']<=time() && time()-$r['reserved_at']<=45 && $s['until']>time();
        } finally { $db->close(); }
    };
    if (!$verify($scope)) throw new RuntimeException('Reservation denied.');
    // The provisioner must insert only the authorized credential into the
    // independent research database. Never mount or read the commercial DB.
    global $wpdb;
    $table=$wpdb->prefix.'dropi_tokens';
    if (!preg_match('/\A[A-Za-z0-9_]+\z/D',$table)) throw new RuntimeException('Invalid token table.');
    $rows=$wpdb->get_results("SELECT id,token FROM ".$table." LIMIT 2",ARRAY_A);
    if (!is_array($rows) || count($rows)!==1 || (string)$rows[0]['id']!==$store
        || !is_string($rows[0]['token']) || !preg_match('/\A[!-~]{1,1000}\z/D',$rows[0]['token'])) {
        throw new RuntimeException('Credential binding unavailable.');
    }
    $gate->arm($scope,$rows[0]['token'],$verify);
    unset($rows);
    $args=[$run,$store,$page];
    require '/opt/bakata/dropify-capture-page.php';
    if ($gate->admitted()!==1) throw new RuntimeException('No single admitted request.');
} catch (Throwable $e) {
    WP_CLI::error('Live catalog page blocked or uncertain; never retry automatically.');
}
