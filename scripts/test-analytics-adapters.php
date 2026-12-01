<?php
declare(strict_types=1);
use Bakata\Core\Analytics\{Consent,Event,EventName,EventSource,OfficialAdapter,ProviderPayloads,ProviderTransport};
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Event.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Consent.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Adapters.php';
function ap(bool $ok, string $label): void { if (!$ok) throw new RuntimeException($label); }
$event = new Event(EventName::Purchase, EventSource::Commerce, str_repeat('a', 32), 1800000000, ['transaction_ref'=>str_repeat('b',32),'currency'=>'COP','value_minor'=>900]);
$ga = ProviderPayloads::allowed($event, 'ga4', ['analytics'=>true], false);
$meta = ProviderPayloads::allowed($event, 'meta', ['advertising'=>true], false);
ap(is_array($ga) && $ga['client_id'] === $event->eventId, 'GA4 opaque client id');
ap(is_array($meta) && $meta['data'][0]['event_id'] === $event->eventId && $meta['data'][0]['user_data'] === [], 'Meta shared event id and no PII');
ap(ProviderPayloads::allowed($event, 'meta', ['advertising'=>false], false) === null, 'Meta consent gate');
final class AdapterTransport implements ProviderTransport { public array $calls=[]; public function send(string $endpoint, array $payload, array $headers=[]): bool { $this->calls[] = [$endpoint,$payload,$headers]; return true; } }
$transport = new AdapterTransport();
ap((new OfficialAdapter($transport))->send($event,'ga4',['analytics'=>true],false,'http://invalid') === false, 'HTTPS gate');
ap((new OfficialAdapter($transport))->send($event,'ga4',['analytics'=>true],false,'https://example.test/mp') === true, 'injected transport');
ap(count($transport->calls) === 1 && $transport->calls[0][2] === [], 'no secret persistence');
echo "Analytics adapters: OK\n";
