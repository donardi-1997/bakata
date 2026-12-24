<?php
declare(strict_types=1);
/*
 * Offline historical media export prep (D-5). Dry-run is the only mode:
 * it writes a private local bundle for one ignored campaign, or verifies
 * one. There is no upload, delete, purge, execute or network path, and no
 * credential or SDK is read. Source (--fixture JSON in tests, or a local
 * WordPress bootstrap in the WP container) is read-only.
 *
 * Usage:
 *   php media-history-export.php --dry-run --fixture <local.json> --out <dir> [--campaign-id <64hex>] [--prepared-at <stamp>]
 *   php media-history-export.php --verify <bundle-dir>
 */
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogMedia.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogMediaHistory.php';

use Bakata\Core\Intelligence\VisibleCatalogMediaHistory;

function bakata_media_history_emit(array $payload): void
{
    echo json_encode($payload,JSON_THROW_ON_ERROR|JSON_PRETTY_PRINT|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES)."\n";
}

function bakata_media_history_load_fixture(string $path): array
{
    if (str_contains($path,'://')||!is_file($path))
        throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
    $content=file_get_contents($path);
    if ($content===false) throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
    try {$data=json_decode($content,true,12,JSON_THROW_ON_ERROR);}
    catch (\JsonException) {throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');}
    if (!is_array($data)||!isset($data['campaigns'])||!is_array($data['campaigns'])
        ||!isset($data['references'])||!is_array($data['references']))
        throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
    foreach (array_keys($data) as $key)
        if (!in_array($key,['campaigns','references','totals'],true))
            throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
    $totals=$data['totals']??null;
    if ($totals!==null) {
        if (!is_array($totals)||array_keys($totals)!==['rows','bytes']
            ||!is_int($totals['rows'])||!is_int($totals['bytes']))
            throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
    } else {
        $totals=VisibleCatalogMediaHistory::sidecarTotals($data['campaigns'],$data['references']);
    }
    return [$data['campaigns'],$data['references'],$totals];
}

function bakata_media_history_main(array $argv): int
{
    $tokens=array_slice(array_values($argv),1);
    try {
        $args=VisibleCatalogMediaHistory::parseCliArgs($tokens);
        if ($args['help']) {
            fwrite(STDOUT,"Usage: media-history-export.php --dry-run (--fixture <local.json> | wp-local) --out <dir> [--campaign-id <64hex>] [--prepared-at <stamp>]\n");
            fwrite(STDOUT,"       media-history-export.php --verify <bundle-dir>\n");
            fwrite(STDOUT,"Offline only: no upload, delete, purge or network path exists.\n");
            return 0;
        }
        if ($args['verify']!==null) {
            $result=VisibleCatalogMediaHistory::verifyBundle((string)$args['verify']);
            bakata_media_history_emit([
                'mode'=>'verify','dry_run'=>true,'ok'=>true,
                'campaign_id'=>$result['campaign_id'],'counts'=>$result['counts'],'bytes'=>$result['bytes'],
                'aggregate_sha256'=>$result['aggregate_sha256'],
                'source_mutated'=>false,'uploaded'=>false,'deleted'=>false,
            ]);
            return 0;
        }
        if ($args['out']===null) throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        $preparedAt=$args['prepared_at']??gmdate('Y-m-d\TH:i:s').'.000Z';
        if ($args['fixture']!==null) {
            [$campaigns,$references,$totals]=bakata_media_history_load_fixture((string)$args['fixture']);
            // The fixture carries the whole sidecar slice; references for the
            // selected campaign are filtered inside buildBundle().
            $bundle=VisibleCatalogMediaHistory::buildBundle(
                $campaigns,$references,$args['campaign_id'],(string)$preparedAt,$totals);
        } else {
            // Local WordPress bootstrap only (WP container). Never reached
            // offline: without that file there is no source and we stop.
            $wpLoad=getenv('BAKATA_WP_LOAD')?:'/var/www/html/wp-load.php';
            if (!is_string($wpLoad)||!is_file($wpLoad))
                throw new \RuntimeException('STOP-HISTORY-NO-SOURCE');
            if (!defined('ARRAY_A')) define('ARRAY_A','ARRAY_A');
            if (!defined('WP_USE_THEMES')) define('WP_USE_THEMES',false);
            if (!defined('DOING_CRON')) define('DOING_CRON',true);
            $_SERVER['HTTP_HOST']='bakata.store';$_SERVER['HTTPS']='on';$_SERVER['REQUEST_METHOD']='GET';
            require $wpLoad;
            $campaigns=VisibleCatalogMediaHistory::readCampaignsFromWpdb();
            $selected=VisibleCatalogMediaHistory::selectCampaign($campaigns,$args['campaign_id']);
            $references=VisibleCatalogMediaHistory::readReferencesFromWpdb($selected);
            $totals=VisibleCatalogMediaHistory::readTotalsFromWpdb();
            $bundle=VisibleCatalogMediaHistory::buildBundle(
                $campaigns,$references,$selected,(string)$preparedAt,$totals);
        }
        VisibleCatalogMediaHistory::writeBundle($bundle,(string)$args['out']);
        $verified=VisibleCatalogMediaHistory::verifyBundle((string)$args['out']);
        $manifest=$bundle['manifest'];
        bakata_media_history_emit([
            'mode'=>'export','dry_run'=>true,'ok'=>true,
            'campaign_id'=>$manifest['campaign_id'],'counts'=>$manifest['counts'],'bytes'=>$manifest['bytes'],
            'capacity'=>$manifest['capacity'],'aggregate_sha256'=>$manifest['aggregate_sha256'],
            'manifest_sha256'=>$verified['manifest_sha256'],
            'files'=>VisibleCatalogMediaHistory::BUNDLE_FILES,
            'destination_s3'=>null,'source_mutated'=>false,'uploaded'=>false,'deleted'=>false,
        ]);
        return 0;
    } catch (\InvalidArgumentException $e) {
        $code=$e->getMessage();
        if (preg_match('/\ASTOP-[A-Z0-9-]+\z/D',$code)!==1) $code='STOP-HISTORY-USAGE';
        fwrite(STDERR,$code."\n");
        return in_array($code,['STOP-HISTORY-OFFLINE-ONLY','STOP-HISTORY-USAGE'],true)?2:3;
    } catch (\Throwable $e) {
        $code=$e->getMessage();
        fwrite(STDERR,(preg_match('/\ASTOP-[A-Z0-9-]+\z/D',$code)===1?$code:'STOP-HISTORY-ERROR')."\n");
        return 3;
    }
}

if (PHP_SAPI==='cli'&&isset($_SERVER['SCRIPT_FILENAME'])
    &&realpath((string)$_SERVER['SCRIPT_FILENAME'])===realpath(__FILE__)) {
    exit(bakata_media_history_main($_SERVER['argv']??[]));
}
