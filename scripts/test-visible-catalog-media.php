<?php
declare(strict_types=1);
/* Offline media sidecar contracts (Rule A): schema versioning, D9 provenance,
 * transactional readback, ignored rollback, batched double read, capacity and
 * fail-closed Quality/archive routes. Uses an in-memory $wpdb fake; no
 * WordPress, MariaDB, network, host or real data. */
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogMedia.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogQuality.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogExport.php';
use Bakata\Core\Intelligence\VisibleCatalogMedia as Media;
use Bakata\Core\Intelligence\VisibleCatalogPanel as Panel;
use Bakata\Core\Intelligence\VisibleCatalogQuality as Quality;
use Bakata\Core\Intelligence\VisibleCatalogExport as Export;

if (!defined('ARRAY_A')) define('ARRAY_A','ARRAY_A');
if (!defined('DB_NAME')) define('DB_NAME','media_fixture');

$GLOBALS['media_options']=[];
function get_option($key,$default=false) { return array_key_exists($key,$GLOBALS['media_options'])?$GLOBALS['media_options'][$key]:$default; }
function update_option($key,$value,$autoload=null) { $GLOBALS['media_options'][$key]=$value; return true; }
$GLOBALS['media_filters']=[];
function add_filter($hook,$callback,$priority=10,$acceptedArgs=1) {
    $GLOBALS['media_filters'][]=['hook'=>$hook,'callback'=>$callback,'priority'=>$priority,'accepted_args'=>$acceptedArgs];
    return true;
}

$GLOBALS['media_assertions']=0;
function ck(bool $ok,string $label): void
{
    ++$GLOBALS['media_assertions'];
    if (!$ok) throw new RuntimeException('Assertion failed: '.$label);
}
function expectThrow(callable $fn,string $class,?string $message,string $label): void
{
    try { $fn(); }
    catch (\Throwable $e) {
        ck($e instanceof $class && ($message===null||$e->getMessage()===$message),
            $label.' (got '.get_class($e).': '.$e->getMessage().')');
        return;
    }
    throw new RuntimeException('Assertion failed (no throw): '.$label);
}

final class MediaFakeWpdb
{
    public string $prefix='wp_';
    public string $posts='wp_posts';
    public string $postmeta='wp_postmeta';
    public string $last_error='';
    public array $observations=[];
    public array $references=[];
    public array $campaigns=[];
    public array $postRows=[];
    public array $postmetaRows=[];
    public int $attachmentQueries=0;
    public array $tables=[];
    public array $locks=[];
    public int $lockAttempts=0;
    public ?int $failLockAt=null;
    public ?int $forcedRows=null;
    public ?int $forcedBytes=null;
    public int $joinQueries=0;
    public bool $failJoin=false;
    public $onInsert=null;
    private ?array $snapshot=null;

