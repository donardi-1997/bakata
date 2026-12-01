<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Read-only view of one locally published, revalidated profitability dossier. */
final class ProfitabilityPublishedView
{
    public const PATH='/run/bakata-profitability-view/profitability.json';
    public const MAX_AGE=900;

    public static function enabled(): bool
    {
        return getenv('BAKATA_PROFITABILITY_AUTO')==='1';
    }

    public static function read(string $path=self::PATH,?int $now=null): array
    {
        $now=$now??time();
        $fail=static fn(string $status):array=>['status'=>$status,'data'=>null,'published_at'=>null];
        clearstatcache(true,$path);
        if (is_link($path)) { return $fail('invalid'); }
        if (!file_exists($path)) { return $fail('missing'); }
        if (!is_file($path)) { return $fail('invalid'); }
        $file=@fopen($path,'rb');
        if ($file===false) { return $fail('invalid'); }
        try {
            $info=fstat($file);
            if ($info===false || ($info['mode']&0170000)!==0100000 || ($info['mode']&0027)!==0
                || $info['nlink']!==1 || $info['size']<1 || $info['size']>ProfitabilitySnapshot::MAX_BYTES) {
                return $fail('invalid');
            }
            if ($info['mtime']>$now) { return $fail('invalid'); }
            if ($now-$info['mtime']>self::MAX_AGE) { return $fail('stale'); }
            $raw=stream_get_contents($file,ProfitabilitySnapshot::MAX_BYTES+1);
            if (!is_string($raw)||strlen($raw)!==$info['size']) { return $fail('invalid'); }
            // decode() also rejects dossiers whose declared validity has expired.
            $data=ProfitabilitySnapshot::decode($raw,$now);
            return ['status'=>'fresh','data'=>$data,'published_at'=>$info['mtime']];
        } catch (\Throwable) {
            return $fail('invalid');
        } finally {
            fclose($file);
        }
    }
}
