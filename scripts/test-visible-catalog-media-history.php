<?php
declare(strict_types=1);
/* Offline D-5 historical media export prep: bundle build, closed manifest,
 * hashes, fail-closed verification, 90% capacity stop and hard offline-only
 * CLI rejection. In-memory fake $wpdb only; no WordPress, host, AWS, network
 * or real data. Bundle copies are tampered with in disposable directories;
 * no source row or campaign is ever deleted in any test. */
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogMedia.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogMediaHistory.php';
require __DIR__.'/media-history-export.php';
use Bakata\Core\Intelligence\VisibleCatalogMedia as Media;
use Bakata\Core\Intelligence\VisibleCatalogMediaHistory as History;

if (!defined('ARRAY_A')) define('ARRAY_A','ARRAY_A');
if (!defined('DB_NAME')) define('DB_NAME','media_history_fixture');

$GLOBALS['history_assertions']=0;
function hck(bool $ok,string $label): void
{
    ++$GLOBALS['history_assertions'];
    if (!$ok) throw new RuntimeException('Assertion failed: '.$label);
}
function hexpectThrow(callable $fn,string $message,string $label): void
{
    try { $fn(); }
    catch (\Throwable $e) {
        hck($e instanceof \InvalidArgumentException&&$e->getMessage()===$message,
            $label.' (got '.get_class($e).': '.$e->getMessage().')');
        return;
    }
    throw new RuntimeException('Assertion failed (no throw): '.$label);
}

final class HistoryFakeWpdb
{
    public string $prefix='wp_';
    public string $last_error='';
    public array $campaigns=[];
    public array $references=[];
    public ?int $forcedRefRows=null;
    public ?int $forcedRefBytes=null;
    public function prepare($query,...$args)
    {
        $i=0;
        return preg_replace_callback('/%[sd]/',static function($m) use (&$i,$args) {
            $a=$args[$i++]??'';
            return $m[0]==='%d'?(string)(int)$a:"'".(string)$a."'";
        },(string)$query);
    }
    public function get_var($query=null)
    {
        $this->last_error='';$q=(string)$query;
        if (str_contains($q,'SELECT COUNT(*) FROM `wp_bakata_visible_catalog_media_campaign`'))
            return (string)count($this->campaigns);
        return null;
    }
    public function get_row($query,$output=null)
    {
        $this->last_error='';$q=(string)$query;
        if (str_contains($q,'COALESCE(SUM(OCTET_LENGTH(url)),0) b FROM `wp_bakata_visible_catalog_media`')) {
            if ($this->forcedRefRows!==null)
                return ['n'=>(string)$this->forcedRefRows,'b'=>(string)($this->forcedRefBytes??0)];
            return ['n'=>(string)count($this->references),
                'b'=>(string)array_sum(array_map(static fn($r)=>strlen($r['url']),$this->references))];
        }
        return null;
    }
    public function get_results($query,$output=null)
    {
        $this->last_error='';$q=(string)$query;
        if (str_contains($q,'FROM `wp_bakata_visible_catalog_media_campaign`')) {
            $rows=$this->campaigns;
            usort($rows,static fn($a,$b)=>$a['identity']<=>$b['identity']);
            return $rows;
        }
        if (str_contains($q,'FROM `wp_bakata_visible_catalog_media` WHERE campaign_id=')) {
            preg_match("/campaign_id='([a-f0-9]{64})'/",$q,$m);
            $rows=array_values(array_filter($this->references,static fn($r)=>$r['campaign_id']===($m[1]??'')));
            usort($rows,static fn($a,$b)=>[$a['identity'],$a['position']]<=>[$b['identity'],$b['position']]);
            return $rows;
        }
        return [];
    }
}

$sourceAt='2026-12-10T10:00:00.000Z';
$detailAt='2026-12-10T10:05:00.000Z';
$createdAt='2026-12-10T10:06:00.000Z';
$preparedAt='2026-12-16T12:00:00.000Z';