    public function suppress_errors(bool $suppress=true): bool { return false; }
    public function esc_like($value): string { return addcslashes((string)$value,'%_\\'); }
    public function get_charset_collate(): string { return 'DEFAULT CHARSET=utf8mb4'; }
    public function prepare($query,...$args)
    {
        $i=0;
        return preg_replace_callback('/%[sd]/',static function($m) use (&$i,$args) {
            $a=$args[$i++]??'';
            return $m[0]==='%d'?(string)(int)$a:"'".(string)$a."'";
        },(string)$query);
    }
    private function campaignArg(string $q): ?string
    {
        return preg_match("/campaign_id='([a-f0-9]{64})'/",$q,$m)===1?$m[1]:null;
    }
    private function identityArg(string $q): ?string
    {
        return preg_match("/identity='([a-f0-9]{64})'/",$q,$m)===1?$m[1]:null;
    }
    private function latestObservations(): array
    {
        $latest=[];
        foreach ($this->observations as $row) {
            $id=$row['identity'];
            if (!isset($latest[$id])||$row['observed_at']>$latest[$id]['observed_at']) $latest[$id]=$row;
        }
        ksort($latest);
        return $latest;
    }
    public function get_var($query=null)
    {
        $this->last_error='';$q=(string)$query;
        if (str_contains($q,'GET_LOCK')) {
            ++$this->lockAttempts;
            if ($this->failLockAt===$this->lockAttempts) return '0';
            if (preg_match("/GET_LOCK\\('([^']+)'/",$q,$m)!==1) return '0';
            if (isset($this->locks[$m[1]])) return '0';
            $this->locks[$m[1]]=true;return '1';
        }
        if (str_contains($q,'RELEASE_LOCK')) {
            if (preg_match("/RELEASE_LOCK\\('([^']+)'/",$q,$m)===1) unset($this->locks[$m[1]]);
            return '1';
        }
        if (str_contains($q,'SHOW TABLES LIKE')) {
            if (preg_match("/LIKE '([^']+)'/",$q,$m)!==1) return null;
            $name=str_replace('\\_','_',$m[1]);
            return isset($this->tables[$name])?$name:null;
        }
        if (str_contains($q,'JSON_VALUE')&&str_contains($q,'c.source_observed_at')) {
            $latest=[];
            foreach ($this->observations as $o) {
                $id=$o['identity'];
                if (!isset($latest[$id])||$o['observed_at']>$latest[$id]['observed_at']) $latest[$id]=$o;
            }
            $bound=0;
            foreach ($this->campaigns as $c) {
                $l=$latest[$c['identity']]??null;
                if ($l===null||$l['observed_at']!==$c['source_observed_at']) continue;
                $payload=json_decode($l['payload'],true);
                if (($payload['supplier_store_id']??null)===$c['supplier_store_id']) ++$bound;
            }
            return (string)$bound;
        }
        if (preg_match('/SELECT COUNT\(\*\) FROM `([^`]+)`\z/',$q,$m)===1) {
            return (string)(str_ends_with($m[1],'_campaign')?count($this->campaigns):count($this->references));
        }
        if (preg_match('/SELECT COUNT\(\*\) FROM `([^`]+)` WHERE campaign_id=\'([a-f0-9]{64})\'( AND ignored=1)?/',$q,$m)===1) {
            $rows=str_ends_with($m[1],'_campaign')?$this->campaigns:$this->references;
            $onlyIgnored=($m[3]??'')!=='';
            return (string)count(array_filter($rows,static fn($r)=>$r['campaign_id']===$m[2]
                &&(!$onlyIgnored||(int)$r['ignored']===1)));
        }
        return null;
    }
    public function get_row($query,$output=null)
    {
        $this->last_error='';$q=(string)$query;
        if (str_contains($q,'SHA2(CONCAT_WS')) {
            $latest=$this->latestObservations();$sum=0;
            foreach ($latest as $row) $sum+=hexdec(substr(hash('sha256',$row['identity'].':'.$row['observed_at'].':'.$row['digest']),0,16));
            return ['n'=>(string)count($latest),'d'=>(string)count($latest),'h'=>(string)$sum];
        }
        if (str_contains($q,'ORDER BY observed_at DESC LIMIT 1')) {
            $identity=$this->identityArg($q);$latest=null;
            foreach ($this->observations as $row) {
                if ($row['identity']!==$identity) continue;
                if ($latest===null||$row['observed_at']>$latest['observed_at']) $latest=$row;
            }
            return $latest===null?null:['identity'=>$latest['identity'],'observed_at'=>$latest['observed_at'],
                'payload'=>$latest['payload'],'digest'=>$latest['digest']];
        }
        if (str_contains($q,'COALESCE(SUM(OCTET_LENGTH(url)),0) b')) {
            $campaign=$this->campaignArg($q);$identity=$this->identityArg($q);
            $rows=array_filter($this->references,static fn($r)=>($campaign===null||$r['campaign_id']===$campaign)
                &&($identity===null||$r['identity']===$identity));
            if ($campaign===null&&$this->forcedRows!==null) {
                $campaigns=count($this->campaigns);
                return ['n'=>(string)($this->forcedRows+$campaigns),
                    'b'=>(string)($this->forcedBytes+Media::CAMPAIGN_ROW_BYTES*$campaigns)];
            }
            return ['n'=>(string)count($rows),'b'=>(string)array_sum(array_map(static fn($r)=>strlen($r['url']),$rows))];
        }
        if (str_contains($q,'SELECT state,refs_count,bytes,truncated,truncation_reason,detail_digest,detail_at,ignored')) {
            $campaign=$this->campaignArg($q);$identity=$this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id']===$campaign&&$row['identity']===$identity) {
                return ['state'=>$row['state'],'refs_count'=>(string)$row['refs_count'],'bytes'=>(string)$row['bytes'],
                    'truncated'=>(string)$row['truncated'],'truncation_reason'=>$row['truncation_reason'],
                    'detail_digest'=>$row['detail_digest'],'detail_at'=>$row['detail_at'],'ignored'=>(string)$row['ignored']];
            }
            return null;
        }
        if (str_contains($q,'SELECT media_schema,supplier_store_id,state,request_digest,parked,detail_digest,ignored')) {
            $campaign=$this->campaignArg($q);$identity=$this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id']===$campaign&&$row['identity']===$identity)
                return ['media_schema'=>$row['media_schema'],'supplier_store_id'=>$row['supplier_store_id'],
                    'state'=>$row['state'],'request_digest'=>$row['request_digest'],
                    'parked'=>(string)$row['parked'],'detail_digest'=>$row['detail_digest'],
                    'ignored'=>(string)$row['ignored']];
            return null;
        }
        if (str_contains($q,'SELECT state,ignored FROM')) {
            $campaign=$this->campaignArg($q);$identity=$this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id']===$campaign&&$row['identity']===$identity)
                return ['state'=>$row['state'],'ignored'=>(string)$row['ignored']];
            return null;
        }
        if (str_contains($q,'SELECT state,request_digest FROM')) {
            $campaign=$this->campaignArg($q);$identity=$this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id']===$campaign&&$row['identity']===$identity)
                return ['state'=>$row['state'],'request_digest'=>$row['request_digest']];
            return null;
        }
        return null;
    }
    public function get_results($query,$output=null)
    {
        $this->last_error='';$q=(string)$query;
        if (str_contains($q,'_bakata_dropi_photo_key')&&str_contains($q,'pm.meta_value IN')) {
            ++$this->attachmentQueries;
            if (preg_match("/pm.meta_value IN \(([^)]*)\)/",$q,$m)!==1) return [];
            preg_match_all("/'([a-f0-9]{64})'/",$m[1],$h);
            $hashes=array_fill_keys($h[1],true);
            $rows=[];
            foreach ($this->postmetaRows as $meta) {
                if (($meta['meta_key']??null)!=='_bakata_dropi_photo_key'
                    ||!isset($hashes[$meta['meta_value']??''])) continue;
                $post=$this->postRows[$meta['post_id']]??null;
                if (!is_array($post)) continue;
                $rows[]=['photo_key'=>$meta['meta_value'],'attachment_id'=>(string)$post['ID'],
                    'post_type'=>$post['post_type'],'post_status'=>$post['post_status'],
                    'post_mime_type'=>$post['post_mime_type']];
            }
            usort($rows,static fn($a,$b)=>(int)$a['attachment_id']<=>(int)$b['attachment_id']);
            return $rows;
        }
        if (str_contains($q,'LEFT JOIN')) {
            if ($this->failJoin) throw new RuntimeException('fixture join failure');
            ++$this->joinQueries;
            preg_match_all("/'([a-f0-9]{64})'/",$q,$m);
            $campaign=$m[1][0]??null;$ids=array_slice($m[1],1);
            $latest=[];
            foreach ($this->observations as $o) {
                $id=$o['identity'];
                if (!isset($latest[$id])||$o['observed_at']>$latest[$id]['observed_at']) $latest[$id]=$o;
            }
            $rows=[];
            foreach ($this->campaigns as $c) {
                if ($c['campaign_id']!==$campaign||(int)$c['ignored']!==0||!in_array($c['identity'],$ids,true)) continue;
                $l=$latest[$c['identity']]??null;
                // Same-statement binding: media only joins the latest it was captured from.
                if ($l===null||$l['observed_at']!==$c['source_observed_at']) continue;
                $refs=array_values(array_filter($this->references,static fn($r)=>$r['campaign_id']===$campaign
                    &&$r['identity']===$c['identity']&&(int)$r['ignored']===0));
                usort($refs,static fn($a,$b)=>$a['position']<=>$b['position']);
                if (!$refs) $refs=[null];
                foreach ($refs as $r) $rows[]=[
                    'identity'=>$c['identity'],'latest_at'=>$l['observed_at'],
                    'latest_digest'=>$l['digest'],'latest_payload'=>$l['payload'],
                    'campaign_schema'=>$c['campaign_schema'],
                    'campaign_media_schema'=>$c['media_schema'],'state'=>$c['state'],
                    'truncated'=>(string)$c['truncated'],'truncation_reason'=>$c['truncation_reason'],
                    'detail_at'=>$c['detail_at'],'campaign_supplier'=>$c['supplier_store_id'],
                    'campaign_ignored'=>(string)$c['ignored'],'campaign_refs'=>(string)$c['refs_count'],
                    'campaign_bytes'=>(string)$c['bytes'],
                    'media_schema'=>$r['media_schema']??null,'position'=>$r===null?null:(string)$r['position'],
                    'url'=>$r['url']??null,'url_sha256'=>$r['url_sha256']??null,'host'=>$r['host']??null,
                    'source'=>$r['source']??null,'role'=>$r['role']??null,
                    'reference_supplier'=>$r['supplier_store_id']??null,
                    'reference_ignored'=>$r===null?null:(string)$r['ignored'],
                ];
            }
            return $rows;
        }
        if (str_contains($q,'SELECT position,url,url_sha256,host,source,role,supplier_store_id')) {
            $campaign=$this->campaignArg($q);$identity=$this->identityArg($q);
            $rows=array_values(array_filter($this->references,static fn($r)=>$r['campaign_id']===$campaign&&$r['identity']===$identity));
            usort($rows,static fn($a,$b)=>$a['position']<=>$b['position']);
            return array_map(static fn($r)=>['position'=>(string)$r['position'],'url'=>$r['url'],
                'url_sha256'=>$r['url_sha256'],'host'=>$r['host'],'source'=>$r['source'],
                'role'=>$r['role'],'supplier_store_id'=>$r['supplier_store_id']],$rows);
        }
        return [];
    }
    public function query($sql)
    {
        $this->last_error='';$q=trim((string)$sql);
        if ($q==='START TRANSACTION') { $this->snapshot=[$this->references,$this->campaigns];return 0; }
        if ($q==='COMMIT') { $this->snapshot=null;return 0; }
        if ($q==='ROLLBACK') {
            // The media transaction never owns observation rows; a concurrent
            // observation write is not undone by the media rollback.
            if ($this->snapshot!==null) [$this->references,$this->campaigns]=$this->snapshot;
            $this->snapshot=null;return 0;
        }
        if (str_contains($q,'CREATE TABLE')) {
            if (preg_match('/`(wp_bakata_visible_catalog_media(?:_campaign)?)`/',$q,$m)===1) $this->tables[$m[1]]=true;
            return 1;
        }
        if (preg_match('/UPDATE `([^`]+)` SET ignored=1(?:,updated_at=\'([^\']+)\')? WHERE campaign_id=\'([a-f0-9]{64})\'/',$q,$m)===1) {
            $target=$m[1];$at=$m[2]??null;$campaign=$m[3];
            if (str_ends_with($target,'_campaign')) {
                foreach ($this->campaigns as &$row) if ($row['campaign_id']===$campaign) { $row['ignored']=1;if($at!==null)$row['updated_at']=$at; }
                unset($row);
            } else {
                foreach ($this->references as &$row) if ($row['campaign_id']===$campaign) $row['ignored']=1;
                unset($row);
            }
            return 1;
        }
        return 0;
    }
    public function insert($table,$data,$format=null)
    {
        $this->last_error='';
        if (str_ends_with($table,'_campaign')) {
            foreach ($this->campaigns as $row) if ($row['campaign_id']===$data['campaign_id']&&$row['identity']===$data['identity']) {
                $this->last_error='Duplicate entry';return false;
            }
            $this->campaigns[]=$data;return 1;
        }
        foreach ($this->references as $row) {
            if ($row['campaign_id']===$data['campaign_id']&&$row['identity']===$data['identity']
                &&($row['position']===$data['position']||$row['url_sha256']===$data['url_sha256'])) {
                $this->last_error='Duplicate entry';return false;
            }
        }
        $this->references[]=$data;
        if ($this->onInsert!==null) {
            $hook=$this->onInsert;$this->onInsert=null;$hook();
        }
        return 1;
    }
    public function update($table,$data,$where,$format=null,$whereFormat=null)
    {
        $this->last_error='';
        if (str_ends_with($table,'_campaign')) {
            foreach ($this->campaigns as &$row) {
                if ($row['campaign_id']===$where['campaign_id']&&$row['identity']===$where['identity']) {
                    $row=array_merge($row,$data);
                    return 1;
                }
            }
            unset($row);
        }
        return 0;
    }
}

