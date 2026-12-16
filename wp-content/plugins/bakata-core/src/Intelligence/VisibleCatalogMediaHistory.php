<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Offline historical export prep for the media sidecar (contract v3.3, D-5).
 *
 * Builds a private local bundle for ONE historical (ignored=1) campaign so a
 * later, separately authorized step can archive it to private storage and
 * verify recovery. This class never uploads, deletes, purges, mutates the
 * source sidecar, reads credentials, or touches a network: the eventual
 * object-storage destination is an explicit null placeholder that only a
 * future authorization may declare. Rollback stays the `ignored` flag.
 */
final class VisibleCatalogMediaHistory
{
    public const SCHEMA='bakata-media-history-bundle-v1';
    public const TOOL_VERSION='bakata-media-history-export-v1';
    public const DESTINATION_STATUS='not_declared_requires_separate_authorization';

    public const MAX_ROWS=VisibleCatalogMedia::MAX_ROWS;
    public const MAX_BYTES=VisibleCatalogMedia::MAX_BYTES;
    /** 90% of 200.000 rows / 64 MiB: export stops here, before exporting more. */
    public const STOP_ROWS=180000;
    public const STOP_BYTES=60397977;
    public const CAMPAIGN_ROW_BYTES=VisibleCatalogMedia::CAMPAIGN_ROW_BYTES;

    /** Closed export shape for one reference line (no payload, no PII fields). */
    public const REFERENCE_EXPORT_FIELDS=['campaign_id','identity','position','url','url_sha256','host','source','role','supplier_store_id','observed_at'];
    /** Closed export shape for one campaign line: the full campaign row. */
    public const CAMPAIGN_EXPORT_FIELDS=['campaign_schema','media_schema','campaign_id','identity','external_id','plane','supplier_store_id','state','request_digest','detail_digest','detail_at','source_observed_at','attempts','next_attempt_at','parked','last_error_code','refs_count','bytes','truncated','truncation_reason','ignored','updated_at'];
    public const BUNDLE_FILES=['campaigns.ndjson','manifest.json','references.ndjson','checksums.sha256'];

    private const MANIFEST_KEYS=['schema','tool_version','prepared_at','campaign_id','historical_ignored','source_observed_at','counts','bytes','capacity','origin','files','aggregate_sha256','destination','manifest_sha256'];

