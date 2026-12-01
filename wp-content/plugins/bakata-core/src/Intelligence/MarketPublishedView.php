<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Fixed read-only path to the weekly market projection; never a request parameter. */
final class MarketPublishedView
{
    public const PATH='/run/bakata-market-view/market.json';
    public const MAX_AGE=8*86400;

    public static function enabled(): bool { return getenv('BAKATA_MARKET_AUTO')==='1'; }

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
            $s=fstat($file);
            if ($s===false || ($s['mode']&0170000)!==0100000 || ($s['mode']&0027)!==0 || $s['nlink']!==1
                || $s['size']<1 || $s['size']>MarketSnapshot::MAX_BYTES || $s['mtime']>$now) { return $fail('invalid'); }
            if ($now-$s['mtime']>self::MAX_AGE) { return $fail('stale'); }
            $raw=stream_get_contents($file,MarketSnapshot::MAX_BYTES+1);
            if (!is_string($raw) || strlen($raw)!==$s['size']) { return $fail('invalid'); }
            $d=MarketSnapshot::decode($raw);
            $generated=strtotime($d['generated_at']);
            if ($generated===false || $generated>$now+300) { return $fail('invalid'); }
            if ($now-$generated>self::MAX_AGE) { return $fail('stale'); }
            return ['status'=>'fresh','data'=>$d,'published_at'=>$s['mtime']];
        } catch (\Throwable) {
            return $fail('invalid');
        } finally {
            fclose($file);
        }
    }
}