$now=time();
$sourceAt=gmdate('Y-m-d\TH:i:s',$now-300).'.000Z';
$detailAt=gmdate('Y-m-d\TH:i:s',$now-120).'.000Z';
$createdAt=gmdate('Y-m-d\TH:i:s',$now).'.000Z';

function freshDb(): MediaFakeWpdb
{
    $db=new MediaFakeWpdb();
    $db->tables=['wp_bakata_visible_catalog'=>true,'wp_bakata_visible_catalog_media'=>true,
        'wp_bakata_visible_catalog_media_campaign'=>true];
    $GLOBALS['wpdb']=$db;
    $GLOBALS['media_options']=[Media::ENABLED_OPTION=>true];
    return $db;
}
function observationPayload(string $external,string $supplier='1',string $plane='v2'): array
{
    $row=['external_id'=>$external,'sku'=>'S-'.$external,'title'=>'Fixture '.$external,
        'display_price'=>1000,'suggested_price'=>2000,'display_stock'=>5,
        'category'=>'Cocina','warehouse'=>'Norte','store'=>'bakata.store'];
    if ($plane==='v2') $row['supplier_store_id']=$supplier;
    return $row;
}
function seedLatest(MediaFakeWpdb $db,array $payload,string $at): array
{
    $json=json_encode($payload,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
    $identity=hash('sha256',json_encode([$payload['store'],$payload['external_id']],JSON_THROW_ON_ERROR));
    $db->observations[]=['identity'=>$identity,'observed_at'=>$at,'payload'=>$json,
        'digest'=>hash('sha256',$json),'operator_id'=>1];
    return [$identity,$json];
}
function seedAttachment(MediaFakeWpdb $db,int $id,string $url,string $mime='image/jpeg',
    string $type='attachment',string $status='inherit'): void
{
    $db->postRows[$id]=['ID'=>$id,'post_type'=>$type,'post_status'=>$status,'post_mime_type'=>$mime];
    $db->postmetaRows[]=['post_id'=>$id,'meta_key'=>'_bakata_dropi_photo_key',
        'meta_value'=>hash('sha256',$url)];
}
function fixture(string $external='900001',string $supplier='1',int $cdn=2,int $api=0,
    array $campaignOverrides=[],array $refOverrides=[]): array
{
    global $sourceAt,$detailAt,$createdAt;
    $identity=hash('sha256',json_encode(['bakata.store',$external],JSON_THROW_ON_ERROR));
    $campaignId=Media::campaignId('APROB-SINTETICA-0001','initial',$supplier);
    $urls=[];
    for ($i=0;$i<$cdn;$i++) $urls[]='https://d39ru7awumhhs2.cloudfront.net/products/'.$external.'/img-'.$i.'.jpg';
    for ($i=0;$i<$api;$i++) $urls[]='https://api.dropi.co/storage/'.$external.'/img-'.$i.'.jpg';
    $refs=[];$primary=false;
    foreach ($urls as $i=>$url) {
        $host=str_contains($url,'cloudfront')?'dropi-cdn':'dropi-api';
        $role=!$primary&&$host==='dropi-cdn'?'primary':'additional';
        if ($role==='primary') $primary=true;
        $refs[]=array_merge(['media_schema'=>Media::REFERENCE_SCHEMA,'campaign_id'=>$campaignId,
            'identity'=>$identity,'position'=>$i,'url'=>$url,'url_sha256'=>hash('sha256',$url),
            'host'=>$host,'source'=>$i%2?'photos':'gallery','role'=>$role,
            'supplier_store_id'=>$supplier,'observed_at'=>$detailAt,'created_at'=>$createdAt,'ignored'=>0],$refOverrides);
    }
    $campaign=array_merge(['campaign_schema'=>Media::CAMPAIGN_SCHEMA,'media_schema'=>Media::REFERENCE_SCHEMA,
        'campaign_id'=>$campaignId,'identity'=>$identity,'external_id'=>$external,'plane'=>'v2',
        'supplier_store_id'=>$supplier,'state'=>'disponible',
        'request_digest'=>Media::requestDigest($campaignId,$identity,$external),
        'detail_digest'=>str_repeat('0',64),'detail_at'=>$detailAt,'source_observed_at'=>$sourceAt,
        'attempts'=>0,'next_attempt_at'=>null,'parked'=>0,'last_error_code'=>null,
        'refs_count'=>count($refs),'bytes'=>array_sum(array_map(static fn($r)=>strlen($r['url']),$refs)),
        'truncated'=>0,'truncation_reason'=>null,'ignored'=>0,'updated_at'=>$createdAt],$campaignOverrides);
    $campaign['detail_digest']=Media::detailDigest($campaign,$refs);
    return [$campaign,$refs];
}

// --- Canonical fixtures from the contract (§3.5, §3.6).
ck(Media::campaignId('APROB-SINTETICA-0001','initial','1')
    ==='3066238c7dcfa7c02c0eb50b01499ac535870d64e4be247da8696ea5569d8e2f','campaign id example');
$example=[
    'https://d39ru7awumhhs2.cloudfront.net/products/900001/main.jpg',
    'https://d39ru7awumhhs2.cloudfront.net/products/900001/alt-1.jpg',
    'https://api.dropi.co/storage/900001/alt-2.jpg',
];
$exampleRefs=[];
foreach ($example as $i=>$url) $exampleRefs[]=['url_sha256'=>hash('sha256',$url),
    'host'=>str_contains($url,'cloudfront')?'dropi-cdn':'dropi-api','source'=>$i<2?'gallery':'photos',
    'position'=>$i,'role'=>$i===0?'primary':'additional'];
ck(Media::refsDigest($exampleRefs)==='a65723ce62cb23b3986514de264178938c3e42b26750a21e1a2bc245b00848c4','refs digest example');
echo "Media campaign id and refs digest examples PASS\n";

// --- URL canonical form and schema versioning (MN1-MN7, MN20).
foreach (array_values(Media::HOSTS) as $unused) {}
ck(Media::validateUrl('https://d39ru7awumhhs2.cloudfront.net/a/b.jpg')==='d39ru7awumhhs2.cloudfront.net','CDN URL');
ck(Media::validateUrl('https://api.dropi.co/a/b.jpg')==='api.dropi.co','API URL');
$badUrls=[
    'http://api.dropi.co/a.jpg','data:image/jpeg;base64,AAAA','file:///etc/passwd','javascript:alert(1)',
    'https://evil.example/a.jpg','https://user:pass@api.dropi.co/a.jpg','https://api.dropi.co:443/a.jpg',
    'https://api.dropi.co/a/b.jpg?token=x','https://api.dropi.co/a/b.jpg#frag',
    'https://api.dropi.co/a//b.jpg','https://api.dropi.co/a/../b.jpg','https://api.dropi.co/a/%2e%2e/b.jpg',
    'https://api.dropi.co/a/%2f/b.jpg','https://api.dropi.co/a\\b.jpg','https://api.dropi.co/a/%7euser.jpg',
    'https://api.dropi.co/'.str_repeat('a',1024),
];
foreach ($badUrls as $bad) expectThrow(static fn()=>Media::validateUrl($bad),\InvalidArgumentException::class,null,'rejected URL '.$bad);
[$campaign,$refs]=fixture();
$unknown=$refs[0];$unknown['media_schema']='bakata-media-reference-v2';
expectThrow(static fn()=>Media::validateReference($unknown),\InvalidArgumentException::class,'Unsupported media schema','unknown reference schema rejects');
$unknownCampaign=$campaign;$unknownCampaign['media_schema']='bakata-media-reference-v2';
expectThrow(static fn()=>Media::validateCampaign($unknownCampaign),\InvalidArgumentException::class,'Unsupported media schema','unknown campaign media schema rejects');
foreach ([['state'=>'publicado'],['host'=>'evil'],['source'=>'variants'],['role'=>'thumbnail'],
          ['truncated'=>1,'truncation_reason'=>null],['truncated'=>0,'truncation_reason'=>'download_cap'],
          ['state'=>'error_transitorio','last_error_code'=>null]] as $i=>$change) {
    if (array_key_exists('host',$change)||array_key_exists('source',$change)||array_key_exists('role',$change)) {
        $bad=$refs[0];foreach ($change as $k=>$v) $bad[$k]=$v;
        expectThrow(static fn()=>Media::validateReference($bad),\InvalidArgumentException::class,null,'bad reference enum '.$i);
    } else {
        $bad=$campaign;foreach ($change as $k=>$v) $bad[$k]=$v;
        expectThrow(static fn()=>Media::validateCampaign($bad),\InvalidArgumentException::class,null,'bad campaign value '.$i);
    }
}
$gap=$refs;$gap[1]['position']=2;
expectThrow(static fn()=>Media::validateSet($campaign,$gap),\InvalidArgumentException::class,'Media set binding','position gap rejects');
$duplicate=$refs;$duplicate[1]['url']=$duplicate[0]['url'];$duplicate[1]['url_sha256']=$duplicate[0]['url_sha256'];
expectThrow(static fn()=>Media::validateSet($campaign,$duplicate),\InvalidArgumentException::class,'Media set duplicate','duplicate hash rejects');
$wrongBytes=$campaign;$wrongBytes['bytes']++;
expectThrow(static fn()=>Media::validateSet($wrongBytes,$refs),\InvalidArgumentException::class,'Media set bytes','bytes mismatch rejects');
$overBytes=$campaign;$overBytes['bytes']=Media::MAX_PRODUCT_URL_BYTES+1;
expectThrow(static fn()=>Media::validateCampaign($overBytes),\InvalidArgumentException::class,'Campaign totals','URL byte cap is 20480');
$wrongRole=$refs;$wrongRole[0]['role']='additional';$wrongRole[1]['role']='primary';
expectThrow(static fn()=>Media::validateSet($campaign,$wrongRole),\InvalidArgumentException::class,'Media set role','primary must be first CDN');
$foreign=$refs;$foreign[0]['supplier_store_id']='2';
expectThrow(static fn()=>Media::validateSet($campaign,$foreign),\InvalidArgumentException::class,'Media set binding','foreign supplier reference rejects');
echo "Media URL canonical form, closed enums and version rejection PASS\n";

// --- Persistence, exact readback and idempotent replay (MP1, MP3).
$db=freshDb();
[$identity,$payloadJson]=seedLatest($db,observationPayload('900001'),$sourceAt);
[$campaign,$refs]=fixture();
ck(Media::persist($campaign,$refs)===['state'=>'disponible','inserted'=>2,'refs'=>2,'bytes'=>$campaign['bytes']],'first media write');
ck(count($db->observations)===1&&count($db->references)===2&&count($db->campaigns)===1,'sidecar rows without observation growth');
ck((int)$db->campaigns[0]['ignored']===0,'campaign active after write');
ck(Media::persist($campaign,$refs)===['state'=>'replayed','inserted'=>0,'refs'=>2,'bytes'=>$campaign['bytes']],'replay is idempotent');
ck(count($db->references)===2,'replay wrote nothing');
$db->campaigns[0]['supplier_store_id']='2';
expectThrow(static fn()=>Media::persist($campaign,$refs),\InvalidArgumentException::class,'STOP-D9-PLANE','existing campaign supplier mismatch rejects');
$db->campaigns[0]['supplier_store_id']='1';
[$conflictCampaign,$conflictRefs]=fixture('900001','1',2,1);
expectThrow(static fn()=>Media::persist($conflictCampaign,$conflictRefs),\InvalidArgumentException::class,'STOP-CONFLICT','different detail digest conflicts');
ck(count($db->references)===2&&count($db->campaigns)===1,'conflict rolled back media only');
ck(count($db->observations)===1,'conflict did not touch observations');
echo "Media transactional write, exact readback, replay and conflict PASS\n";

// --- D9 provenance stops (MN8, MN9, MN20).
$db=freshDb();seedLatest($db,observationPayload('900002','1','v1'),$sourceAt);
[$c,$r]=fixture('900002');
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'STOP-D9-PLANE','v1 latest rejects media');
ck(count($db->references)===0&&count($db->campaigns)===0,'v1 latest wrote nothing');

