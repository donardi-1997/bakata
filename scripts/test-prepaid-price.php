<?php
declare(strict_types=1);

// Pure rule table for the prepaid price. Runs without WordPress.
use Bakata\Core\Payments\PrepaidPrice;

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/PrepaidPrice.php';

$checks = 0;
function prepaidCheck(bool $condition, string $label): void {
    global $checks;
    if (!$condition) { throw new RuntimeException('Failed: ' . $label); }
    $checks++;
}
function prepaidSame(mixed $expected, mixed $actual, string $label): void {
    prepaidCheck($expected === $actual, $label . ' (expected ' . var_export($expected, true) . ', got ' . var_export($actual, true) . ')');
}

$mp = 'woo-mercado-pago-basic';

// Gateways: only ids that start with the configured prefix are prepaid.
prepaidCheck(PrepaidPrice::isPrepaidGateway('woo-mercado-pago-basic'), 'Mercado Pago basic is prepaid');
prepaidCheck(PrepaidPrice::isPrepaidGateway('woo-mercado-pago-custom'), 'Mercado Pago custom is prepaid');
prepaidCheck(!PrepaidPrice::isPrepaidGateway('cod'), 'cash on delivery is not prepaid');
prepaidCheck(!PrepaidPrice::isPrepaidGateway('bacs'), 'bank transfer is not prepaid');
prepaidCheck(!PrepaidPrice::isPrepaidGateway(''), 'empty method is not prepaid');
prepaidCheck(!PrepaidPrice::isPrepaidGateway('x-woo-mercado-pago-basic'), 'prefix must be at the start');
prepaidCheck(!PrepaidPrice::isPrepaidGateway('WOO-MERCADO-PAGO-BASIC'), 'ids are compared as they are');
prepaidCheck(PrepaidPrice::isPrepaidGateway('acme-pay', ['acme-']), 'the list is injectable');

// Per-line saving.
prepaidSame(10000, PrepaidPrice::lineSaving(99900, 89900, 1), 'regular price, one unit');
prepaidSame(20000, PrepaidPrice::lineSaving(99900, 89900, 2), 'two units');
prepaidSame(0, PrepaidPrice::lineSaving(99900, null, 3), 'no prepaid price');
prepaidSame(0, PrepaidPrice::lineSaving(99900, 0, 3), 'zero prepaid price is no price');
prepaidSame(0, PrepaidPrice::lineSaving(89900, 89900, 1), 'equal prices save nothing');
prepaidSame(0, PrepaidPrice::lineSaving(80000, 89900, 1), 'sale below prepaid: never negative');
prepaidSame(0, PrepaidPrice::lineSaving(89900, 89900, 1), 'sale equal to prepaid: no saving');
prepaidSame(5100, PrepaidPrice::lineSaving(95000, 89900, 1), 'sale above prepaid: only the difference to the sale price');
prepaidSame(0, PrepaidPrice::lineSaving(99900, 89900, 0), 'zero quantity');
prepaidSame(0, PrepaidPrice::lineSaving(99900, 89900, -2), 'negative quantity');

// Whole-cart saving by payment method.
$line = static fn(int $active, ?int $prepaid, int $qty): array => ['active' => $active, 'prepaid' => $prepaid, 'qty' => $qty];
prepaidSame(10000, PrepaidPrice::saving([$line(99900, 89900, 1)], $mp), 'prepaid gateway applies the saving');
prepaidSame(0, PrepaidPrice::saving([$line(99900, 89900, 1)], 'cod'), 'cash on delivery never saves');
prepaidSame(0, PrepaidPrice::saving([$line(99900, 89900, 1)], ''), 'no method yet never saves');
prepaidSame(20000, PrepaidPrice::saving([$line(99900, 89900, 2)], $mp), 'quantity multiplies the saving');
prepaidSame(30000, PrepaidPrice::saving([$line(99900, 89900, 1), $line(50000, 40000, 2)], $mp), 'two eligible products add up');
prepaidSame(10000, PrepaidPrice::saving([$line(99900, 89900, 1), $line(50000, null, 2)], $mp), 'a product without prepaid price adds nothing');
prepaidSame(0, PrepaidPrice::saving([$line(50000, null, 2)], $mp), 'no eligible product');
prepaidSame(0, PrepaidPrice::saving([], $mp), 'empty cart');
prepaidSame(0, PrepaidPrice::saving([$line(80000, 89900, 1)], $mp), 'sale at or below the prepaid price: no saving');
prepaidSame(5100, PrepaidPrice::saving([$line(95000, 89900, 1)], $mp), 'sale above the prepaid price');
prepaidSame(10000, PrepaidPrice::saving([$line(99900, 89900, 1)], $mp, ['woo-mercado-pago-']), 'explicit list');
prepaidSame(0, PrepaidPrice::saving([$line(99900, 89900, 1)], $mp, ['acme-']), 'method outside the list');
$same = [$line(99900, 89900, 1)];
prepaidSame(PrepaidPrice::saving($same, $mp), PrepaidPrice::saving($same, $mp), 'same input, same saving (never twice)');