function histFixture(string $external,string $campaignId,int $ignored,int $cdn): array
{
    global $sourceAt,$detailAt,$createdAt;
    $identity=hash('sha256',json_encode(['bakata.store',$external],JSON_THROW_ON_ERROR));
    $refs=[];
    for ($i=0;$i<$cdn;$i++) {
        $url='https://d39ru7awumhhs2.cloudfront.net/products/'.$external.'/img-'.$i.'.jpg';
        $refs[]=['media_schema'=>Media::REFERENCE_SCHEMA,'campaign_id'=>$campaignId,
            'identity'=>$identity,'position'=>$i,'url'=>$url,'url_sha256'=>hash('sha256',$url),
            'host'=>'dropi-cdn','source'=>'gallery','role'=>$i===0?'primary':'additional',
            'supplier_store_id'=>'1','observed_at'=>$detailAt,'created_at'=>$createdAt,
            'ignored'=>$ignored];
    }
    $campaign=['campaign_schema'=>Media::CAMPAIGN_SCHEMA,'media_schema'=>Media::REFERENCE_SCHEMA,
        'campaign_id'=>$campaignId,'identity'=>$identity,'external_id'=>$external,'plane'=>'v2',
        'supplier_store_id'=>'1','state'=>'disponible',
        'request_digest'=>Media::requestDigest($campaignId,$identity,$external),
        'detail_digest'=>str_repeat('0',64),'detail_at'=>$detailAt,'source_observed_at'=>$sourceAt,
        'attempts'=>0,'next_attempt_at'=>null,'parked'=>0,'last_error_code'=>null,
        'refs_count'=>count($refs),'bytes'=>array_sum(array_map(static fn($r)=>strlen($r['url']),$refs)),
        'truncated'=>0,'truncation_reason'=>null,'ignored'=>$ignored,'updated_at'=>$createdAt];
    $campaign['detail_digest']=Media::detailDigest($campaign,$refs);
    return [$campaign,$refs];
}

function freshHistoryDb(array $campaigns,array $references): HistoryFakeWpdb
{
    $db=new HistoryFakeWpdb();
    $db->campaigns=$campaigns;
    $db->references=$references;
    $GLOBALS['wpdb']=$db;
    return $db;
}

$GLOBALS['history_temp_dirs']=[];
function tempDir(string $label): string
{
    $base=sys_get_temp_dir().'/bakata-media-history-test-'.$label.'-'.bin2hex(random_bytes(4));
    if (!mkdir($base,0700,true)) throw new RuntimeException('temp dir');
    $GLOBALS['history_temp_dirs'][]=$base;
    return $base;
}
function removeTree(string $dir): void
{
    $root=rtrim(sys_get_temp_dir(),'/\\');
    if (!str_starts_with($dir,$root.'/bakata-media-history-test-')) return;
    $entries=scandir($dir);
    if ($entries===false) return;
    foreach ($entries as $entry) {
        if ($entry==='.'||$entry==='..') continue;
        $path=$dir.'/'.$entry;
        if (is_dir($path)) removeTree($path); else unlink($path);
    }
    rmdir($dir);
}
function copyBundle(string $src,string $label): string
{
    $dst=tempDir($label);
    foreach (History::BUNDLE_FILES as $name) copy($src.'/'.$name,$dst.'/'.$name);
    return $dst;
}
function captureMain(array $argv): array
{
    ob_start();
    try {$code=bakata_media_history_main($argv);$out=(string)ob_get_clean();}
    catch (\Throwable $e) {ob_end_clean();throw $e;}
    return [$code,$out];
}