$db=freshDb();seedLatest($db,observationPayload('900003','2'),$sourceAt);
[$c,$r]=fixture('900003','1');
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'STOP-D9-PLANE','supplier mismatch rejects');
ck(count($db->references)===0&&count($db->campaigns)===0,'supplier mismatch wrote nothing');

$db=freshDb();seedLatest($db,observationPayload('900004','1'),$detailAt);
[$c,$r]=fixture('900004','1');
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'STOP-D9-PLANE','source observed_at mismatch rejects');

$db=freshDb();
[$c,$r]=fixture('900005');
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'STOP-D9-PLANE','missing identity rejects');
ck(count($db->references)===0,'missing identity wrote nothing');
echo "Media D9 provenance stops PASS\n";

// --- Capacity at 90% of rows or bytes stops the capture (MN14).
$db=freshDb();seedLatest($db,observationPayload('900006'),$sourceAt);
[$c,$r]=fixture('900006');
$db->forcedRows=180000;$db->forcedBytes=0;
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'STOP-MEDIA-CAPACITY','row ceiling stops');
ck(count($db->references)===0,'row ceiling wrote nothing');
$db->forcedRows=179997;$db->forcedBytes=0;
ck(Media::persist($c,$r)['inserted']===2,'exactly 90% rows including the campaign row still admitted');
$db=freshDb();seedLatest($db,observationPayload('900007'),$sourceAt);
[$c,$r]=fixture('900007');
$db->forcedRows=0;$db->forcedBytes=60397977;
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'STOP-MEDIA-CAPACITY','byte ceiling stops');
echo "Media sidecar 90% capacity stop PASS\n";

