<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

/** Provider payloads only; transport and credentials are deliberately injected by a future authorized activation. */
final class ProviderPayloads
{
    public static function ga4(Event $event): array
    {
        $p = ['name'=>$event->name->value,'params'=>['event_id'=>$event->eventId,'event_source'=>$event->source->value]];
        foreach ($event->attributes as $key => $value) $p['params'][$key] = $value;
        return ['client_id'=>$event->eventId, 'events'=>[$p]];
    }

    public static function meta(Event $event): array
    {
        $name = match ($event->name) { EventName::Purchase => 'Purchase', EventName::Refund => 'Refund', EventName::ViewItem => 'ViewContent', EventName::AddToCart => 'AddToCart', EventName::BeginCheckout => 'InitiateCheckout', default => 'CustomEvent' };
        $custom = [];
        foreach ($event->attributes as $key => $value) if (in_array($key, ['product_id','quantity','item_count','result_count','currency','value_minor'], true)) $custom[$key] = $value;
        return ['data'=>[['event_name'=>$name,'event_time'=>$event->occurredAt,'event_id'=>$event->eventId,'action_source'=>'website','user_data'=>[], 'custom_data'=>$custom]]];
    }

    public static function allowed(Event $event, string $provider, array $consent, bool $excluded): ?array
    {
        if ($excluded) return null;
        if ($provider === 'ga4' && ConsentManager::allows($consent, ConsentManager::ANALYTICS)) return self::ga4($event);
        if ($provider === 'meta' && ConsentManager::allows($consent, ConsentManager::ADVERTISING)) return self::meta($event);
        return null;
    }
}

interface ProviderTransport { public function send(string $endpoint, array $payload, array $headers = []): bool; }

final class OfficialAdapter
{
    public function __construct(private ProviderTransport $transport) {}
    public function send(Event $event, string $provider, array $consent, bool $excluded, string $endpoint): bool
    {
        $payload = ProviderPayloads::allowed($event, $provider, $consent, $excluded);
        if ($payload === null || !preg_match('#\Ahttps://#i', $endpoint)) return false;
        // The caller supplies the official endpoint and secret-bearing headers only at activation time.
        return $this->transport->send($endpoint, $payload, []);
    }
}