// --- Fixture: one historical ignored campaign (2 identities, 3 refs) plus
// --- one active campaign (1 identity, 1 ref) that must stay out of the bundle.
$histId=Media::campaignId('APROB-HISTORICA-0001','maintenance','1');
$activeId=Media::campaignId('APROB-ACTIVA-0001','initial','1');
[$c1,$r1]=histFixture('910001',$histId,1,2);
[$c2,$r2]=histFixture('910002',$histId,1,1);
[$c3,$r3]=histFixture('910003',$activeId,0,1);
$allCampaigns=[$c1,$c2,$c3];
$allReferences=array_merge($r1,$r2,$r3);
$histRefs=array_merge($r1,$r2);
$expectedUrlBytes=array_sum(array_map(static fn($r)=>strlen($r['url']),$allReferences));
$expectedTotals=['rows'=>7,'bytes'=>$expectedUrlBytes+256*3];
$db=freshHistoryDb($allCampaigns,$allReferences);

// Selection: auto-select picks the only all-ignored campaign; explicit picks it too.
hck(History::selectCampaign($allCampaigns,null)===$histId,'auto-select picks the historical campaign');
hck(History::selectCampaign($allCampaigns,$histId)===$histId,'explicit historical id selects');
hck(History::readCampaignsFromWpdb()===array_values(array_merge(
    array_slice($allCampaigns,0,1),array_slice($allCampaigns,1))), 'wpdb campaign read returns all rows');
$wpdbRefs=History::readReferencesFromWpdb($histId);
hck(count($wpdbRefs)===3&&array_unique(array_column($wpdbRefs,'campaign_id'))===[$histId],
    'wpdb reference read returns only the selected campaign');
hck(History::readTotalsFromWpdb()===$expectedTotals,'wpdb accounted totals include ignored rows');
hck(History::sidecarTotals($allCampaigns,$allReferences)===$expectedTotals,'pure totals match wpdb totals');
echo "History selection and wpdb reads PASS\n";

// --- Export correcto: closed manifest, counts, bytes, hashes, private files.
$bundle=History::buildBundle($allCampaigns,$allReferences,$histId,$preparedAt,$expectedTotals);
$manifest=$bundle['manifest'];
hck(array_keys($manifest)===['schema','tool_version','prepared_at','campaign_id','historical_ignored','source_observed_at','counts','bytes','capacity','origin','files','aggregate_sha256','destination','manifest_sha256'],
    'manifest top-level keys are closed and ordered');
hck($manifest['schema']===History::SCHEMA&&$manifest['tool_version']===History::TOOL_VERSION,'manifest schema and tool version');
hck($manifest['campaign_id']===$histId&&$manifest['historical_ignored']===true,'manifest campaign is the historical one');
hck($manifest['counts']===['campaign_rows'=>2,'reference_rows'=>3,'identities'=>2],'manifest row counts exact');
$histUrlBytes=array_sum(array_map(static fn($r)=>strlen($r['url']),$histRefs));
hck($manifest['bytes']===['reference_url_bytes'=>$histUrlBytes,'campaign_row_bytes'=>512,'accounted_bytes'=>$histUrlBytes+512],
    'manifest byte counts exact');
hck($manifest['source_observed_at']===['min'=>$sourceAt,'max'=>$sourceAt],'manifest source range exact');
hck($manifest['destination']===['s3'=>null,'status'=>History::DESTINATION_STATUS],'destination is a null placeholder only');
hck($manifest['files']['references.ndjson']['sha256']===hash('sha256',$bundle['files']['references.ndjson'])
    &&$manifest['files']['campaigns.ndjson']['sha256']===hash('sha256',$bundle['files']['campaigns.ndjson']),
    'manifest per-file hashes match contents');
$aggregateBody=$manifest['files']['campaigns.ndjson']['sha256'].'  campaigns.ndjson'."\n"
    .$manifest['files']['references.ndjson']['sha256'].'  references.ndjson'."\n";
hck(hash('sha256',$aggregateBody)===$manifest['aggregate_sha256'],'aggregate hash recomputes independently');

$outDir=tempDir('export').'/bundle';
History::writeBundle($bundle,$outDir);
$sortedEntries=scandir($outDir);sort($sortedEntries);
$expectedEntries=History::BUNDLE_FILES;sort($expectedEntries);
hck(array_values(array_diff($sortedEntries,['.','..']))===$expectedEntries,'bundle contains exactly four files');
foreach (History::BUNDLE_FILES as $name)
    hck(hash('sha256',(string)file_get_contents($outDir.'/'.$name))!==''&&is_file($outDir.'/'.$name),'bundle file present '.$name);