// --- Window reserve (C-3): derived local slice bound, payload + overhead <= 1 MiB.
$perItem=Media::MAX_DETAIL_BYTES+Media::ITEM_OVERHEAD_BYTES;
ck(Media::sliceBound()===min(Media::LOCAL_SLICE_TECHNICAL_CEILING,intdiv(Media::MAX_WINDOW_BYTES,$perItem)),'derived slice bound from local resources');
ck(Media::windowBytes(array_fill(0,10,['bytes'=>Media::MAX_DETAIL_BYTES]))===10*$perItem,'window of ten details accounts overhead');
ck(Media::windowBytes(array_fill(0,Media::sliceBound(),['bytes'=>1]))===Media::sliceBound()*(1+Media::ITEM_OVERHEAD_BYTES),'derived bound is admissible');
expectThrow(static fn()=>Media::windowBytes(array_fill(0,Media::sliceBound()+1,['bytes'=>1])),\InvalidArgumentException::class,'STOP-MEDIA-CAPACITY','window detail count above derived bound');
expectThrow(static fn()=>Media::windowBytes([['bytes'=>Media::MAX_WINDOW_BYTES+1]]),\InvalidArgumentException::class,'STOP-MEDIA-CAPACITY','window bytes');
expectThrow(static fn()=>Media::windowBytes([['bytes'=>Media::MAX_DETAIL_BYTES+1]]),\InvalidArgumentException::class,'STOP-MEDIA-CAPACITY','detail bytes');
echo "Media window reserve limits PASS\n";

// --- Disabled mirror refuses writes; lock and readback are transactional.
$db=freshDb();seedLatest($db,observationPayload('900011'),$sourceAt);
[$c,$r]=fixture('900011');
$GLOBALS['media_options'][Media::ENABLED_OPTION]=false;
expectThrow(static fn()=>Media::persist($c,$r),\RuntimeException::class,'STOP-MEDIA-DISABLED','disabled media refuses writes');
ck(count($db->references)===0,'disabled wrote nothing');

$db=freshDb();seedLatest($db,observationPayload('900012'),$sourceAt);
[$c,$r]=fixture('900012');
$db->failLockAt=$db->lockAttempts+1;
expectThrow(static fn()=>Media::persist($c,$r),\RuntimeException::class,'Busy','held observation lock yields Busy');
ck(count($db->references)===0&&$db->locks===[],'Busy wrote nothing and acquired nothing');
$db->lockAttempts=0;$db->failLockAt=2;
expectThrow(static fn()=>Media::persist($c,$r),\RuntimeException::class,'Busy','held media lock yields Busy');
ck(count($db->references)===0&&$db->locks===[],'second lock failure releases the observation lock');
$db->lockAttempts=0;$db->failLockAt=null;

$db=freshDb();seedLatest($db,observationPayload('900013'),$sourceAt);
[$c,$r]=fixture('900013');
$db->onInsert=static function() use ($db): void {
    $last=count($db->references)-1;
    $db->references[$last]['url'].='x';
};
expectThrow(static fn()=>Media::persist($c,$r),\RuntimeException::class,'Readback mismatch','readback mismatch rejects');
ck(count($db->references)===0&&count($db->campaigns)===0,'readback mismatch rolled back all media');

$db=freshDb();seedLatest($db,observationPayload('900014'),$sourceAt);
[$c,$r]=fixture('900014');
$db->onInsert=static function() use ($db,$sourceAt): void {
    seedLatest($db,observationPayload('900099'),$sourceAt);
};
expectThrow(static fn()=>Media::persist($c,$r),\RuntimeException::class,'Observation changed','observation change rejects');
ck(count($db->references)===0&&count($db->campaigns)===0,'observation change rolled back media only');
ck(count($db->observations)===2,'concurrent observation was not rolled back by media');
echo "Media disabled, lock and transactional readback PASS\n";

// --- Rollback is a flag, never a delete (MP9, MN16).
$db=freshDb();seedLatest($db,observationPayload('900008'),$sourceAt);
[$c,$r]=fixture('900008');
Media::persist($c,$r);
$before=[count($db->references),array_sum(array_map(static fn($x)=>strlen($x['url']),$db->references))];
$result=Media::rollback($c['campaign_id'],$createdAt);
ck($result===['campaign_id'=>$c['campaign_id'],'refs'=>2,'ignored'=>true],'rollback receipt');
ck(count($db->references)===2&&(int)$db->campaigns[0]['ignored']===1
    &&count(array_filter($db->references,static fn($x)=>(int)$x['ignored']===1))===2,'rollback hides without deleting');
$after=[count($db->references),array_sum(array_map(static fn($x)=>strlen($x['url']),$db->references))];
ck($after===$before,'rollback keeps row and byte totals');
expectThrow(static fn()=>Media::persist($c,$r),\InvalidArgumentException::class,'Ignored campaign','ignored campaign is not silently reactivated');
echo "Media ignored rollback without deletion PASS\n";

// --- Reservation lifecycle: death leaves a charged, non-reusable reservation (MN11).
$db=freshDb();seedLatest($db,observationPayload('900016'),$sourceAt);
[$reserved,$none]=fixture('900016');
$reserved['state']='reservado';$reserved['refs_count']=0;$reserved['bytes']=0;
$reserved['detail_digest']=null;$reserved['detail_at']=null;
Media::persist($reserved,[]);
[$final,$finalRefs]=fixture('900016');
expectThrow(static fn()=>Media::persist($final,$finalRefs),\InvalidArgumentException::class,
    'Reservation pending reconciliation','reserved row is never reused silently');
expectThrow(static fn()=>Media::reconcile($reserved['campaign_id'],$reserved['identity'],'no-call-verified','short',$createdAt),
    \InvalidArgumentException::class,'Reconciliation','reconciliation requires an evidence digest');
$reconciled=Media::reconcile($reserved['campaign_id'],$reserved['identity'],'no-call-verified',str_repeat('a',64),$createdAt);
ck($reconciled['state']==='pendiente'&&$reconciled['release_authorized']===true,'verified no-call releases to pending');
$settled=Media::persist($final,$finalRefs);
ck($settled['state']==='disponible'&&$settled['inserted']===2&&count($db->campaigns)===1,'reconciled row settles once');
expectThrow(static fn()=>Media::reconcile($reserved['campaign_id'],$reserved['identity'],'no-call-verified',str_repeat('a',64),$createdAt),
    \InvalidArgumentException::class,'Not reserved','settled row is not reconciled again');