    private static function canonicalJson(mixed $value): string
    {
        return json_encode($value,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
    }

    private static function hex(mixed $value): bool
    {
        return is_string($value)&&preg_match('/\A[a-f0-9]{64}\z/D',$value)===1;
    }

    private static function stamp(mixed $value): bool
    {
        if (!is_string($value)||preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$value)!==1) return false;
        $at=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$value,new \DateTimeZone('UTC'));
        return $at!==false&&$at->format('Y-m-d\TH:i:s.v\Z')===$value;
    }

    private static function supplier(mixed $value): bool
    {
        return is_string($value)&&preg_match('/\A[1-9][0-9]{0,9}\z/D',$value)===1;
    }

    private static function intLike(mixed $value): mixed
    {
        return is_string($value)&&preg_match('/\A[0-9]{1,10}\z/D',$value)===1?(int)$value:$value;
    }

    /** wpdb returns numeric columns as strings; validators require ints. */
    public static function normalizeCampaign(array $row): array
    {
        foreach (['attempts','parked','refs_count','bytes','truncated','ignored'] as $key)
            if (array_key_exists($key,$row)) $row[$key]=self::intLike($row[$key]);
        return $row;
    }

    public static function normalizeReference(array $row): array
    {
        foreach (['position','ignored'] as $key)
            if (array_key_exists($key,$row)) $row[$key]=self::intLike($row[$key]);
        return $row;
    }

    /** Accounted sidecar usage: every physical row counts, ignored included. */
    public static function sidecarTotals(array $campaigns,array $references): array
    {
        $bytes=self::CAMPAIGN_ROW_BYTES*count($campaigns);
        foreach ($references as $ref) {
            $url=is_array($ref)?($ref['url']??null):null;
            if (!is_string($url)) throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
            $bytes+=strlen($url);
        }
        return ['rows'=>count($campaigns)+count($references),'bytes'=>$bytes];
    }

    /** Hard stop at 90% of rows or bytes, whichever arrives first. */
    public static function assertCapacity(array $totals): void
    {
        $rows=$totals['rows']??null;$bytes=$totals['bytes']??null;
        if (!is_int($rows)||!is_int($bytes)||$rows<0||$bytes<0)
            throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
        if ($rows>=self::STOP_ROWS||$bytes>=self::STOP_BYTES)
            throw new \InvalidArgumentException('STOP-MEDIA-CAPACITY');
    }

    /**
     * Selects the single historical campaign to export. With no explicit id,
     * exactly one distinct all-ignored campaign must exist; ambiguity fails.
     */
    public static function selectCampaign(array $campaigns,?string $campaignId): string
    {
        $byCampaign=[];
        foreach ($campaigns as $row) {
            if (!is_array($row)) throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
            $row=self::normalizeCampaign($row);
            $id=$row['campaign_id']??null;
            if (!self::hex($id)) throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
            $byCampaign[$id][]=$row;
        }
        if ($byCampaign===[]) throw new \InvalidArgumentException('STOP-HISTORY-NOT-FOUND');
        if ($campaignId!==null) {
            if (!self::hex($campaignId)||!isset($byCampaign[$campaignId]))
                throw new \InvalidArgumentException('STOP-HISTORY-NOT-FOUND');
            foreach ($byCampaign[$campaignId] as $row)
                if (($row['ignored']??null)!==1)
                    throw new \InvalidArgumentException('STOP-HISTORY-NOT-IGNORED');
            return $campaignId;
        }
        $candidates=[];
        foreach ($byCampaign as $id=>$rows) {
            $allIgnored=true;
            foreach ($rows as $row) if (($row['ignored']??null)!==1) {$allIgnored=false;break;}
            if ($allIgnored) $candidates[]=$id;
        }
        if ($candidates===[]) throw new \InvalidArgumentException('STOP-HISTORY-NOT-IGNORED');
        if (count($candidates)>1) throw new \InvalidArgumentException('STOP-HISTORY-AMBIGUOUS');
        return $candidates[0];
    }

    private static function originDigests(array $campaigns,array $references): array
    {
        $refHashes=[];$detailDigests=[];$campaignDigestRows=[];
        foreach ($references as $ref) $refHashes[]=$ref['url_sha256'];
        foreach ($campaigns as $campaign) {
            $detailDigests[]=$campaign['detail_digest'];
            $campaignDigestRows[]=[
                'campaign_id'=>$campaign['campaign_id'],'identity'=>$campaign['identity'],
                'external_id'=>$campaign['external_id'],'supplier_store_id'=>$campaign['supplier_store_id'],
                'state'=>$campaign['state'],'request_digest'=>$campaign['request_digest'],
                'detail_digest'=>$campaign['detail_digest'],'detail_at'=>$campaign['detail_at'],
                'source_observed_at'=>$campaign['source_observed_at'],'refs_count'=>$campaign['refs_count'],
                'bytes'=>$campaign['bytes'],'truncated'=>$campaign['truncated'],
                'truncation_reason'=>$campaign['truncation_reason'],'ignored'=>$campaign['ignored'],
                'updated_at'=>$campaign['updated_at'],
            ];
        }
        return [
            'references_sha256'=>hash('sha256',self::canonicalJson($refHashes)),
            'campaigns_sha256'=>hash('sha256',self::canonicalJson($campaignDigestRows)),
            'detail_digests_sha256'=>hash('sha256',self::canonicalJson($detailDigests)),
        ];
    }

    private static function aggregateFor(array $hashesByName): string
    {
        ksort($hashesByName);
        $body='';
        foreach ($hashesByName as $name=>$hash) $body.=$hash.'  '.$name."\n";
        return hash('sha256',$body);
    }

    private static function ndjson(array $rows): string
    {
        $out='';
        foreach ($rows as $row) $out.=self::canonicalJson($row)."\n";
        return $out;
    }

    private static function lineCount(string $content): int
    {
        return $content==='' ? 0 : substr_count($content,"\n");
    }

    /**
     * Builds the bundle contents in memory. Pure: reads no database, writes
     * no file, touches no network. $totals is the whole-sidecar accounted
     * usage used for the 90% stop check.
     */
    public static function buildBundle(array $allCampaigns,array $allReferences,?string $campaignId,
        string $preparedAt,array $totals): array
    {
        if (!self::stamp($preparedAt)) throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        self::assertCapacity($totals);
        $campaignId=self::selectCampaign($allCampaigns,$campaignId);

        $campaigns=[];
        $seenIdentities=[];
        foreach ($allCampaigns as $row) {
            if (!is_array($row)) throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
            $row=self::normalizeCampaign($row);
            if (($row['campaign_id']??null)!==$campaignId) continue;
            if (($row['ignored']??null)!==1) throw new \InvalidArgumentException('STOP-HISTORY-NOT-IGNORED');
            $row=VisibleCatalogMedia::validateCampaign($row);
            $identity=$row['identity'];
            if (isset($seenIdentities[$identity])) throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
            $seenIdentities[$identity]=true;
            $campaigns[]=$row;
        }
        if ($campaigns===[]) throw new \InvalidArgumentException('STOP-HISTORY-NOT-FOUND');

        $referencesByIdentity=[];
        $references=[];
        foreach ($allReferences as $row) {
            if (!is_array($row)) throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');
            $row=self::normalizeReference($row);
            if (($row['campaign_id']??null)!==$campaignId) continue;
            if (($row['ignored']??null)!==1) throw new \InvalidArgumentException('STOP-HISTORY-NOT-IGNORED');
            $row=VisibleCatalogMedia::validateReference($row);
            $referencesByIdentity[$row['identity']][]=$row;
            $references[]=$row;
        }
        foreach ($referencesByIdentity as $identity=>$unused)
            if (!isset($seenIdentities[$identity]))
                throw new \InvalidArgumentException('STOP-HISTORY-SOURCE');

        usort($campaigns,static fn(array $a,array $b): int=>$a['identity']<=>$b['identity']);
        usort($references,static fn(array $a,array $b): int
            =>[$a['identity'],$a['position']]<=>[$b['identity'],$b['position']]);

        foreach ($campaigns as $campaign) {
            $refs=$referencesByIdentity[$campaign['identity']]??[];
            usort($refs,static fn(array $a,array $b): int=>$a['position']<=>$b['position']);
            VisibleCatalogMedia::validateSet($campaign,array_values($refs));
        }

        $exportedCampaigns=[];
        foreach ($campaigns as $campaign) {
            $line=[];
            foreach (self::CAMPAIGN_EXPORT_FIELDS as $field) $line[$field]=$campaign[$field];
            $exportedCampaigns[]=$line;
        }
        $exportedReferences=[];
        $urlBytes=0;
        foreach ($references as $ref) {
            $urlBytes+=strlen($ref['url']);
            $line=[];
            foreach (self::REFERENCE_EXPORT_FIELDS as $field) $line[$field]=$ref[$field];
            $exportedReferences[]=$line;
        }

        $campaignsContent=self::ndjson($exportedCampaigns);
        $referencesContent=self::ndjson($exportedReferences);
        $campaignHashes=[
            'campaigns.ndjson'=>hash('sha256',$campaignsContent),
            'references.ndjson'=>hash('sha256',$referencesContent),
        ];
        $stamps=array_column($campaigns,'source_observed_at');
        $campaignRows=count($exportedCampaigns);

        $manifest=[
            'schema'=>self::SCHEMA,
            'tool_version'=>self::TOOL_VERSION,
            'prepared_at'=>$preparedAt,
            'campaign_id'=>$campaignId,
            'historical_ignored'=>true,
            'source_observed_at'=>['min'=>min($stamps),'max'=>max($stamps)],
            'counts'=>[
                'campaign_rows'=>$campaignRows,
                'reference_rows'=>count($exportedReferences),
                'identities'=>count($seenIdentities),
            ],
            'bytes'=>[
                'reference_url_bytes'=>$urlBytes,
                'campaign_row_bytes'=>self::CAMPAIGN_ROW_BYTES*$campaignRows,
                'accounted_bytes'=>$urlBytes+self::CAMPAIGN_ROW_BYTES*$campaignRows,
            ],
            'capacity'=>[
                'sidecar_rows'=>$totals['rows'],
                'sidecar_bytes'=>$totals['bytes'],
                'stop_rows'=>self::STOP_ROWS,
                'stop_bytes'=>self::STOP_BYTES,
                'max_rows'=>self::MAX_ROWS,
                'max_bytes'=>self::MAX_BYTES,
            ],
            'origin'=>self::originDigests($exportedCampaigns,$exportedReferences),
            'files'=>[
                'campaigns.ndjson'=>['sha256'=>$campaignHashes['campaigns.ndjson'],'bytes'=>strlen($campaignsContent),'lines'=>$campaignRows],
                'references.ndjson'=>['sha256'=>$campaignHashes['references.ndjson'],'bytes'=>strlen($referencesContent),'lines'=>count($exportedReferences)],
            ],
            'aggregate_sha256'=>self::aggregateFor($campaignHashes),
            'destination'=>['s3'=>null,'status'=>self::DESTINATION_STATUS],
        ];
        $manifest['manifest_sha256']=hash('sha256',self::canonicalJson($manifest));
        $manifestContent=json_encode($manifest,JSON_THROW_ON_ERROR|JSON_PRETTY_PRINT|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES)."\n";

        $checksumHashes=$campaignHashes;
        $checksumHashes['manifest.json']=hash('sha256',$manifestContent);
        ksort($checksumHashes);
        $checksums='';
        foreach ($checksumHashes as $name=>$hash) $checksums.=$hash.'  '.$name."\n";

        return [
            'manifest'=>$manifest,
            'files'=>[
                'campaigns.ndjson'=>$campaignsContent,
                'manifest.json'=>$manifestContent,
                'references.ndjson'=>$referencesContent,
                'checksums.sha256'=>$checksums,
            ],
        ];
    }

    /** Writes a built bundle as private local files; refuses any overwrite. */
    public static function writeBundle(array $bundle,string $outDir): void
    {
        $files=$bundle['files']??null;
        if (!is_array($files)||$outDir===''||str_contains($outDir,'://'))
            throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        $expected=self::BUNDLE_FILES;sort($expected);
        $actual=array_keys($files);sort($actual);
        if ($actual!==$expected) throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        if (file_exists($outDir)&&!is_dir($outDir))
            throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        if (!is_dir($outDir)&&!mkdir($outDir,0700,true)&&!is_dir($outDir))
            throw new \RuntimeException('STOP-HISTORY-WRITE');
        foreach (self::BUNDLE_FILES as $name)
            if (file_exists($outDir.'/'.$name))
                throw new \InvalidArgumentException('STOP-HISTORY-EXISTS');
        foreach (['campaigns.ndjson','references.ndjson','manifest.json','checksums.sha256'] as $name) {
            $path=$outDir.'/'.$name;
            if (file_put_contents($path,(string)$files[$name],LOCK_EX)===false)
                throw new \RuntimeException('STOP-HISTORY-WRITE');
            chmod($path,0600);
        }
    }

    private static function readFileStrict(string $path): string
    {
        if (!is_file($path)) throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $content=file_get_contents($path);
        if ($content===false) throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        return $content;
    }

    private static function parseNdjson(string $content,array $expectedKeys): array
    {
        if ($content==='') return [];
        if (!str_ends_with($content,"\n")||str_contains($content,"\n\n"))
            throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $rows=[];
        foreach (explode("\n",substr($content,0,-1)) as $line) {
            if ($line==='') throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
            try {$row=json_decode($line,true,12,JSON_THROW_ON_ERROR);} catch (\JsonException) {
                throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
            }
            if (!is_array($row)||array_keys($row)!==$expectedKeys)
                throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
            $rows[]=$row;
        }
        return $rows;
    }

    private static function exactKeys(mixed $value,array $expected): void
    {
        if (!is_array($value)||array_keys($value)!==$expected) throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');
    }

    private static function validateExportedReference(array $row,string $campaignId): void
    {
        if (!self::hex($row['campaign_id']??null)||$row['campaign_id']!==$campaignId
            ||!self::hex($row['identity']??null)
            ||!is_int($row['position']??null)||$row['position']<0||$row['position']>=VisibleCatalogMedia::MAX_REFS
            ||!is_string($row['url']??null)||!self::supplier($row['supplier_store_id']??null)
            ||!self::stamp($row['observed_at']??null))
            throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        try {$host=VisibleCatalogMedia::validateUrl($row['url']);}
        catch (\InvalidArgumentException) {throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');}
        if (!self::hex($row['url_sha256']??null)
            ||!hash_equals(hash('sha256',$row['url']),(string)$row['url_sha256'])
            ||($row['host']??null)!==VisibleCatalogMedia::HOSTS[$host]
            ||!in_array($row['source']??null,VisibleCatalogMedia::SOURCES,true)
            ||!in_array($row['role']??null,VisibleCatalogMedia::ROLES,true))
            throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
    }

    /**
     * Reimports a bundle into a disposable in-memory fixture and compares
     * counts, bytes and hashes against the manifest. Fail-closed on any
     * missing/extra row, changed hash or altered manifest. Never reads or
     * writes the source sidecar.
     */
    public static function verifyBundle(string $bundleDir): array
    {
        if ($bundleDir===''||str_contains($bundleDir,'://')||!is_dir($bundleDir))
            throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $entries=scandir($bundleDir);
        if ($entries===false) throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $entries=array_values(array_diff($entries,['.','..']));sort($entries);
        $expectedFiles=self::BUNDLE_FILES;sort($expectedFiles);
        if ($entries!==$expectedFiles) throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE-FILES');
        foreach ($expectedFiles as $name)
            if (!is_file($bundleDir.'/'.$name)) throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE-FILES');

        $contents=[];
        foreach ($expectedFiles as $name) $contents[$name]=self::readFileStrict($bundleDir.'/'.$name);

        try {$manifest=json_decode($contents['manifest.json'],true,12,JSON_THROW_ON_ERROR);}
        catch (\JsonException) {throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');}
        if (!is_array($manifest)) throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');
        self::exactKeys($manifest,self::MANIFEST_KEYS);
        self::exactKeys($manifest['source_observed_at']??[],['min','max']);
        self::exactKeys($manifest['counts']??[],['campaign_rows','reference_rows','identities']);
        self::exactKeys($manifest['bytes']??[],['reference_url_bytes','campaign_row_bytes','accounted_bytes']);
        self::exactKeys($manifest['capacity']??[],['sidecar_rows','sidecar_bytes','stop_rows','stop_bytes','max_rows','max_bytes']);
        self::exactKeys($manifest['origin']??[],['references_sha256','campaigns_sha256','detail_digests_sha256']);
        self::exactKeys($manifest['files']??[],['campaigns.ndjson','references.ndjson']);
        foreach (['campaigns.ndjson','references.ndjson'] as $name)
            self::exactKeys($manifest['files'][$name]??[],['sha256','bytes','lines']);
        self::exactKeys($manifest['destination']??[],['s3','status']);
        if (($manifest['schema']??null)!==self::SCHEMA
            ||($manifest['tool_version']??null)!==self::TOOL_VERSION
            ||!self::hex($manifest['campaign_id']??null)
            ||($manifest['historical_ignored']??null)!==true
            ||!self::stamp($manifest['prepared_at']??null)
            ||($manifest['destination']??null)!==['s3'=>null,'status'=>self::DESTINATION_STATUS])
            throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');
        foreach (['aggregate_sha256','manifest_sha256'] as $key)
            if (!self::hex($manifest[$key]??null)) throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');
        $manifestBody=$manifest;unset($manifestBody['manifest_sha256']);
        if (!hash_equals(hash('sha256',self::canonicalJson($manifestBody)),(string)$manifest['manifest_sha256']))
            throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');
        if (($manifest['capacity']['stop_rows']??null)!==self::STOP_ROWS
            ||($manifest['capacity']['stop_bytes']??null)!==self::STOP_BYTES
            ||($manifest['capacity']['max_rows']??null)!==self::MAX_ROWS
            ||($manifest['capacity']['max_bytes']??null)!==self::MAX_BYTES)
            throw new \InvalidArgumentException('STOP-HISTORY-MANIFEST');
        self::assertCapacity([
            'rows'=>$manifest['capacity']['sidecar_rows']??null,
            'bytes'=>$manifest['capacity']['sidecar_bytes']??null]);

        $checksumContent=$contents['checksums.sha256'];
        if ($checksumContent===''||!str_ends_with($checksumContent,"\n"))
            throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $checksumHashes=[];
        foreach (explode("\n",substr($checksumContent,0,-1)) as $line) {
            if (preg_match('/\A([a-f0-9]{64})  ([a-z0-9._-]+)\z/D',$line,$m)!==1
                ||isset($checksumHashes[$m[2]]))
                throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
            $checksumHashes[$m[2]]=$m[1];
        }
        $expectedChecksumNames=['campaigns.ndjson','manifest.json','references.ndjson'];sort($expectedChecksumNames);
        $actualChecksumNames=array_keys($checksumHashes);sort($actualChecksumNames);
        if ($actualChecksumNames!==$expectedChecksumNames)
            throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        foreach ($checksumHashes as $name=>$hash)
            if (!hash_equals($hash,hash('sha256',$contents[$name])))
                throw new \InvalidArgumentException('STOP-HISTORY-HASH');

        foreach (['campaigns.ndjson','references.ndjson'] as $name) {
            $meta=$manifest['files'][$name];
            if (($meta['sha256']??null)!==hash('sha256',$contents[$name])
                ||($meta['bytes']??null)!==strlen($contents[$name])
                ||($meta['lines']??null)!==self::lineCount($contents[$name]))
                throw new \InvalidArgumentException('STOP-HISTORY-HASH');
        }
        $aggregateHashes=[
            'campaigns.ndjson'=>hash('sha256',$contents['campaigns.ndjson']),
            'references.ndjson'=>hash('sha256',$contents['references.ndjson']),
        ];
        if (!hash_equals(self::aggregateFor($aggregateHashes),(string)$manifest['aggregate_sha256']))
            throw new \InvalidArgumentException('STOP-HISTORY-HASH');

        $importedCampaigns=[];
        foreach (self::parseNdjson($contents['campaigns.ndjson'],self::CAMPAIGN_EXPORT_FIELDS) as $row) {
            try {$row=VisibleCatalogMedia::validateCampaign($row);}
            catch (\InvalidArgumentException) {throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');}
            if ($row['campaign_id']!==$manifest['campaign_id']||$row['ignored']!==1)
                throw new \InvalidArgumentException('STOP-HISTORY-NOT-IGNORED');
            $importedCampaigns[]=$row;
        }
        $importedReferences=[];
        foreach (self::parseNdjson($contents['references.ndjson'],self::REFERENCE_EXPORT_FIELDS) as $row) {
            self::validateExportedReference($row,(string)$manifest['campaign_id']);
            $importedReferences[]=$row;
        }
        usort($importedCampaigns,static fn(array $a,array $b): int=>$a['identity']<=>$b['identity']);
        usort($importedReferences,static fn(array $a,array $b): int
            =>[$a['identity'],$a['position']]<=>[$b['identity'],$b['position']]);

        $refsByIdentity=[];
        foreach ($importedReferences as $ref) $refsByIdentity[$ref['identity']][]=$ref;
        foreach ($refsByIdentity as $identity=>$unused)
            if (!in_array($identity,array_column($importedCampaigns,'identity'),true))
                throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $urlBytes=0;
        foreach ($importedReferences as $ref) $urlBytes+=strlen($ref['url']);
        foreach ($importedCampaigns as $campaign) {
            $refs=$refsByIdentity[$campaign['identity']]??[];
            usort($refs,static fn(array $a,array $b): int=>$a['position']<=>$b['position']);
            $positions=array_column($refs,'position');
            $bytes=0;
            foreach ($refs as $ref) {
                $bytes+=strlen($ref['url']);
                if ($ref['supplier_store_id']!==$campaign['supplier_store_id'])
                    throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
            }
            if (count($refs)!==$campaign['refs_count']||$bytes!==$campaign['bytes']
                ||$positions!==($positions===[]?[]:range(0,count($positions)-1)))
                throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        }

        $identities=array_values(array_unique(array_column($importedCampaigns,'identity')));
        $stamps=array_column($importedCampaigns,'source_observed_at');
        if ($importedCampaigns===[]) throw new \InvalidArgumentException('STOP-HISTORY-BUNDLE');
        $expectedCounts=[
            'campaign_rows'=>count($importedCampaigns),
            'reference_rows'=>count($importedReferences),
            'identities'=>count($identities),
        ];
        $expectedBytes=[
            'reference_url_bytes'=>$urlBytes,
            'campaign_row_bytes'=>self::CAMPAIGN_ROW_BYTES*count($importedCampaigns),
            'accounted_bytes'=>$urlBytes+self::CAMPAIGN_ROW_BYTES*count($importedCampaigns),
        ];
        if (($manifest['counts']??null)!==$expectedCounts||($manifest['bytes']??null)!==$expectedBytes
            ||($manifest['source_observed_at']??null)!==['min'=>min($stamps),'max'=>max($stamps)]
            ||($manifest['origin']??null)!==self::originDigests($importedCampaigns,$importedReferences))
            throw new \InvalidArgumentException('STOP-HISTORY-MISMATCH');

        return [
            'ok'=>true,
            'campaign_id'=>$manifest['campaign_id'],
            'counts'=>$expectedCounts,
            'bytes'=>$expectedBytes,
            'aggregate_sha256'=>$manifest['aggregate_sha256'],
            'manifest_sha256'=>$manifest['manifest_sha256'],
            'imported_campaigns'=>$importedCampaigns,
            'imported_references'=>$importedReferences,
        ];
    }

    /**
     * Parses CLI tokens. Only offline local modes exist: export-to-local
     * bundle (dry-run by default) and --verify. Any upload/delete/purge/
     * execute/network flag is a hard, sanitized stop.
     */
    public static function parseCliArgs(array $tokens): array
    {
        $parsed=['dry_run'=>true,'out'=>null,'verify'=>null,'campaign_id'=>null,'fixture'=>null,'prepared_at'=>null,'help'=>false];
        $valueOptions=['--out'=>'out','--verify'=>'verify','--campaign-id'=>'campaign_id','--fixture'=>'fixture','--prepared-at'=>'prepared_at'];
        $count=count($tokens);
        for ($i=0;$i<$count;$i++) {
            $token=$tokens[$i]??null;
            if (!is_string($token)||$token==='')
                throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
            if ($token==='--dry-run') continue;
            if ($token==='--help'||$token==='-h') {$parsed['help']=true;continue;}
            if (preg_match('/\A--(upload|delete|purge|erase|remove|publish|execute|no-dry-run|s3|aws|network|put|sync|import)(=|\z)/',$token)===1
                ||str_contains($token,'://'))
                throw new \InvalidArgumentException('STOP-HISTORY-OFFLINE-ONLY');
            $option=$token;$inlineValue=null;
            if (str_contains($token,'=')) [$option,$inlineValue]=explode('=',$token,2);
            if (!isset($valueOptions[$option]))
                throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
            if ($inlineValue!==null&&$inlineValue!=='') $value=$inlineValue;
            elseif ($inlineValue==='' ) throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
            else {
                $value=$tokens[++$i]??null;
                if (!is_string($value)||$value===''||str_starts_with($value,'--'))
                    throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
            }
            if (str_contains($value,'://'))
                throw new \InvalidArgumentException('STOP-HISTORY-OFFLINE-ONLY');
            $key=$valueOptions[$option];
            if ($parsed[$key]!==null) throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
            $parsed[$key]=$value;
        }
        if ($parsed['campaign_id']!==null&&!self::hex($parsed['campaign_id']))
            throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        if ($parsed['prepared_at']!==null&&!self::stamp($parsed['prepared_at']))
            throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        if ($parsed['verify']!==null&&($parsed['out']!==null||$parsed['fixture']!==null||$parsed['campaign_id']!==null||$parsed['prepared_at']!==null))
            throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        return $parsed;
    }

    private static function wpdbTable(string $suffix): string
    {
        global $wpdb;
        if (!is_object($wpdb)||!isset($wpdb->prefix)||!is_string($wpdb->prefix))
            throw new \RuntimeException('STOP-HISTORY-NO-SOURCE');
        $name=$wpdb->prefix.'bakata_visible_catalog_media'.$suffix;
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$name))
            throw new \RuntimeException('STOP-HISTORY-NO-SOURCE');
        return $name;
    }

    /** Read-only: every campaign row in the sidecar (fixture wpdb in tests). */
    public static function readCampaignsFromWpdb(): array
    {
        global $wpdb;
        if (!is_object($wpdb)||!method_exists($wpdb,'get_results')||!method_exists($wpdb,'prepare'))
            throw new \RuntimeException('STOP-HISTORY-NO-SOURCE');
        $table=self::wpdbTable('_campaign');
        $sql="SELECT campaign_schema,media_schema,campaign_id,identity,external_id,plane,supplier_store_id,state,request_digest,detail_digest,detail_at,source_observed_at,attempts,next_attempt_at,parked,last_error_code,refs_count,bytes,truncated,truncation_reason,ignored,updated_at FROM `$table` ORDER BY identity ASC";
        $rows=$wpdb->get_results($sql,ARRAY_A);
        if (!is_array($rows)||($wpdb->last_error??'')!=='')
            throw new \RuntimeException('STOP-HISTORY-SOURCE');
        $out=[];
        foreach ($rows as $row) {
            if (!is_array($row)) throw new \RuntimeException('STOP-HISTORY-SOURCE');
            $out[]=self::normalizeCampaign($row);
        }
        return $out;
    }

    /** Read-only: every reference row of one campaign, in export order. */
    public static function readReferencesFromWpdb(string $campaignId): array
    {
        global $wpdb;
        if (!is_object($wpdb)||!method_exists($wpdb,'get_results')||!method_exists($wpdb,'prepare')||!self::hex($campaignId))
            throw new \InvalidArgumentException('STOP-HISTORY-USAGE');
        $table=self::wpdbTable('');
        $sql="SELECT media_schema,campaign_id,identity,position,url,url_sha256,host,source,role,supplier_store_id,observed_at,created_at,ignored FROM `$table` WHERE campaign_id=%s ORDER BY identity ASC,position ASC";
        $rows=$wpdb->get_results($wpdb->prepare($sql,$campaignId),ARRAY_A);
        if (!is_array($rows)||($wpdb->last_error??'')!=='')
            throw new \RuntimeException('STOP-HISTORY-SOURCE');
        $out=[];
        foreach ($rows as $row) {
            if (!is_array($row)) throw new \RuntimeException('STOP-HISTORY-SOURCE');
            $out[]=self::normalizeReference($row);
        }
        return $out;
    }

    /** Whole-sidecar accounted totals for the 90% stop, from aggregates only. */
    public static function readTotalsFromWpdb(): array
    {
        global $wpdb;
        if (!is_object($wpdb)||!method_exists($wpdb,'get_row')||!method_exists($wpdb,'get_var'))
            throw new \RuntimeException('STOP-HISTORY-NO-SOURCE');
        $refs=self::wpdbTable('');$campaigns=self::wpdbTable('_campaign');
        $row=$wpdb->get_row("SELECT COUNT(*) n,COALESCE(SUM(OCTET_LENGTH(url)),0) b FROM `$refs`",ARRAY_A);
        if (!is_array($row)||($wpdb->last_error??'')!=='')
            throw new \RuntimeException('STOP-HISTORY-SOURCE');
        $campaignCount=$wpdb->get_var("SELECT COUNT(*) FROM `$campaigns`");
        if ($campaignCount===null||($wpdb->last_error??'')!=='')
            throw new \RuntimeException('STOP-HISTORY-SOURCE');
        $n=self::intLike($row['n']??null);$b=self::intLike($row['b']??null);$c=self::intLike($campaignCount);
        if (!is_int($n)||!is_int($b)||!is_int($c))
            throw new \RuntimeException('STOP-HISTORY-SOURCE');
        return ['rows'=>$n+$c,'bytes'=>$b+self::CAMPAIGN_ROW_BYTES*$c];
    }
}
