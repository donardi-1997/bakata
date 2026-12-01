<?php
declare(strict_types=1);

use Bakata\Core\Analytics\{AnalyticsHttpClient,AnalyticsSanitizer,Attribution,AttributionResolver,CommercialRecommendations,ConsentManager,Event,EventName,EventSource,Preview,PreviewStatus,SyncJob};

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Event.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Preview.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Consent.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Attribution.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Providers.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Recommendations.php';
function ar(bool $value, string $label): void { if (!$value) throw new RuntimeException('Analytics runtime: '.$label); }
ar(ConsentManager::normalize(null) === ConsentManager::defaults(), 'denied by default');
ar(ConsentManager::allows(['analytics'=>true], 'analytics'), 'granular allow');
ar(!ConsentManager::allows(['analytics'=>true], 'advertising'), 'purpose separation');
ar(ConsentManager::revoke(['analytics'=>true,'advertising'=>true]) === ConsentManager::defaults(), 'revocation');
$sanitized = AnalyticsSanitizer::utm('  Mi Campaña / email@example.com ');
ar($sanitized === 'mi-campa-a-email-example.com', 'utm sanitization');
$a = Attribution::fromQuery(['utm_source'=>'Meta','utm_medium'=>'cpc','utm_campaign'=>'Launch 01']);
ar($a->channel === 'paid_search' && $a->campaign === 'launch-01', 'attribution');
ar(AttributionResolver::resolve(null, $a)['first_touch']['source'] === 'meta', 'first touch');
$id = str_repeat('a', 32); $tx = str_repeat('b', 32);
$event = new Event(EventName::Purchase, EventSource::Commerce, $id, 1800000000, ['transaction_ref'=>$tx,'currency'=>'COP','value_minor'=>100]);
ar(Preview::evaluate($event)->status === PreviewStatus::Disabled, 'preview disabled');
$recommendations = CommercialRecommendations::generate([['product_id'=>7,'views'=>100,'orders'=>0,'returns'=>0]]);
ar(count($recommendations) === 2 && $recommendations[0]['basis'] === 'observed', 'recommendations evidence');
final class FakeAnalyticsHttp implements AnalyticsHttpClient { public function get(string $url, array $headers = []): array { return ['status'=>200,'body'=>['items'=>[['value'=>1]],'next_page_token'=>null]]; } }
ar((new SyncJob(new FakeAnalyticsHttp()))->run('ga4','https://example.test/report')['status'] === 'disabled', 'sync gate');
echo "Analytics runtime contracts: OK\n";