$db=freshDb();seedLatest($db,observationPayload('900017'),$sourceAt);
[$reserved,$none]=fixture('900017');
$reserved['state']='reservado';$reserved['refs_count']=0;$reserved['bytes']=0;
$reserved['detail_digest']=null;$reserved['detail_at']=null;
Media::persist($reserved,[]);
Media::reconcile($reserved['campaign_id'],$reserved['identity'],'confirmed-call',str_repeat('b',64),$createdAt);
[$final,$finalRefs]=fixture('900017');
expectThrow(static fn()=>Media::persist($final,$finalRefs),\InvalidArgumentException::class,
    'Reservation parked','confirmed call is parked without retry');
echo "Media reservation reconciliation without automatic release PASS\n";

// --- Batched double read, active campaign, TTL and supplier cross-check (MP2, MP8, MN16, MN17).
$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900009'),$sourceAt);
[$c,$r]=fixture('900009');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
$page=Media::readPage([$identity],$now);
ck($page['campaign_id']===$c['campaign_id']&&$page['error']===null
    &&$page['products'][$identity]['state']==='disponible'
    &&count($page['products'][$identity]['refs'])===2
    &&$page['products'][$identity]['refs'][0]['role']==='primary','batched read returns media');
ck($db->joinQueries===1,'one batched media query per page');
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]='not-a-campaign';
ck(Media::readPage([$identity],$now)['products']===[]&&$db->joinQueries===1,'invalid active campaign does not query');
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
$GLOBALS['media_options'][Media::ENABLED_OPTION]=false;
ck(Media::readPage([$identity],$now)['products']===[]&&$db->joinQueries===1,'disabled media does not query');
$GLOBALS['media_options'][Media::ENABLED_OPTION]=true;
$db->campaigns[0]['supplier_store_id']='2';
$page=Media::readPage([$identity],$now);
ck($page['products'][$identity]['supplier_mismatch']===true&&$page['products'][$identity]['refs']===[],
    'supplier mismatch hides media');
$db->campaigns[0]['supplier_store_id']='1';
$db->campaigns[0]['detail_at']=gmdate('Y-m-d\TH:i:s',$now-40*86400).'.000Z';
$db->campaigns[0]['truncated']=1;$db->campaigns[0]['truncation_reason']='reference_cap';
$page=Media::readPage([$identity],$now);
ck($page['products'][$identity]['stale']===true&&$page['products'][$identity]['state']==='obsoleto'
    &&$page['products'][$identity]['truncated']===true
    &&$page['products'][$identity]['truncation_reason']==='reference_cap','TTL stale and truncation visible');
$db->campaigns[0]['ignored']=1;
ck(Media::readPage([$identity],$now)['products']===[],'ignored campaign is not read');
$db->campaigns[0]['ignored']=0;$db->campaigns[0]['detail_at']=$detailAt;
$db->campaigns[0]['truncated']=0;$db->campaigns[0]['truncation_reason']=null;
$db->campaigns[0]['campaign_schema']='bakata-media-campaign-v2';
$page=Media::readPage([$identity],$now);
ck($page['error']==='schema'&&$page['products']===[],'unknown campaign schema is fail-closed');
$db->campaigns[0]['campaign_schema']=Media::CAMPAIGN_SCHEMA;
$db->references[0]['host']='dropi-api';
$page=Media::readPage([$identity],$now);
ck($page['error']==='schema'&&$page['products']===[],'host/source incoherence is fail-closed');
$db->references[0]['host']='dropi-cdn';
// A newer latest for the same identity cannot inherit older media.
seedLatest($db,observationPayload('900009'),gmdate('Y-m-d\TH:i:s',$now-60).'.000Z');
ck(Media::readPage([$identity],$now)['products']===[],'media is bound to the latest observed_at');
array_pop($db->observations);
echo "Media batched double read, TTL, truncation and supplier cross-check PASS\n";

// --- Post-restore audit is read-only: orphans are counted, never deleted.
$db=freshDb();seedLatest($db,observationPayload('900019'),$sourceAt);
[$c,$r]=fixture('900019');
Media::persist($c,$r);
ck(Media::auditOrphans()===['campaigns'=>1,'bound'=>1,'orphans'=>0],'bound campaign has no orphans');
seedLatest($db,observationPayload('900019'),gmdate('Y-m-d\TH:i:s',$now-60).'.000Z');
ck(Media::auditOrphans()===['campaigns'=>1,'bound'=>0,'orphans'=>1],'restore/advance leaves a counted orphan');
ck(count($db->campaigns)===1&&count($db->references)===2,'audit deletes nothing');
echo "Media post-restore orphan audit PASS\n";