// Validation of what an admin types: whole pesos, above zero, below the active price.
$ok = PrepaidPrice::validate('89900', 99900);
prepaidSame('ok', $ok['status'], 'plain digits accepted');
prepaidSame(89900, $ok['price'], 'plain digits value');
prepaidSame('', $ok['message'], 'accepted value has no message');
prepaidSame(89900, PrepaidPrice::validate('89.900', 99900)['price'], 'Colombian thousands separator');
prepaidSame(89900, PrepaidPrice::validate(' $ 89.900 ', 99900)['price'], 'currency sign and spaces');
prepaidSame('clear', PrepaidPrice::validate('', 99900)['status'], 'empty clears the price');
prepaidSame('clear', PrepaidPrice::validate('   ', 99900)['status'], 'blank clears the price');
foreach (['89900.5', '89,5', '89.9', 'abc', '-5', '1e5', '0x10', '8 9'] as $bad) {
    $r = PrepaidPrice::validate($bad, 99900);
    prepaidSame('error', $r['status'], 'rejected: ' . $bad);
    prepaidSame(null, $r['price'], 'no value for: ' . $bad);
    prepaidCheck($r['message'] !== '', 'message for: ' . $bad);
}
prepaidSame('El precio de pago anticipado debe ser un número entero de pesos, sin decimales.', PrepaidPrice::validate('89,5', 99900)['message'], 'decimal message');
prepaidSame('El precio de pago anticipado debe ser mayor que cero.', PrepaidPrice::validate('0', 99900)['message'], 'zero message');
prepaidSame('error', PrepaidPrice::validate('0', 99900)['status'], 'zero rejected');
prepaidSame('El precio de pago anticipado debe ser menor que el precio actual ($ 99.900).', PrepaidPrice::validate('99900', 99900)['message'], 'equal message');
prepaidSame('error', PrepaidPrice::validate('120000', 99900)['status'], 'above rejected');
prepaidSame('error', PrepaidPrice::validate('89900', 0)['status'], 'no active price: nothing to undercut');
prepaidSame('ok', PrepaidPrice::validate('99899', 99900)['status'], 'one peso below is allowed');

// Offer shown on the product page.
prepaidSame(null, PrepaidPrice::offer(99900, null), 'no offer without prepaid price');
prepaidSame(null, PrepaidPrice::offer(80000, 89900), 'no offer when the active price is not above the prepaid price');
prepaidSame(['prepaid' => 89900, 'cod' => 99900, 'saving' => 10000], PrepaidPrice::offer(99900, 89900), 'offer values');
prepaidSame('$ 89.900', PrepaidPrice::formatCop(89900), 'COP format');
prepaidSame('$ 950', PrepaidPrice::formatCop(950), 'COP format small');
prepaidSame('$ 1.234.567', PrepaidPrice::formatCop(1234567), 'COP format millions');
prepaidSame('Ahorro por pago anticipado', PrepaidPrice::LABEL, 'fee label');

