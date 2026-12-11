<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/PrivatePublicationReader.php';

/** Fixed read-only path to the weekly market projection; never a request parameter. */
final class MarketPublishedView
{
    public const PATH='/run/bakata-market-view/market.json';
    public const MAX_AGE=8*86400;

    public static function enabled(): bool { return getenv('BAKATA_MARKET_AUTO')==='1'; }

    public static function read(string $path=self::PATH,?int $now=null): array
    {
        return PrivatePublicationReader::read($path,$now??time(),MarketSnapshot::MAX_BYTES,self::MAX_AGE,
            static fn(string $raw,int $at):array=>MarketSnapshot::decode($raw),
            static function(array $data,int $mtime,int $at):string {
                $stamp=strtotime($data['generated_at']);
                if ($stamp===false || $stamp>$at+300) return 'invalid';
                return $at-$stamp>self::MAX_AGE?'stale':'fresh';
            });
    }
}
