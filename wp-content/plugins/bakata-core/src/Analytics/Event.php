<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

enum EventName: string
{
    case PageView = 'page_view';
    case ViewItemList = 'view_item_list';
    case ViewItem = 'view_item';
    case Search = 'search';
    case AddToCart = 'add_to_cart';
    case RemoveFromCart = 'remove_from_cart';
    case BeginCheckout = 'begin_checkout';
    case AddShippingInfo = 'add_shipping_info';
    case WhatsAppClick = 'whatsapp_click';
    case OrderPlaced = 'order_placed';
    case Purchase = 'purchase';
    case Refund = 'refund';
    case OrderConfirmed = 'order_confirmed';
    case OrderDelivered = 'order_delivered';
    case OrderRejected = 'order_rejected';
}

enum EventSource: string
{
    case Storefront = 'storefront';
    case Commerce = 'commerce';
}

/** Internal normalized event; deliberately not a provider-specific payload. */
final readonly class Event
{
    private const PAGE_TYPES = ['home', 'catalog', 'product', 'cart', 'checkout', 'other'];

    public function __construct(
        public EventName $name,
        public EventSource $source,
        public string $eventId,
        public int $occurredAt,
        public array $attributes,
    ) {
        self::require(preg_match('/\A[a-f0-9]{32}\z/', $eventId) === 1);
        self::require($occurredAt > 0 && $occurredAt <= 253402300799);

        $commerce = in_array($name, [
            EventName::OrderPlaced, EventName::Purchase, EventName::Refund,
            EventName::OrderConfirmed, EventName::OrderDelivered, EventName::OrderRejected,
        ], true);
        self::require($source === ($commerce ? EventSource::Commerce : EventSource::Storefront));

        $required = match ($name) {
            EventName::PageView, EventName::WhatsAppClick => ['page_type'],
            EventName::ViewItemList, EventName::Search => ['result_count'],
            EventName::ViewItem => ['product_id'],
            EventName::AddToCart, EventName::RemoveFromCart => ['product_id', 'quantity'],
            EventName::BeginCheckout, EventName::AddShippingInfo => ['item_count'],
            EventName::OrderPlaced, EventName::Purchase, EventName::Refund => ['transaction_ref', 'currency', 'value_minor'],
            EventName::OrderConfirmed, EventName::OrderDelivered, EventName::OrderRejected => ['transaction_ref'],
        };
        $actual = array_keys($attributes);
        sort($required);
        sort($actual);
        self::require($actual === $required);

        foreach ($attributes as $key => $value) {
            self::require(match ($key) {
                'page_type' => in_array($value, self::PAGE_TYPES, true),
                'result_count' => is_int($value) && $value >= 0 && $value <= 1000000,
                'product_id' => is_int($value) && $value > 0,
                'quantity', 'item_count' => is_int($value) && $value > 0 && $value <= 1000000,
                'transaction_ref' => is_string($value) && preg_match('/\A[a-f0-9]{32}\z/', $value) === 1,
                'currency' => $value === 'COP',
                'value_minor' => is_int($value) && $value >= 0 && $value <= 1000000000000,
                default => false,
            });
        }
    }

    private static function require(bool $valid): void
    {
        if (!$valid) {
            throw new \InvalidArgumentException('Invalid analytics event.');
        }
    }

    /** Stable across key ordering; identity and timestamp must be preserved on retry. */
    public function fingerprint(): string
    {
        $attributes = $this->attributes;
        ksort($attributes);
        return hash('sha256', json_encode([
            'version' => 1,
            'name' => $this->name->value,
            'source' => $this->source->value,
            'event_id' => $this->eventId,
            'occurred_at' => $this->occurredAt,
            'attributes' => $attributes,
        ], JSON_THROW_ON_ERROR));
    }
}