// --- FunnelPanel image seam: batched data shape only, local refs only, no UI.
$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900018'),$sourceAt);
[$c,$r]=fixture('900018');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
$missing=$db->tables;unset($db->tables['wp_bakata_visible_catalog_media']);
ck(Media::readPage([$identity],$now)['products']===[],'missing media table degrades to no media');
$db->tables=$missing;
$seam=Media::funnelImages([$identity,str_repeat('b',64)],$now);
ck($seam[$identity]===['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>'']
    &&$seam[str_repeat('b',64)]['status']==='pending','seam stays pending without a local resolver');
$joins=$db->joinQueries;
$seam=Media::funnelImages([$identity],$now,static fn(string $url): string=>str_contains($url,'img-0')?'/wp-content/uploads/main.jpg':'42');
ck($seam[$identity]['status']==='available'&&$seam[$identity]['main']==='/wp-content/uploads/main.jpg'
    &&$seam[$identity]['gallery']===['42'],'seam maps local refs in position order');
ck($db->joinQueries===$joins+1,'seam performs one batched read');
$seam=Media::funnelImages([$identity],$now,static fn(string $url): string=>'https://evil.example/x.jpg');
ck($seam[$identity]['status']==='pending','seam rejects remote resolver refs');
echo "Media funnel image seam data shape PASS\n";

// --- Default WordPress local resolver: one batched attachment lookup, fail-closed.
$cdnA='https://d39ru7awumhhs2.cloudfront.net/products/900020/img-0.jpg';
$cdnB='https://d39ru7awumhhs2.cloudfront.net/products/900020/img-1.jpg';
$GLOBALS['media_options']=[];
ck(Media::enabled()===false,'media is disabled by default');
ck(Media::localAttachments([$cdnA])===[],'resolver is a no-op outside WordPress');
$db=freshDb();
ck(Media::localAttachments([])===[]&&$db->attachmentQueries===0,'empty batch does not query');
ck(Media::localAttachments(['https://api.dropi.co/storage/900020/x.jpg'])===[],'api host is never looked up');
ck(Media::localAttachments(['http://d39ru7awumhhs2.cloudfront.net/a.jpg'])===[],'non-https URL is rejected');
ck(Media::localAttachments(['https://d39ru7awumhhs2.cloudfront.net/a.jpg?token=x'])===[],'query URL is rejected');
ck(Media::localAttachments(['https://user:pass@d39ru7awumhhs2.cloudfront.net/a.jpg'])===[],'userinfo URL is rejected');
ck($db->attachmentQueries===0,'rejected URLs never reach the lookup');
$GLOBALS['media_options'][Media::ENABLED_OPTION]=false;
ck(Media::localAttachments([$cdnA])===[]&&$db->attachmentQueries===0,'disabled media never resolves');
$GLOBALS['media_options'][Media::ENABLED_OPTION]=true;

$db=freshDb();seedAttachment($db,42,$cdnA);
ck(Media::localAttachments([$cdnA,$cdnB])===[hash('sha256',$cdnA)=>42],'existing attachment maps by URL hash');
ck(Media::localAudit()['queries']===1&&$db->attachmentQueries===1,'one batched query for the whole batch');

$db=freshDb();seedAttachment($db,43,$cdnA,'application/pdf');
ck(Media::localAttachments([$cdnA])===[],'non-image attachment is rejected');
ck(Media::localAudit()['rejected_rows']===1,'non-image rejection is audited');

$db=freshDb();seedAttachment($db,44,$cdnA,'image/jpeg','product');
ck(Media::localAttachments([$cdnA])===[],'non-attachment post type is rejected');

$db=freshDb();seedAttachment($db,45,$cdnA,'image/jpeg','attachment','trash');
ck(Media::localAttachments([$cdnA])===[],'trashed attachment is rejected');

$db=freshDb();seedAttachment($db,0,$cdnA);
ck(Media::localAttachments([$cdnA])===[],'non-positive attachment id is rejected');

$db=freshDb();$db->postmetaRows[]=['post_id'=>99,'meta_key'=>'_bakata_dropi_photo_key',
    'meta_value'=>hash('sha256',$cdnA)];
ck(Media::localAttachments([$cdnA])===[],'meta without an existing post is rejected');

$db=freshDb();seedAttachment($db,46,$cdnA);seedAttachment($db,47,$cdnA);
ck(Media::localAttachments([$cdnA])===[],'multiple attachments for one hash fail closed');
ck(Media::localAudit()['ambiguous']===1,'ambiguity is audited');

$db=freshDb();seedAttachment($db,48,$cdnA);
$db->postmetaRows[]=['post_id'=>48,'meta_key'=>'_bakata_dropi_photo_key','meta_value'=>hash('sha256',$cdnA)];
ck(Media::localAttachments([$cdnA])===[hash('sha256',$cdnA)=>48],'duplicate rows of one attachment are not ambiguous');

$db=freshDb();$many=[];
for ($i=0;$i<80;$i++) $many[]='https://d39ru7awumhhs2.cloudfront.net/products/900021/img-'.$i.'.jpg';
ck(Media::localAttachments($many)===[]&&$db->attachmentQueries===1,'80 hashes still fit one bounded query');
$db=freshDb();$many=[];
for ($i=0;$i<150;$i++) $many[]='https://d39ru7awumhhs2.cloudfront.net/products/900021/img-'.$i.'.jpg';
seedAttachment($db,50,$many[0]);
ck(Media::localAttachments($many)===[hash('sha256',$many[0])=>50],'large batch maps its attachment');
ck($db->attachmentQueries===2,'150 hashes use two bounded chunks');
echo "Media local attachment resolver batch, validation and ambiguity PASS\n";

// --- Seam integration: the default resolver maps a page in one lookup.
$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900022'),$sourceAt);
[$c,$r]=fixture('900022');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,60,$r[0]['url']);
$joins=$db->joinQueries;
$seam=Media::funnelImages([$identity],$now);
ck($seam[$identity]['status']==='available'&&$seam[$identity]['main']==='60'
    &&$seam[$identity]['gallery']===[],'default resolver maps the local attachment');
ck($db->joinQueries===$joins+1&&$db->attachmentQueries===1,'seam uses one media read and one attachment lookup');
seedAttachment($db,61,$r[1]['url']);
$seam=Media::funnelImages([$identity],$now);
ck($seam[$identity]['main']==='60'&&$seam[$identity]['gallery']===['61'],'gallery keeps reference order');
ck($db->attachmentQueries===2,'one attachment lookup per page');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900023'),$sourceAt);
[$c,$r]=fixture('900023','1',0,1);
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
$seam=Media::funnelImages([$identity],$now);
ck($seam[$identity]['status']==='pending'&&$db->attachmentQueries===0,'api-only references never reach the resolver');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900024'),$sourceAt);
[$c,$r]=fixture('900024');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,62,$r[0]['url'],'application/pdf');
ck(Media::funnelImages([$identity],$now)[$identity]['status']==='pending','non-image attachment stays pending');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900025'),$sourceAt);
[$c,$r]=fixture('900025');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,63,$r[0]['url']);seedAttachment($db,64,$r[0]['url']);
ck(Media::funnelImages([$identity],$now)[$identity]['status']==='pending','ambiguous attachment stays pending');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900026'),$sourceAt);
[$c,$r]=fixture('900026');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,65,$r[0]['url']);
$GLOBALS['media_options'][Media::ENABLED_OPTION]=false;
ck(Media::funnelImages([$identity],$now)[$identity]['status']==='pending'
    &&$db->attachmentQueries===0,'disabled media stays pending without lookup');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900027'),$sourceAt);
[$c,$r]=fixture('900027');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,66,$r[0]['url']);
$db->campaigns[0]['ignored']=1;
ck(Media::funnelImages([$identity],$now)[$identity]['status']==='pending'
    &&$db->attachmentQueries===0,'ignored campaign stays pending without lookup');

$db=freshDb();$pageIds=[];
for ($i=0;$i<8;$i++) {
    $external=(string)(900030+$i);
    [$pageIdentity,$payloadJson]=seedLatest($db,observationPayload($external),$sourceAt);
    [$pageCampaign,$pageRefs]=fixture($external);
    Media::persist($pageCampaign,$pageRefs);
    seedAttachment($db,100+$i,$pageRefs[0]['url']);
    $pageIds[]=$pageIdentity;
}
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$pageCampaign['campaign_id'];
$seam=Media::funnelImages($pageIds,$now);
ck(count(array_filter($seam,static fn($entry)=>$entry['status']==='available'))===8,'every identity of the page resolves');
ck($db->attachmentQueries===1,'one attachment lookup for the whole page, not one per card');
echo "Media local resolver seam integration PASS\n";

// --- A complete detail with no usable image is archived as no_disponible and read via LEFT JOIN.
$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900010'),$sourceAt);
[$c,$r]=fixture('900010','1',0,0,['state'=>'no_disponible','bytes'=>0]);
Media::persist($c,[]);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
$page=Media::readPage([$identity],$now);
ck($page['products'][$identity]['state']==='no_disponible'&&$page['products'][$identity]['refs']===[],'no_disponible campaign read');
ck(Media::funnelImages([$identity],$now)[$identity]['status']==='unavailable','seam unavailable without images');
echo "Media no_disponible campaign read PASS\n";

// --- Funnel filter provider `bakata_funnel_product_images` (contract v3.3).
// Registration is inert outside WordPress and while media is disabled; the
// callback itself is fail-closed and never throws to the UI.
$GLOBALS['media_filters']=[];
$GLOBALS['media_options']=[Media::ENABLED_OPTION=>false];
Media::register();
ck($GLOBALS['media_filters']===[],'provider does not register the filter when media is disabled');
$db=freshDb();
$GLOBALS['media_filters']=[];
Media::register();
ck(count($GLOBALS['media_filters'])===1,'provider registers exactly one filter when media is enabled');
ck($GLOBALS['media_filters'][0]['hook']==='bakata_funnel_product_images','provider filter name is canonical');
ck($GLOBALS['media_filters'][0]['callback']===[Media::class,'funnelFilter'],'provider filter callback');
ck($GLOBALS['media_filters'][0]['priority']===10&&$GLOBALS['media_filters'][0]['accepted_args']===2,
    'provider filter priority and arity');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900040'),$sourceAt);
