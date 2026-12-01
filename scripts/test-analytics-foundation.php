<?php
declare(strict_types=1);

use Bakata\Core\Analytics\{Consent, Event, EventName, EventSource, Preview, PreviewContext, PreviewStatus};

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Event.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Preview.php';

function check(bool $condition, string $label): void
{
    if (!$condition) {
        throw new RuntimeException('Failed: ' . $label);
    }
}

function reject(callable $fn): void
{
    try {
        $fn();
    } catch (InvalidArgumentException) {
        return;
    }
    throw new RuntimeException('Expected invalid event rejection');
}

$id = str_repeat('a', 32);
$tx = str_repeat('b', 32);
$now = 1800000000;
$fixtures = [
    [EventName::PageView, ['page_type' => 'home']],
    [EventName::ViewItemList, ['result_count' => 5]],
    [EventName::ViewItem, ['product_id' => 2]],
    [EventName::Search, ['result_count' => 0]],
    [EventName::AddToCart, ['product_id' => 2, 'quantity' => 1]],
    [EventName::RemoveFromCart, ['product_id' => 2, 'quantity' => 1]],
    [EventName::BeginCheckout, ['item_count' => 2]],
    [EventName::AddShippingInfo, ['item_count' => 2]],
    [EventName::WhatsAppClick, ['page_type' => 'product']],
];
foreach ($fixtures as [$name, $attrs]) {
    $event = new Event($name, EventSource::Storefront, $id, $now, $attrs);
    check(Preview::evaluate($event)->status === PreviewStatus::Disabled, 'default disabled');
    check(Preview::evaluate($event, new PreviewContext(true))->status === PreviewStatus::Excluded, 'default excluded');
    foreach ([Consent::Unknown, Consent::Denied] as $consent) {
        $result = Preview::evaluate($event, new PreviewContext(true, $consent, false));
        check($result->status === PreviewStatus::ConsentRequired && $result->fingerprint === null, 'consent gate');
    }
    $result = Preview::evaluate($event, new PreviewContext(true, Consent::Granted, false));
    check($result->status === PreviewStatus::Simulated && $result->fingerprint === $event->fingerprint(), 'simulation');
}
$money = ['transaction_ref' => $tx, 'currency' => 'COP', 'value_minor' => 8990000];
foreach ([EventName::OrderPlaced, EventName::Purchase, EventName::Refund] as $name) {
    $event = new Event($name, EventSource::Commerce, $id, $now, $money);
    $replay = new Event($name, EventSource::Commerce, $id, $now, array_reverse($money, true));
    check($event->fingerprint() === $replay->fingerprint(), 'canonical fingerprint');
}
foreach ([EventName::OrderConfirmed, EventName::OrderDelivered, EventName::OrderRejected] as $name) {
    new Event($name, EventSource::Commerce, $id, $now, ['transaction_ref' => $tx]);
}
reject(fn() => new Event(EventName::Purchase, EventSource::Storefront, $id, $now, $money));
reject(fn() => new Event(EventName::PageView, EventSource::Commerce, $id, $now, ['page_type'=>'home']));
reject(fn() => new Event(EventName::PageView, EventSource::Storefront, $id, $now, ['page_type'=>'account']));
reject(fn() => new Event(EventName::PageView, EventSource::Storefront, $id, $now, ['page_type'=>'home','email'=>'fixture@example.test']));
reject(fn() => new Event(EventName::Search, EventSource::Storefront, $id, $now, ['search_term'=>'fixture@example.test']));
reject(fn() => new Event(EventName::AddToCart, EventSource::Storefront, $id, $now, ['product_id'=>2,'quantity'=>'1']));
reject(fn() => new Event(EventName::Purchase, EventSource::Commerce, $id, $now, array_replace($money,['value_minor'=>-1])));
reject(fn() => new Event(EventName::Purchase, EventSource::Commerce, $id, $now, array_replace($money,['currency'=>'USD'])));
reject(fn() => new Event(EventName::Purchase, EventSource::Commerce, $id, $now, array_replace($money,['transaction_ref'=>'order-1'])));
reject(fn() => new Event(EventName::PageView, EventSource::Storefront, 'invalid', $now, ['page_type'=>'home']));
reject(fn() => new Event(EventName::PageView, EventSource::Storefront, $id, 0, ['page_type'=>'home']));
$a = new Event(EventName::OrderPlaced, EventSource::Commerce, $id, $now, $money);
$b = new Event(EventName::Purchase, EventSource::Commerce, $id, $now, $money);
check($a->fingerprint() !== $b->fingerprint(), 'placed differs from purchase');
echo "Analytics foundation: OK\n";
