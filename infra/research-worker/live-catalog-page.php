<?php
declare(strict_types=1);
// WP-CLI eval-file in the reviewed independent live image only.
// The MU loader installs the gate before this script. No secret on argv.
defined('ABSPATH') || exit;
if (!defined('WP_CLI') || !WP_CLI) { exit(1); }
try {
    if (count($args)!==4 || !preg_match('/\A[1-9][0-9]{0,3}\z/D',$args[2]??'') || (int)$args[2]>2000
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
    $readReservation=static function(array $s): ?array {
        $path='/run/bakata-pilot/ledger.sqlite';
        if (!is_file($path) || is_link($path)) return null;
        $db=new SQLite3($path,SQLITE3_OPEN_READONLY);
        $db->enableExceptions(true);
        try {
            $db->busyTimeout(1000);
            $db->exec('PRAGMA query_only=ON');
            $version=$db->querySingle('PRAGMA user_version');
            if ($db->querySingle('PRAGMA application_id')!==0x424B4C50 || !in_array($version,[1,2],true)) return null;
            $first=$version===2?'p.first':'1';
            $q=$db->prepare("SELECT p.run,p.store,p.until,p.last,p.state,p.next_page,p.source_ref,r.attempt,r.reserved_at,r.state AS page_state,$first AS first FROM pilot p JOIN pages r ON r.page=p.next_page WHERE p.slot=1 AND r.page=:page");
            $q->bindValue(':page',$s['page'],SQLITE3_INTEGER);
            $rows=$q->execute();
            $r=$rows->fetchArray(SQLITE3_ASSOC);
            return (is_array($r) && $rows->fetchArray(SQLITE3_ASSOC)===false
                && $r['run']===$s['run'] && $r['store']===$s['store'] && $r['until']===$s['until']
                && $r['last']===BAKATA_DROPIFY_BATCH_LAST && $r['next_page']===$s['page']
                && $r['first']===BAKATA_DROPIFY_BATCH_FIRST
                && $r['first']>=1 && $r['last']<=2000 && $r['last']-$r['first']<10
                && $s['page']>=$r['first'] && $s['page']<=$r['last']
                && ($version===2 || ($r['first']===1 && $r['last']<=3))
                && $r['state']==='reserved' && $r['page_state']==='reserved'
                && $r['attempt']===$s['attempt'] && is_int($r['reserved_at'])
                && $r['reserved_at']<=time() && time()-$r['reserved_at']<=45 && $s['until']>time()
                && is_string($r['source_ref']) && preg_match('/\A[0-9a-f]{64}\z/D',$r['source_ref'])) ? $r : null;
        } finally { $db->close(); }
    };
    $record=$readReservation($scope);
    if ($record===null) throw new RuntimeException('Reservation denied.');
    $bindingRef=$record['source_ref'];
    $verify=static function(array $s) use ($readReservation,$bindingRef): bool {
        $r=$readReservation($s);
        return $r!==null && hash_equals($bindingRef,$r['source_ref']);
    };
    require_once '/opt/bakata/live-catalog-credential.php';
    // Fixed-size frame on stdin, only after the authoritative reservation.
    $raw=stream_get_contents(STDIN,4097);
    if (!is_string($raw)) throw new RuntimeException('Credential unavailable.');
    $token=bakata_live_credential_frame($raw,$store,$bindingRef);
    unset($raw);
    if (!$verify($scope)) throw new RuntimeException('Reservation expired.');
    global $wpdb;
    bakata_live_credential_provision($wpdb,$store,$token,(int)$page,BAKATA_DROPIFY_BATCH_FIRST,BAKATA_DROPIFY_BATCH_LAST);
    $gate->arm($scope,$token,$verify);
    require_once '/opt/bakata/live-catalog-proxy.php';
    $proxy=new BakataLiveCatalogProxy();
    $proxy->install();
    unset($token);
    // A connector denial may exit through WP_CLI::error rather than throw.
    // Expose only fixed, non-secret progress bits on failure, not WP_Error
    // text, request arguments, body, destination or credential.
    $completed=false;
    register_shutdown_function(static function() use ($gate,$proxy,&$completed): void {
        if (!$completed) {
            fwrite(STDERR,'Live page checkpoint: admission='.($gate->admitted()===1?'1':'0')
                .' proxy='.($proxy->used()?'1':'0').PHP_EOL);
        }
    });
    $args=[$run,$store,$page];
    require '/opt/bakata/dropify-capture-page.php';
    if ($gate->admitted()!==1 || !$proxy->used()) throw new RuntimeException('No single admitted proxy request.');
    $completed=true;
} catch (Throwable $e) {
    WP_CLI::error('Live catalog page blocked or uncertain; never retry automatically.');
}