[$c,$r]=fixture('900040');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,70,$r[0]['url']);seedAttachment($db,71,$r[1]['url']);
$GLOBALS['media_filters']=[];
Media::register();
$provider=$GLOBALS['media_filters'][0]['callback'];
$result=call_user_func($provider,[],[$identity]);
ck($result[$identity]['status']==='available'&&$result[$identity]['main']==='70'
    &&$result[$identity]['gallery']===['71']&&$result[$identity]['alt']==='',
    'provider returns available with the synthetic attachment id');
ck(!str_contains((string)$result[$identity]['main'],'://'),'provider never returns a remote URL');
ck(array_keys($result[$identity])===['status','main','gallery','alt'],'provider entry has exactly four keys');
$absent=str_repeat('d',64);
$result=Media::funnelFilter([],[$absent]);
ck($result[$absent]===['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>''],
    'absent identity stays pending');
$sentinel=['keep'=>['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>'']];
$joinsBefore=$db->joinQueries;
$result=Media::funnelFilter([],['nope',str_repeat('A',64),str_repeat('a',63),str_repeat('g',64),'',
    123,null,true,[],$identity,$identity]);
ck(array_keys($result)===[$identity],'invalid identities are ignored and duplicates collapse');
ck($result[$identity]['status']==='available','valid identity beside invalid ones still resolves');
ck(Media::funnelFilter($sentinel,'not-a-list')===$sentinel,'non-array identities return the input unchanged');
ck(Media::funnelFilter($sentinel,null)===$sentinel,'null identities return the input unchanged');
$joinsBefore=$db->joinQueries;
ck(Media::funnelFilter($sentinel,[])===$sentinel&&$db->joinQueries===$joinsBefore,
    'empty identities return the input without querying');
ck(Media::funnelFilter($sentinel,['invalid'])===$sentinel&&$db->joinQueries===$joinsBefore,
    'identities with no canonical value return the input without querying');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900042'),$sourceAt);
[$c,$r]=fixture('900042');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,72,$r[0]['url']);
$joinsBefore=$db->joinQueries;$attachmentsBefore=$db->attachmentQueries;
$GLOBALS['media_options'][Media::ENABLED_OPTION]=false;
ck(Media::funnelFilter($sentinel,[$identity])===$sentinel,'disabled media returns the input unchanged');
ck($db->joinQueries===$joinsBefore&&$db->attachmentQueries===$attachmentsBefore,
    'disabled media does not query');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900043'),$sourceAt);
[$c,$r]=fixture('900043');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,73,$r[0]['url']);seedAttachment($db,74,$r[0]['url']);
$result=Media::funnelFilter([],[$identity]);
ck($result[$identity]===['status'=>'pending','main'=>null,'gallery'=>[],'alt'=>''],
    'ambiguous attachment stays pending through the provider');
ck(Media::localAudit()['ambiguous']===1,'ambiguity through the provider is audited');

$db=freshDb();$pageIds=[];$lastCampaign=null;
for ($i=0;$i<12;$i++) {
    $external=(string)(910010+$i);
    [$pageIdentity,$payloadJson]=seedLatest($db,observationPayload($external),$sourceAt);
    [$pageCampaign,$pageRefs]=fixture($external);
    Media::persist($pageCampaign,$pageRefs);$lastCampaign=$pageCampaign;
    seedAttachment($db,200+$i,$pageRefs[0]['url']);
    $pageIds[]=$pageIdentity;
}
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$lastCampaign['campaign_id'];
$joinsBefore=$db->joinQueries;$attachmentsBefore=$db->attachmentQueries;
$result=Media::funnelFilter([],$pageIds);
ck(count($result)===12&&count(array_filter($result,static fn($entry)=>$entry['status']==='available'))===12,
    'every identity of a large page resolves through the provider');
ck($db->joinQueries===$joinsBefore+1,'provider performs one batched media read per page');
ck($db->attachmentQueries===$attachmentsBefore+1,'provider performs one attachment lookup per page');
foreach ($result as $entry)
    ck(array_keys($entry)===['status','main','gallery','alt'],'large page entries keep the four-key shape');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900051'),$sourceAt);
[$c,$r]=fixture('900051','1',0,0,['state'=>'no_disponible','bytes'=>0]);
Media::persist($c,[]);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
$result=Media::funnelFilter([],[$identity]);
ck($result[$identity]===['status'=>'unavailable','main'=>null,'gallery'=>[],'alt'=>''],
    'no_disponible identity is unavailable through the provider with exactly four keys');

$db=freshDb();[$identity,$payloadJson]=seedLatest($db,observationPayload('900050'),$sourceAt);
[$c,$r]=fixture('900050');
Media::persist($c,$r);
$GLOBALS['media_options'][Media::ACTIVE_CAMPAIGN_OPTION]=$c['campaign_id'];
seedAttachment($db,80,$r[0]['url']);
$db->failJoin=true;
ck(Media::funnelFilter($sentinel,[$identity])===$sentinel,
    'database error returns the original input instead of throwing');
$db->failJoin=false;
echo "Media funnel filter provider register, fail-closed and batching PASS\n";

// --- Quality and archive are fail-closed for any media/v3 payload (Rule A).
$v2Payload=json_encode(observationPayload('96'),JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
$v3=observationPayload('96');$v3['images']=['state'=>'available','origin'=>'detail-v2',
    'observed_at'=>$detailAt,'entries'=>[]];$v3['images_truncated']=false;
$v3Payload=json_encode($v3,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
$qualityRow=static fn(string $payload): array=>['identity'=>hash('sha256',json_encode(['bakata.store','96'],JSON_THROW_ON_ERROR)),
    'payload'=>$payload,'digest'=>hash('sha256',$payload),'observed_at'=>$sourceAt];
ck(Quality::report([$qualityRow($v2Payload)],$now)['products']===1,'v2 quality accepted');
expectThrow(static fn()=>Quality::report([$qualityRow($v3Payload)],$now),\RuntimeException::class,'Invalid payload schema','v3 quality rejected');
$extra=observationPayload('96');$extra['unexpected']='x';
$extraPayload=json_encode($extra,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
expectThrow(static fn()=>Quality::report([$qualityRow($extraPayload)],$now),\RuntimeException::class,'Invalid payload schema','extra key quality rejected');
$badSupplier=observationPayload('96');$badSupplier['supplier_store_id']='0';
$badSupplierPayload=json_encode($badSupplier,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
expectThrow(static fn()=>Quality::report([$qualityRow($badSupplierPayload)],$now),\RuntimeException::class,'Invalid supplier store','invalid supplier quality rejected');

$db=freshDb();seedLatest($db,$v3,$sourceAt);
expectThrow(static fn()=>Panel::archivedCandidateRow('96'),\RuntimeException::class,'Archive schema','v3 archive rejected');
$db=freshDb();seedLatest($db,observationPayload('97'),$sourceAt);
$archived=Panel::archivedCandidateRow('97');
ck(is_array($archived)&&$archived['external_id']==='97'&&!array_key_exists('images',$archived),'v2 archive still returns nine fields');
$exportRow=['identity'=>hash('sha256',json_encode(['bakata.store','96'],JSON_THROW_ON_ERROR)),
    'observed_at'=>$sourceAt,'digest'=>hash('sha256',$v3Payload),'payload'=>$v3Payload];
expectThrow(static fn()=>Export::encode([$exportRow],$now),\InvalidArgumentException::class,'Fields','v3 export rejected');
echo "Media fail-closed Quality, archive and export routes PASS\n";

echo "Visible catalog media sidecar contracts PASS (".$GLOBALS['media_assertions']." assertions)\n";