if (PHP_OS_FAMILY!=='Windows')
    hck(substr(sprintf('%o',fileperms($outDir.'/manifest.json')),-3)==='600','bundle files are private 0600');

$refLines=array_map(static fn($l)=>json_decode($l,true,12,JSON_THROW_ON_ERROR),
    explode("\n",rtrim((string)file_get_contents($outDir.'/references.ndjson'),"\n")));
hck(count($refLines)===3,'references.ndjson has exactly 3 lines');
foreach ($refLines as $i=>$line) {
    hck(array_keys($line)===History::REFERENCE_EXPORT_FIELDS,'reference line '.$i.' closed permitted fields');
    hck($line['campaign_id']===$histId&&hash_equals(hash('sha256',$line['url']),(string)$line['url_sha256']),
        'reference line '.$i.' hash binds url');
    foreach (['payload','title','sku','external_id','tier','store'] as $forbidden)
        hck(!array_key_exists($forbidden,$line),'reference line '.$i.' without forbidden field '.$forbidden);
}
$campLines=array_map(static fn($l)=>json_decode($l,true,12,JSON_THROW_ON_ERROR),
    explode("\n",rtrim((string)file_get_contents($outDir.'/campaigns.ndjson'),"\n")));
hck(count($campLines)===2&&array_column($campLines,'identity')!==[]&&
    array_unique(array_column($campLines,'ignored'))===[1],'campaigns.ndjson has 2 ignored rows');
hck((string)file_get_contents($outDir.'/checksums.sha256')!==''&&
    substr_count((string)file_get_contents($outDir.'/checksums.sha256'),"\n")===3,'checksums lists 3 files');
hexpectThrow(static fn()=>History::writeBundle($bundle,$outDir),'STOP-HISTORY-EXISTS','bundle rewrite refuses overwrite');
echo "History export bundle, closed manifest and hashes PASS\n";

// --- Verification OK into a disposable fixture; the source is never touched.
$sourceBefore=serialize([$db->campaigns,$db->references]);
$result=History::verifyBundle($outDir);
hck($result['ok']===true&&$result['campaign_id']===$histId,'verify returns ok');
hck($result['counts']===['campaign_rows'=>2,'reference_rows'=>3,'identities'=>2],'verify counts compare equal');
hck($result['bytes']===$manifest['bytes'],'verify bytes compare equal');
hck(count($result['imported_campaigns'])===2&&count($result['imported_references'])===3,'verify reimports all rows in memory');
hck(serialize([$db->campaigns,$db->references])===$sourceBefore,'verify did not touch the source fixture');
echo "History verification OK without touching source PASS\n";

// --- Tamper cases on disposable bundle copies (source rows never deleted).
$missing=copyBundle($outDir,'missing');
$lines=explode("\n",rtrim((string)file_get_contents($missing.'/references.ndjson'),"\n"));
file_put_contents($missing.'/references.ndjson',implode("\n",array_slice($lines,0,2))."\n");
hexpectThrow(static fn()=>History::verifyBundle($missing),'STOP-HISTORY-HASH','missing reference row fails closed');

$extra=copyBundle($outDir,'extra');
file_put_contents($extra.'/references.ndjson',(string)file_get_contents($extra.'/references.ndjson').$lines[0]."\n");
hexpectThrow(static fn()=>History::verifyBundle($extra),'STOP-HISTORY-HASH','extra reference row fails closed');

$altered=copyBundle($outDir,'altered');
file_put_contents($altered.'/references.ndjson',str_replace('img-0.jpg','img-9.jpg',
    (string)file_get_contents($altered.'/references.ndjson')));
hexpectThrow(static fn()=>History::verifyBundle($altered),'STOP-HISTORY-HASH','altered url/hash fails closed');