// Paying an existing order: an order that carries the saving line can only be paid with a prepaid gateway.
$all = ['bacs', 'cod', 'woo-mercado-pago-fake'];
prepaidSame(['bacs', 'cod', 'woo-mercado-pago-fake'], PrepaidPrice::gatewaysForOrder(false, $all), 'no saving line: nothing changes');
prepaidSame([], PrepaidPrice::gatewaysForOrder(false, []), 'no saving line, no gateways: nothing changes');
prepaidSame(['woo-mercado-pago-fake'], PrepaidPrice::gatewaysForOrder(true, $all), 'saving line: only prepaid gateways');
prepaidSame(['woo-mercado-pago-basic', 'woo-mercado-pago-custom'], PrepaidPrice::gatewaysForOrder(true, ['cod', 'woo-mercado-pago-basic', 'woo-mercado-pago-custom']), 'saving line: every prepaid gateway stays');
prepaidSame([], PrepaidPrice::gatewaysForOrder(true, ['bacs', 'cod']), 'saving line without a prepaid gateway: none offered, never cash on delivery');
prepaidSame([], PrepaidPrice::gatewaysForOrder(true, []), 'saving line, nothing available');
prepaidSame(['acme-pay'], PrepaidPrice::gatewaysForOrder(true, ['cod', 'acme-pay'], ['acme-']), 'explicit list');
prepaidCheck(PrepaidPrice::orderHasSaving([['name' => 'Envío', 'total' => 0.0], ['name' => PrepaidPrice::LABEL, 'total' => -10000.0]]), 'saving line found');
prepaidCheck(PrepaidPrice::orderHasSaving([['name' => PrepaidPrice::LABEL, 'total' => '-5100']]), 'saving line found, text amount');
prepaidCheck(!PrepaidPrice::orderHasSaving([]), 'no fees');
prepaidCheck(!PrepaidPrice::orderHasSaving([['name' => 'Otro cargo', 'total' => -10000.0]]), 'other fee is not the saving line');
prepaidCheck(!PrepaidPrice::orderHasSaving([['name' => PrepaidPrice::LABEL, 'total' => 0]]), 'a zero line is no saving');

// An existing order is paid again only with the kind of method it was priced for.
$kind = static fn(bool $line, ?string $marker): array => PrepaidPrice::gatewaysForOrder($line, $all, null, $marker);
prepaidSame(['woo-mercado-pago-fake'], $kind(false, 'prepaid'), 'priced for prepaid: only prepaid gateways');
prepaidSame(['bacs', 'cod'], $kind(false, 'other'), 'priced for other: no prepaid gateway');
prepaidSame(['bacs', 'cod'], $kind(true, 'other'), 'the marker wins over a saving line');
prepaidSame($all, $kind(false, null), 'no marker, no line: untouched');
prepaidSame(['woo-mercado-pago-fake'], $kind(true, null), 'no marker: the saving line decides');
prepaidSame($all, $kind(false, 'bogus'), 'unknown marker is ignored');
prepaidSame([], PrepaidPrice::gatewaysForOrder(false, ['woo-mercado-pago-fake'], null, 'other'), 'priced for other with only a prepaid gateway: none');
prepaidCheck(PrepaidPrice::hasOffer([$line(99900, 89900, 1)]), 'an offer exists');
prepaidCheck(PrepaidPrice::hasOffer([$line(50000, null, 1), $line(99900, 89900, 2)]), 'one offer is enough');
prepaidCheck(!PrepaidPrice::hasOffer([$line(99900, null, 1), $line(80000, 89900, 1)]), 'no offer: no prepaid price or sale below it');
prepaidCheck(!PrepaidPrice::hasOffer([]), 'no offer in an empty cart');

// Method really used when the preferred one is missing at checkout: the first available one, never a hidden gateway.
prepaidSame('cod', PrepaidPrice::methodUsed('cod', ['bacs', 'cod'], 'bacs'), 'session choice available');
prepaidSame('woo-mercado-pago-fake', PrepaidPrice::methodUsed('cod', ['woo-mercado-pago-fake'], ''), 'session choice missing: first available');
prepaidSame('bacs', PrepaidPrice::methodUsed('cod', ['bacs', 'woo-mercado-pago-fake'], 'bacs'), 'session choice missing: WooCommerce default when available');
prepaidSame('woo-mercado-pago-fake', PrepaidPrice::methodUsed('', ['woo-mercado-pago-fake'], 'cod'), 'default not available: first available');
prepaidSame('', PrepaidPrice::methodUsed('cod', [], ''), 'nothing available');

echo "Prepaid price checks passed: $checks\n";
