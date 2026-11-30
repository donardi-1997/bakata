<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Fixed read-only path; trusted local publisher, never a request parameter. */
final class MarketingPublishedView
{
    public const PATH='/run/bakata-marketing-view/marketing.json';
    public const MAX_AGE=900;
    public static function enabled():bool {return getenv('BAKATA_MARKETING_AUTO')==='1';}
    public static function read(string $path=self::PATH,?int $now=null):array {
        $now=$now??time();
        $fail=static fn(string $status):array=>['status'=>$status,'data'=>null,'published_at'=>null];
        clearstatcache(true,$path);
        if(is_link($path)) return $fail('invalid');
        if(!file_exists($path)) return $fail('missing');
        if(!is_file($path)) return $fail('invalid');
        $f=@fopen($path,'rb');if($f===false) return $fail('invalid');
        try{
            $s=fstat($f);
            if($s===false||($s['mode']&0170000)!==0100000||($s['mode']&0027)!==0||$s['nlink']!==1
                ||$s['size']<1||$s['size']>MarketingCenterSnapshot::MAX_BYTES||$s['mtime']>$now) return $fail('invalid');
            if($now-$s['mtime']>self::MAX_AGE) return $fail('stale');
            $raw=stream_get_contents($f,MarketingCenterSnapshot::MAX_BYTES+1);
            if(!is_string($raw)||strlen($raw)!==$s['size']) return $fail('invalid');
            $d=MarketingCenterSnapshot::decode($raw);
            if($d['as_of']!==gmdate('Y-m-d',$s['mtime'])||$d['as_of']!==gmdate('Y-m-d',$now)) return $fail('stale');
            return ['status'=>'fresh','data'=>$d,'published_at'=>$s['mtime']];
        }catch(\Throwable $e){return $fail('invalid');}finally{fclose($f);}
    }
}
