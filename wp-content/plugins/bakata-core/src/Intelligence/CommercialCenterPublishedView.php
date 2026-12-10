<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Read-only status of the commercial center snapshot already ingested over REST.
 * A publication is review input, never spend or execution authorization.
 */
final class CommercialCenterPublishedView
{
    public const MAX_AGE=2*86400;

    public static function enabled(): bool
    {
        return CommercialCenterIngest::snapshot()!==null;
    }

    /** Pure projection so the status contract is testable without WordPress. */
    public static function project(?array $snapshot,int $now): array
    {
        if ($now<1||$now>=4102444800) throw new \InvalidArgumentException('Time');
        if ($snapshot===null) return ['status'=>'missing','data'=>null,'published_at'=>null];
        $asOf=$snapshot['as_of']??null;
        if (!is_string($asOf)||preg_match('/\A\d{4}-\d{2}-\d{2}\z/D',$asOf)!==1)
            return ['status'=>'invalid','data'=>null,'published_at'=>null];
        $dt=\DateTimeImmutable::createFromFormat('!Y-m-d',$asOf,new \DateTimeZone('UTC'));
        if (!$dt||$dt->format('Y-m-d')!==$asOf||$dt->getTimestamp()>$now)
            return ['status'=>'invalid','data'=>null,'published_at'=>null];
        $at=$dt->getTimestamp();
        return ['status'=>$now-$at>self::MAX_AGE?'stale':'fresh','data'=>$snapshot,'published_at'=>$at];
    }

    public static function read(): array
    {
        return self::project(CommercialCenterIngest::snapshot(),time());
    }
}