$alteredManifest=copyBundle($outDir,'manifest');
$m=json_decode((string)file_get_contents($alteredManifest.'/manifest.json'),true,12,JSON_THROW_ON_ERROR);
$m['counts']['reference_rows']++;
file_put_contents($alteredManifest.'/manifest.json',
    json_encode($m,JSON_THROW_ON_ERROR|JSON_PRETTY_PRINT|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES)."\n");
hexpectThrow(static fn()=>History::verifyBundle($alteredManifest),'STOP-HISTORY-MANIFEST','altered manifest fails closed');

$extraFile=copyBundle($outDir,'extrafile');
file_put_contents($extraFile.'/extra.txt',"x\n");
hexpectThrow(static fn()=>History::verifyBundle($extraFile),'STOP-HISTORY-BUNDLE-FILES','extra bundle file fails closed');
echo "History missing/extra/altered/hash tamper rejection PASS\n";

// --- Non-ignored and ambiguous campaigns are refused before any export.
hexpectThrow(static fn()=>History::buildBundle($allCampaigns,$allReferences,$activeId,$preparedAt,$expectedTotals),
    'STOP-HISTORY-NOT-IGNORED','active campaign export refuses');
$mixedCampaigns=$allCampaigns;$mixedCampaigns[0]['ignored']=0;
hexpectThrow(static fn()=>History::buildBundle($mixedCampaigns,$allReferences,$histId,$preparedAt,$expectedTotals),
    'STOP-HISTORY-NOT-IGNORED','mixed ignored campaign refuses');
hexpectThrow(static fn()=>History::selectCampaign([$c3],null),'STOP-HISTORY-NOT-IGNORED','no historical campaign refuses');
[$c4,$r4]=histFixture('910004',Media::campaignId('APROB-HISTORICA-0002','maintenance','1'),1,1);
hexpectThrow(static fn()=>History::selectCampaign(array_merge($allCampaigns,[$c4]),null),
    'STOP-HISTORY-AMBIGUOUS','two historical campaigns without explicit id refuse');
echo "History non-ignored/ambiguous rejection PASS\n";

// --- 90% capacity stop: exactly 180.000 rows or 60.397.977 B stops export.
hexpectThrow(static fn()=>History::assertCapacity(['rows'=>180000,'bytes'=>0]),'STOP-MEDIA-CAPACITY','row stop at 90%');
hexpectThrow(static fn()=>History::assertCapacity(['rows'=>0,'bytes'=>60397977]),'STOP-MEDIA-CAPACITY','byte stop at 90%');
History::assertCapacity(['rows'=>179999,'bytes'=>60397976]);
hck(true,'just below 90% in both dimensions is admitted');
$blockedOut=tempDir('blocked').'/bundle';
hexpectThrow(static fn()=>History::buildBundle($allCampaigns,$allReferences,$histId,$preparedAt,
    ['rows'=>180000,'bytes'=>0]),'STOP-MEDIA-CAPACITY','build at 90% refuses before writing');
hck(!file_exists($blockedOut),'capacity stop wrote no bundle');
$db->forcedRefRows=180000-3;$db->forcedRefBytes=0;
hck(History::readTotalsFromWpdb()['rows']===180000,'forced wpdb totals hit the row stop');
$db->forcedRefRows=null;$db->forcedRefBytes=null;
echo "History 90% capacity stop PASS\n";

// --- Hard offline-only rejection at parser and CLI level.
foreach (['--upload','--delete','--purge','--execute','--no-dry-run','--sync'] as $flag)
    hexpectThrow(static fn()=>History::parseCliArgs([$flag]),'STOP-HISTORY-OFFLINE-ONLY','flag '.$flag.' rejected');
