<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final class CommercialRecommendations
{
    /** Evidence is explicitly classified; no recommendation is generated from simulated values. */
    public static function generate(array $observed): array
    {
        $out = [];
        foreach ($observed as $row) {
            if (!is_array($row) || !isset($row['product_id'])) continue;
            $demand = (int)($row['views'] ?? 0); $orders = (int)($row['orders'] ?? 0); $returns = (int)($row['returns'] ?? 0);
            $rate = $demand > 0 ? $orders / $demand : 0.0;
            if ($demand >= 50 && $rate < 0.02) self::add($out, $row, 'low_conversion', 'high', 'Demanda observada con conversión baja', ['views'=>$demand,'orders'=>$orders,'conversion_rate'=>$rate]);
            if ($returns >= 3 && $orders > 0 && $returns / $orders >= .15) self::add($out, $row, 'returns_risk', 'high', 'Tasa de devolución elevada', ['returns'=>$returns,'orders'=>$orders]);
            if ($demand >= 100 && $orders === 0) self::add($out, $row, 'ux_or_offer', 'medium', 'Interés sin pedidos: revisar UX, precio y disponibilidad', ['views'=>$demand]);
        }
        return $out;
    }
    private static function add(array &$out, array $row, string $type, string $priority, string $reason, array $evidence): void
    { $out[] = ['recommendation_id'=>hash('sha256', $type.'|'.(int)$row['product_id']), 'type'=>$type, 'priority'=>$priority, 'product_id'=>(int)$row['product_id'], 'reason'=>$reason, 'evidence'=>$evidence, 'basis'=>'observed']; }
}
