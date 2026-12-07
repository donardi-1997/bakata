<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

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
        return PrivatePublicationReader::read($path,$now??time(),AlertDashboardSnapshot::MAX_BYTES,self::MAX_AGE,
            static fn(string $raw,int $at):array=>AlertDashboardSnapshot::decode($raw, $at),
            static function(array $data,int $mtime,int $at):string {
                $stamp=strtotime($data['exported_at']);
                if ($stamp===false || $stamp>$at+300) return 'invalid';
                return $at-$stamp>self::MAX_AGE?'stale':'fresh';
            });
    }
}