hexpectThrow(static fn()=>History::parseCliArgs(['--out','s3://bucket/key']),'STOP-HISTORY-OFFLINE-ONLY','remote destination rejected');
hexpectThrow(static fn()=>History::parseCliArgs(['--bogus']),'STOP-HISTORY-USAGE','unknown flag rejected');
$rejectedOut=tempDir('rejected').'/bundle';
[$code,$stdout]=captureMain(['media-history-export.php','--upload','--out',$rejectedOut]);
hck($code===2&&$stdout===''&&!file_exists($rejectedOut),'CLI --upload stops with code 2 and writes nothing');
echo "History --upload/--delete/--purge hard rejection PASS\n";

// --- CLI end-to-end (fixture JSON): dry-run default, verify, no credentials.
$fixturePath=tempDir('fixture').'/fixture.json';
file_put_contents($fixturePath,json_encode([
    'campaigns'=>$allCampaigns,'references'=>$allReferences,'totals'=>$expectedTotals,
],JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES));
putenv('AWS_ACCESS_KEY_ID=AKIAFAKEHISTORYKEY');
putenv('AWS_SECRET_ACCESS_KEY=fake-secret-history-do-not-leak');
$_ENV['AWS_ACCESS_KEY_ID']='AKIAFAKEHISTORYKEY';

$cliOut=tempDir('cli').'/bundle';
[$code,$stdout]=captureMain(['media-history-export.php','--fixture',$fixturePath,'--out',$cliOut,
    '--prepared-at',$preparedAt]);
hck($code===0,'CLI export without explicit --dry-run succeeds (dry-run is default)');
$summary=json_decode($stdout,true,12,JSON_THROW_ON_ERROR);
hck(($summary['dry_run']??null)===true&&($summary['source_mutated']??null)===false
    &&($summary['uploaded']??null)===false&&($summary['deleted']??null)===false
    &&($summary['destination_s3']??null)===null,'CLI summary declares an offline dry-run only');
hck(($summary['counts']??null)===['campaign_rows'=>2,'reference_rows'=>3,'identities'=>2],'CLI summary counts exact');

$cliOut2=tempDir('cli2').'/bundle';
[$code2,$stdout2]=captureMain(['media-history-export.php','--dry-run','--fixture',$fixturePath,'--out',$cliOut2,
    '--prepared-at',$preparedAt]);
hck($code2===0&&str_contains($stdout2,'"dry_run": true'),'CLI explicit --dry-run succeeds');

[$vcode,$vout]=captureMain(['media-history-export.php','--verify',$cliOut]);
hck($vcode===0&&str_contains($vout,'"ok": true'),'CLI verify succeeds');

$cliTampered=copyBundle($cliOut,'clitampered');
file_put_contents($cliTampered.'/manifest.json',str_replace('"reference_rows": 3','"reference_rows": 4',
    (string)file_get_contents($cliTampered.'/manifest.json')));
[$tcode,$tout]=captureMain(['media-history-export.php','--verify',$cliTampered]);
hck($tcode!==0&&$tout==='','CLI verify of tampered bundle fails closed');

$leakProbe=$stdout.$stdout2.$vout;
foreach (History::BUNDLE_FILES as $name) $leakProbe.=(string)file_get_contents($cliOut.'/'.$name);
hck(!str_contains($leakProbe,'AKIAFAKEHISTORYKEY')&&!str_contains($leakProbe,'fake-secret-history-do-not-leak')
    &&!str_contains($leakProbe,'AWS_SECRET'),'no credential reaches CLI output or the bundle');
putenv('AWS_ACCESS_KEY_ID');putenv('AWS_SECRET_ACCESS_KEY');unset($_ENV['AWS_ACCESS_KEY_ID']);
echo "History CLI dry-run/verify and credential hygiene PASS\n";

// --- Source fixture is byte-identical after every scenario above.
hck(serialize([$db->campaigns,$db->references])===$sourceBefore,'source fixture unchanged end to end');
hck(count($db->campaigns)===3&&count($db->references)===4,'no source row or campaign was deleted');

foreach ($GLOBALS['history_temp_dirs'] as $dir) removeTree($dir);
echo 'Media history export: '.$GLOBALS['history_assertions']." assertions PASS, 0 failed\n";
