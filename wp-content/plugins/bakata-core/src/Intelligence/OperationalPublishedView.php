<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

/** Fixed local read-only projection; never reads the ledger, request paths or URLs. */
final class OperationalPublishedView
{
    public const PATH='/run/bakata-operational-view/operational.json';
    public const MAX_AGE=900;
    public static function enabled(): bool { return getenv('BAKATA_OPERATIONAL_AUTO')==='1'; }
    public static function read(string $path=self::PATH,?int $now=null): array
    {
        return PrivatePublicationReader::read($path,$now??time(),OperationalCenterSnapshot::MAX_BYTES,self::MAX_AGE,
            static fn(string $raw,int $at):array=>OperationalCenterSnapshot::decode($raw),
            static fn(array $data,int $mtime,int $at):string=>
                $data['as_of']===gmdate('Y-m-d',$mtime) && $data['as_of']===gmdate('Y-m-d',$at)?'fresh':'stale');
    }
}
