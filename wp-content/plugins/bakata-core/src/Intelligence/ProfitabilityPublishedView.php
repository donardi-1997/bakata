<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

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
        return PrivatePublicationReader::read($path,$now??time(),ProfitabilitySnapshot::MAX_BYTES,self::MAX_AGE,
            static fn(string $raw,int $at):array=>ProfitabilitySnapshot::decode($raw, $at));
    }
}
