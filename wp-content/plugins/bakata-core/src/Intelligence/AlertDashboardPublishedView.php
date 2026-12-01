<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Read-only view of the locally published first alert-ledger page. */
final class AlertDashboardPublishedView
{
    public const PATH='/run/bakata-alert-dashboard-view/alert-dashboard.json';
    public const MAX_AGE=900;

    public static function enabled(): bool
    {
        return getenv('BAKATA_ALERT_DASHBOARD_AUTO')==='1';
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
                || $info['nlink']!==1 || $info['size']<1 || $info['size']>AlertDashboardSnapshot::MAX_BYTES) {
                return $fail('invalid');
            }
            if ($info['mtime']>$now) { return $fail('invalid'); }
            if ($now-$info['mtime']>self::MAX_AGE) { return $fail('stale'); }
            $raw=stream_get_contents($file,AlertDashboardSnapshot::MAX_BYTES+1);
            if (!is_string($raw)||strlen($raw)!==$info['size']) { return $fail('invalid'); }
            $data=AlertDashboardSnapshot::decode($raw,$now);
            // A recently touched file must not resurrect an old export.
            $exported=strtotime($data['exported_at']);
            if ($exported===false || $exported>$now+300) { return $fail('invalid'); }
            if ($now-$exported>self::MAX_AGE) { return $fail('stale'); }
            return ['status'=>'fresh','data'=>$data,'published_at'=>$info['mtime']];
        } catch (\Throwable) {
            return $fail('invalid');
        } finally {
            fclose($file);
        }
    }
}
