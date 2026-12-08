<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Shared bounded read of an existing private local publication.
 * Paths, byte/age limits, decoding and content freshness are chosen by the
 * domain wrapper, never by a request. Trusted publisher/mount boundary is
 * unchanged; this is not an authorization or schema validation layer.
 */
final class PrivatePublicationReader
{
    public static function read(string $path,int $now,int $maxBytes,int $maxAge,
        callable $decode,?callable $freshness=null,bool $outOfRangeIsStale=false): array
    {
        $fail=static fn(string $status):array=>['status'=>$status,'data'=>null,'published_at'=>null];
        if ($maxBytes<1 || $maxAge<0) return $fail('invalid');
        clearstatcache(true,$path);
        if (is_link($path)) return $fail('invalid');
        if (!file_exists($path)) return $fail('missing');
        if (!is_file($path)) return $fail('invalid');
        $file=@fopen($path,'rb');
        if ($file===false) return $fail('invalid');
        try {
            $s=fstat($file);
            if ($s===false || ($s['mode']&0170000)!==0100000 || ($s['mode']&0027)!==0
                || $s['nlink']!==1 || $s['size']<1 || $s['size']>$maxBytes || $s['mtime']>$now)
                return $fail('invalid');
            if ($now-$s['mtime']>$maxAge) return $fail('stale');
            $raw=stream_get_contents($file,$maxBytes+1);
            if (!is_string($raw) || strlen($raw)!==$s['size']) return $fail('invalid');
            $data=$decode($raw,$now);
            if (!is_array($data)) return $fail('invalid');
            if ($freshness!==null) {
                $status=$freshness($data,$s['mtime'],$now);
                if ($status!=='fresh') return $fail($status==='stale'?'stale':'invalid');
            }
            return ['status'=>'fresh','data'=>$data,'published_at'=>$s['mtime']];
        } catch (\OutOfRangeException) {
            return $fail($outOfRangeIsStale?'stale':'invalid');
        } catch (\Throwable) {
            return $fail('invalid');
        } finally {
            fclose($file);
        }
    }
}
