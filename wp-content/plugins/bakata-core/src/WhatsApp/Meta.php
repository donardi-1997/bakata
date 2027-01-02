<?php
declare(strict_types=1);

namespace Bakata\Core\WhatsApp;

final readonly class HttpResponse
{
    /** @param array<string,string> $headers */
    public function __construct(public int $status, public string $body, public array $headers = []) {}
}

/** Network failure or timeout: the remote outcome is unknown. */
final class TransportException extends \RuntimeException {}

/** A received file is bigger than the limit: asking again would not change that. */
final class MediaTooLargeException extends \InvalidArgumentException {}

interface HttpTransport
{
    /** @param array<string,string> $headers */
    public function request(string $method, string $url, array $headers, ?string $body, int $timeout): HttpResponse;
}

final class WpHttpTransport implements HttpTransport
{
    public function request(string $method, string $url, array $headers, ?string $body, int $timeout): HttpResponse
    {
        // Only Meta's media host answers with a whole file; one byte over the limit lets the caller see it was too big.
        $limit = parse_url($url, PHP_URL_HOST) === 'lookaside.fbsbx.com' ? 16 * 1024 * 1024 + 1 : 6 * 1024 * 1024;
        $response = wp_remote_request($url, ['method' => $method, 'headers' => $headers, 'body' => $body,
            'timeout' => $timeout, 'redirection' => 0, 'sslverify' => true, 'limit_response_size' => $limit]);
        if (is_wp_error($response)) {
            // The commerce proxy stops a media transfer at the limit: that is not a network failure.
            if ($response->get_error_code() === 'commerce_proxy_media_too_large') {
                throw new MediaTooLargeException('Media over the size limit.');
            }
            throw new TransportException('HTTP transport failure: ' . $response->get_error_code());
        }
        return new HttpResponse((int) wp_remote_retrieve_response_code($response), (string) wp_remote_retrieve_body($response));
    }
}

/** Deterministic transport for tests and offline simulation; records every request. */
final class FakeTransport implements HttpTransport
{
    /** @var list<array{method:string,url:string,headers:array<string,string>,body:?string}> */
    public array $requests = [];
    /** @var list<HttpResponse|\Throwable> */
    private array $queue = [];

    public function push(HttpResponse|\Throwable $next): self { $this->queue[] = $next; return $this; }

    public function request(string $method, string $url, array $headers, ?string $body, int $timeout): HttpResponse
    {
        $this->requests[] = compact('method', 'url', 'headers', 'body');
        $next = array_shift($this->queue) ?? new HttpResponse(500, '{"error":{"code":1,"message":"no fixture"}}');
        if ($next instanceof \Throwable) {
            throw $next;
        }
        return $next;
    }
}

final class MetaApiException extends \RuntimeException
{
    public function __construct(string $message, public readonly int $httpStatus, public readonly int $metaCode,
                                public readonly bool $retryable)
    {
        parent::__construct($message, $metaCode);
    }

    /** An unreadable success, or a server error that is no rejection nor throttling: Meta may have taken the request. */
    public function unproven(): bool
    {
        return ($this->httpStatus >= 200 && $this->httpStatus < 300)
            || ($this->retryable && $this->httpStatus >= 500 && !in_array($this->metaCode, [4, 80007, 130429, 131056], true));
    }

    /** Classify per Cloud API error codes: throttling and transient errors retry; policy/user errors do not. */
    public static function classify(int $http, int $code): bool
    {
        if (in_array($code, [130429, 131000, 131016, 131056, 133004, 2, 4, 80007], true)) {
            return true;
        }
        if (in_array($code, [100, 190, 131026, 131047, 131042, 131045, 131048, 131049, 131050, 131051, 131052, 131053, 131062, 132000,
                             132001, 132005, 132007, 132012, 132015, 132016, 133010, 368], true)) {
            return false;
        }
        return $http === 429 || $http >= 500;
    }
}

final readonly class SendResult
{
    public function __construct(public string $wamid, public ?string $userId, public ?string $waId) {}
}

/** Minimal media transport implemented by the official Cloud API client. */
interface MediaSource
{
    public function media(string $mediaId): array;
    public function download(array $media): string;
}

/** Official WhatsApp Cloud API client (graph.facebook.com). No other connector is supported. */
final class CloudApi implements MediaSource
{
    public function __construct(private readonly Config $config, private readonly HttpTransport $http) {}

    private function base(): string
    {
        return 'https://graph.facebook.com/' . $this->config->get('graph_version') . '/';
    }

    /** @return array<string,string> */
    private function headers(): array
    {
        $token = $this->config->secret('ACCESS_TOKEN');
        if ($token === null) {
            throw new \LogicException('WhatsApp access token is not configured.');
        }
        return ['Authorization' => 'Bearer ' . $token, 'Content-Type' => 'application/json'];
    }

    /** @return array<string,mixed> */
    private function call(string $method, string $path, ?array $json = null, int $timeout = 15): array
    {
        $body = $json === null ? null : json_encode($json, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        return $this->exchange($method, $path, $this->headers(), $body, $timeout);
    }

    /** @param array<string,string> $headers @return array<string,mixed> */
    private function exchange(string $method, string $path, array $headers, ?string $body, int $timeout): array
    {
        $response = $this->http->request($method, $this->base() . $path, $headers, $body, $timeout);
        $data = json_decode($response->body, true);
        if ($response->status < 200 || $response->status >= 300 || !is_array($data)) {
            $code = is_array($data) ? (int) ($data['error']['code'] ?? 0) : 0;
            $message = is_array($data) ? (string) ($data['error']['message'] ?? 'Meta API error') : 'Invalid Meta API response';
            throw new MetaApiException(mb_substr($message, 0, 300), $response->status, $code,
                MetaApiException::classify($response->status, $code));
        }
        return $data;
    }

    /** @param array<string,mixed> $payload built by MessageBuilder */
    public function send(array $payload): SendResult
    {
        $phoneId = (string) $this->config->get('phone_number_id');
        if (($payload['messaging_product'] ?? null) !== 'whatsapp' || $phoneId === '') {
            throw new \InvalidArgumentException('Invalid message payload or phone number id.');
        }
        $data = $this->call('POST', rawurlencode($phoneId) . '/messages', $payload);
        $wamid = $data['messages'][0]['id'] ?? null;
        if (!is_string($wamid) || $wamid === '') {
            throw new MetaApiException('Missing message id in response', 200, 0, false);
        }
        $contact = $data['contacts'][0] ?? [];
        return new SendResult($wamid, isset($contact['user_id']) ? (string) $contact['user_id'] : null,
            isset($contact['wa_id']) ? (string) $contact['wa_id'] : null);
    }

    /**
     * Upload one outgoing file and return its media id. Nothing reaches the
     * customer until a message naming that id is sent.
     */
    public function uploadMedia(string $bytes, string $mimeType): string
    {
        $filename = match ($mimeType) {
            'image/jpeg' => 'photo.jpg',
            'image/png' => 'photo.png',
            'video/mp4' => 'video.mp4',
            default => null,
        };
        $phoneId = (string) $this->config->get('phone_number_id');
        if ($filename === null || $bytes === '' || strlen($bytes) > 16 * 1024 * 1024 || $phoneId === '') {
            throw new \InvalidArgumentException('Invalid media file or phone number id.');
        }
        // A string body: the commerce proxy hands it to cURL unchanged.
        $boundary = 'bakata-' . bin2hex(random_bytes(16));
        $body = '';
        foreach (['messaging_product' => 'whatsapp', 'type' => $mimeType] as $name => $value) {
            $body .= "--$boundary\r\nContent-Disposition: form-data; name=\"$name\"\r\n\r\n$value\r\n";
        }
        // One interpolation allocates the body once; the file is then released, so it is never held a third time.
        // (A `.` between two halves would make a second copy of the file.)
        $body = "{$body}--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"$filename\"\r\nContent-Type: $mimeType\r\n\r\n{$bytes}\r\n--$boundary--\r\n";
        unset($bytes);
        $headers = ['Authorization' => $this->headers()['Authorization'],
            'Content-Type' => 'multipart/form-data; boundary=' . $boundary];
        $data = $this->exchange('POST', rawurlencode($phoneId) . '/media', $headers, $body, 60);
        $id = $data['id'] ?? null;
        if (!is_string($id) || $id === '') {
            throw new MetaApiException('Missing media id in response', 200, 0, false);
        }
        return $id;
    }

    public function markRead(string $wamid): void
    {
        $this->call('POST', rawurlencode((string) $this->config->get('phone_number_id')) . '/messages',
            ['messaging_product' => 'whatsapp', 'status' => 'read', 'message_id' => $wamid]);
    }

    /** @return array{url:string,mime_type:string,sha256:string,file_size:int} */
    public function media(string $mediaId): array
    {
        if (preg_match('/\A\d{5,30}\z/', $mediaId) !== 1) {
            throw new \InvalidArgumentException('Invalid media id.');
        }
        $phone = (string) $this->config->get('phone_number_id');
        // Naming the number limits the answer to files that this number received.
        $data = $this->call('GET', $mediaId . ($phone === '' ? '' : '?phone_number_id=' . rawurlencode($phone)));
        return ['url' => (string) ($data['url'] ?? ''), 'mime_type' => (string) ($data['mime_type'] ?? ''),
            'sha256' => (string) ($data['sha256'] ?? ''), 'file_size' => (int) ($data['file_size'] ?? 0)];
    }

    /** Download media bytes from Meta's CDN with the bearer token, bounded and integrity-checked. */
    public function download(array $media, int $maxBytes = 16 * 1024 * 1024): string
    {
        // The bearer token must only travel over TLS, to a bare Meta CDN host (no userinfo tricks).
        $parts = parse_url($media['url']);
        $host = is_array($parts) ? ($parts['host'] ?? null) : null;
        if (!is_array($parts) || strtolower((string) ($parts['scheme'] ?? '')) !== 'https'
            || isset($parts['user']) || isset($parts['pass'])
            || !is_string($host) || !preg_match('/(^|\.)(fbcdn\.net|fbsbx\.com|facebook\.com|whatsapp\.net)\z/i', $host)
            || $media['file_size'] > $maxBytes) {
            throw new \InvalidArgumentException('Refusing media URL or size.');
        }
        $response = $this->http->request('GET', $media['url'], ['Authorization' => $this->headers()['Authorization']], null, 30);
        if ($response->status === 200 && strlen($response->body) > $maxBytes) {
            throw new MediaTooLargeException('Media over the size limit.');
        }
        if ($response->status !== 200) {
            throw new MetaApiException('Media download failed', $response->status, 0, $response->status >= 500);
        }
        if ($media['sha256'] !== '' && !hash_equals($media['sha256'], hash('sha256', $response->body))) {
            throw new MetaApiException('Media integrity mismatch', 200, 0, false);
        }
        return $response->body;
    }

    /** @return list<array<string,mixed>> */
    public function templates(int $limit = 100): array
    {
        $waba = (string) $this->config->get('waba_id');
        if ($waba === '') {
            throw new \LogicException('WhatsApp Business Account id is not configured.');
        }
        $data = $this->call('GET', rawurlencode($waba) . '/message_templates?limit=' . max(1, min(250, $limit))
            . '&fields=name,language,status,category,components,quality_score,id');
        return array_values(array_filter($data['data'] ?? [], 'is_array'));
    }

    /** How many different people the account may write to first in 24 hours, as Meta names it: "TIER_250". */
    public function messagingLimit(): string
    {
        $data = $this->call('GET', rawurlencode((string) $this->config->get('phone_number_id')) . '?fields=whatsapp_business_manager_messaging_limit');
        return is_string($data['whatsapp_business_manager_messaging_limit'] ?? null) ? $data['whatsapp_business_manager_messaging_limit'] : '';
    }

    /** @param array<string,mixed> $definition validated by TemplateCatalog */
    public function createTemplate(array $definition): string
    {
        $data = $this->call('POST', rawurlencode((string) $this->config->get('waba_id')) . '/message_templates', $definition);
        return (string) ($data['id'] ?? '');
    }
}

/**
 * Non-secret readiness report for the Meta sandbox. It lists requirement
 * names and booleans only: secret values are never read into the output.
 * `ready` means the automated prerequisites are configured, not that Meta
 * accepted them; the test number and explicit authorization are manual.
 */
final class MetaSandboxReadiness
{
    public const REQUIRED_SECRETS=['ACCESS_TOKEN','APP_SECRET','VERIFY_TOKEN'];
    public const REQUIRED_SETTINGS=['phone_number_id','waba_id'];
    public const MANUAL=['webhook:subscribed','sandbox:test_number','sandbox:authorization'];

    public function __construct(private Config $config,private string $publicBaseUrl='') {}

    /** @return array{ready:bool,items:array<string,bool>,missing:list<string>,manual:list<string>} */
    public function report(): array
    {
        $items=[];$missing=[];
        foreach(self::REQUIRED_SECRETS as $name){
            $items['secret:'.$name]=$this->config->hasSecret($name);
            if(!$items['secret:'.$name])$missing[]='secret:'.$name;
        }
        foreach(self::REQUIRED_SETTINGS as $key){
            $items['setting:'.$key]=(string)$this->config->get($key)!=='';
            if(!$items['setting:'.$key])$missing[]='setting:'.$key;
        }
        $https=preg_match('#\Ahttps://[^\s/]+#',trim($this->publicBaseUrl))===1;
        $items['webhook:public_https']=$https;
        if(!$https)$missing[]='webhook:public_https';
        foreach(self::MANUAL as $manual)$items[$manual]=false;
        return ['ready'=>$missing===[]&&!$this->config->killSwitch(),'items'=>$items,
            'missing'=>$missing,'manual'=>self::MANUAL];
    }

    /** Operator text: requirement names only. */
    public function summary(): string
    {
        $report=$this->report();
        return $report['ready']
            ?'Prerrequisitos automáticos completos; falta número de prueba y autorización.'
            :'Faltan '.count($report['missing']).': '.implode(', ',$report['missing']).'.';
    }
}

/**
 * Ordered operator checklist for connecting WhatsApp from Bakatá. It exposes
 * names, counts, URLs and booleans only, never secret values.
 */
final class MetaOnboarding
{
    public function __construct(private Config $config,private string $webhookUrl='') {}

    /** @return array{steps:list<array{id:string,title:string,done:bool,manual:bool,detail:string}>,completed:int,total:int} */
    public function report(): array
    {
        $readiness=(new MetaSandboxReadiness($this->config,$this->webhookUrl))->report();
        $configured=0;
        foreach(MetaSandboxReadiness::REQUIRED_SECRETS as $name)if($readiness['items']['secret:'.$name]??false)$configured++;
        $https=preg_match('#\Ahttps://[^\s/]+#',trim($this->webhookUrl))===1;
        $steps=[
            ['id'=>'app','title'=>'Crear la app de WhatsApp en Meta','done'=>false,'manual'=>true,
                'detail'=>'developers.facebook.com → app tipo Business → producto WhatsApp.'],
            ['id'=>'credentials','title'=>'Guardar token, app secret y verify token','done'=>$configured===count(MetaSandboxReadiness::REQUIRED_SECRETS),'manual'=>false,
                'detail'=>$configured.' de '.count(MetaSandboxReadiness::REQUIRED_SECRETS).' secretos configurados; los valores nunca se muestran.'],
            ['id'=>'phone_number_id','title'=>'Registrar Phone number ID','done'=>$readiness['items']['setting:phone_number_id']??false,'manual'=>false,
                'detail'=>'Se guarda en Ajustes, sección Datos de Meta (solo dígitos).'],
            ['id'=>'waba_id','title'=>'Registrar WABA ID','done'=>$readiness['items']['setting:waba_id']??false,'manual'=>false,
                'detail'=>'Se guarda en Ajustes, sección Datos de Meta (solo dígitos).'],
            ['id'=>'webhook_url','title'=>'Publicar el webhook en HTTPS','done'=>$https,'manual'=>false,
                'detail'=>$this->webhookUrl!==''?$this->webhookUrl:'Configura el dominio público'],
            ['id'=>'webhook_subscription','title'=>'Suscribir el campo messages en Meta','done'=>false,'manual'=>true,
                'detail'=>'Meta App → WhatsApp → Configuration → Webhook → Verify and save → campo messages.'],
            ['id'=>'test_number','title'=>'Probar con el número de prueba','done'=>false,'manual'=>true,
                'detail'=>'Un mensaje entrante debe crear conversación y borrador, sin respuesta automática.'],
            ['id'=>'authorization','title'=>'Obtener autorización de activación','done'=>false,'manual'=>true,
                'detail'=>'Envío real, campañas y escrituras permanecen apagados hasta autorización explícita.'],
        ];
        return ['steps'=>$steps,'completed'=>count(array_filter($steps,static fn(array $step):bool=>$step['done'])),'total'=>count($steps)];
    }
}

/** Builds Cloud API message payloads; recipients are a phone number (`to`) or a BSUID (`recipient`). */
final class MessageBuilder
{
    /** @return array<string,string> */
    public static function recipient(?string $phone, ?string $bsuid): array
    {
        if ($phone !== null && preg_match('/\A\d{8,15}\z/', $phone) === 1) {
            return ['to' => $phone];
        }
        if ($bsuid !== null && Phone::isBsuid($bsuid)) {
            return ['recipient' => $bsuid];
        }
        throw new \InvalidArgumentException('A valid phone number or BSUID is required.');
    }

    /** @param array<string,string> $to */
    public static function text(array $to, string $body, string $opaque): array
    {
        $body = trim($body);
        if ($body === '' || mb_strlen($body) > 4096) {
            throw new \InvalidArgumentException('Text body must be 1-4096 characters.');
        }
        return ['messaging_product' => 'whatsapp', 'recipient_type' => 'individual'] + $to
            + ['type' => 'text', 'text' => ['body' => $body, 'preview_url' => false], 'biz_opaque_callback_data' => self::opaque($opaque)];
    }

    /** @param array<string,string> $to @param list<string> $bodyParams */
    public static function template(array $to, string $name, string $language, array $bodyParams, string $opaque,
                                    array $buttonPayloads = []): array
    {
        if (preg_match('/\A[a-z0-9_]{1,512}\z/', $name) !== 1 || preg_match('/\A[a-z]{2}(_[A-Z]{2})?\z/', $language) !== 1) {
            throw new \InvalidArgumentException('Invalid template name or language.');
        }
        $components = [];
        if ($bodyParams !== []) {
            $components[] = ['type' => 'body', 'parameters' => array_map(static fn($p) => ['type' => 'text',
                'text' => mb_substr(trim((string) preg_replace('/\s+/', ' ', (string) $p)), 0, 1024)], array_values($bodyParams))];
        }
        foreach (array_values($buttonPayloads) as $index => $payload) {
            $components[] = ['type' => 'button', 'sub_type' => 'quick_reply', 'index' => (string) $index,
                'parameters' => [['type' => 'payload', 'payload' => mb_substr((string) $payload, 0, 256)]]];
        }
        $template = ['name' => $name, 'language' => ['code' => $language]];
        if ($components !== []) {
            $template['components'] = $components;
        }
        return ['messaging_product' => 'whatsapp', 'recipient_type' => 'individual'] + $to
            + ['type' => 'template', 'template' => $template, 'biz_opaque_callback_data' => self::opaque($opaque)];
    }

    /** Interactive reply buttons (service window only). @param array<string,string> $to @param array<string,string> $buttons id=>title */
    public static function buttons(array $to, string $body, array $buttons, string $opaque): array
    {
        if ($buttons === [] || count($buttons) > 3) {
            throw new \InvalidArgumentException('1-3 reply buttons are required.');
        }
        $rows = [];
        foreach ($buttons as $id => $title) {
            if (preg_match('/\A[a-z0-9_:.-]{1,256}\z/', (string) $id) !== 1 || mb_strlen($title) < 1 || mb_strlen($title) > 20) {
                throw new \InvalidArgumentException('Invalid button.');
            }
            $rows[] = ['type' => 'reply', 'reply' => ['id' => (string) $id, 'title' => $title]];
        }
        return ['messaging_product' => 'whatsapp', 'recipient_type' => 'individual'] + $to
            + ['type' => 'interactive', 'interactive' => ['type' => 'button', 'body' => ['text' => mb_substr($body, 0, 1024)],
                'action' => ['buttons' => $rows]], 'biz_opaque_callback_data' => self::opaque($opaque)];
    }

    /** @param array<string,string> $to */
    public static function image(array $to, string $mediaId, string $opaque, string $caption = ''): array
    {
        return self::media('image', $to, $mediaId, $opaque, $caption);
    }

    /** @param array<string,string> $to */
    public static function video(array $to, string $mediaId, string $opaque, string $caption = ''): array
    {
        return self::media('video', $to, $mediaId, $opaque, $caption);
    }

    /** An uploaded file by its media id (service window only). @param array<string,string> $to */
    private static function media(string $type, array $to, string $mediaId, string $opaque, string $caption): array
    {
        $caption = trim($caption);
        if (preg_match('/\A\d{5,30}\z/', $mediaId) !== 1 || mb_strlen($caption) > 1024) {
            throw new \InvalidArgumentException('Invalid media id or caption over 1024 characters.');
        }
        return ['messaging_product' => 'whatsapp', 'recipient_type' => 'individual'] + $to
            + ['type' => $type, $type => ['id' => $mediaId] + ($caption === '' ? [] : ['caption' => $caption]),
                'biz_opaque_callback_data' => self::opaque($opaque)];
    }

    private static function opaque(string $value): string
    {
        if (preg_match('/\A[A-Za-z0-9._:-]{1,512}\z/', $value) !== 1) {
            throw new \InvalidArgumentException('Invalid opaque callback data.');
        }
        return $value;
    }
}

/** Webhook authentication primitives exactly as documented by Meta. */
final class WebhookSecurity
{
    /** GET handshake: returns the challenge to echo, or null to reject. */
    public static function handshake(?string $mode, ?string $token, ?string $challenge, ?string $expected): ?string
    {
        if ($mode !== 'subscribe' || $expected === null || $expected === '' || !is_string($token)
            || !hash_equals($expected, $token) || !is_string($challenge) || preg_match('/\A[A-Za-z0-9_-]{1,128}\z/', $challenge) !== 1) {
            return null;
        }
        return $challenge;
    }

    /** X-Hub-Signature-256: "sha256=" + HMAC-SHA256(raw body, App Secret). */
    public static function validSignature(string $rawBody, ?string $header, ?string $appSecret): bool
    {
        if ($appSecret === null || $appSecret === '' || !is_string($header) || !str_starts_with($header, 'sha256=')) {
            return false;
        }
        $given = strtolower(substr($header, 7));
        return preg_match('/\A[0-9a-f]{64}\z/', $given) === 1
            && hash_equals(hash_hmac('sha256', $rawBody, $appSecret), $given);
    }
}

/**
 * Normalizes `whatsapp_business_account` webhooks into typed events.
 * Identity is the BSUID (`user_id`); phone numbers may be absent and are hashed by callers.
 */
final class EventNormalizer
{
    public const MAX_BYTES = 3 * 1024 * 1024;
    private const TYPES = ['text', 'button', 'interactive', 'image', 'audio', 'video', 'document', 'sticker',
        'location', 'contacts', 'reaction', 'order', 'system', 'unsupported'];

    /** @return list<array<string,mixed>> each has 'kind' and a stable 'key' for deduplication */
    public static function normalize(string $raw): array
    {
        if (strlen($raw) > self::MAX_BYTES) {
            throw new \InvalidArgumentException('Webhook payload too large.');
        }
        $data = json_decode($raw, true, 64);
        if (!is_array($data) || ($data['object'] ?? null) !== 'whatsapp_business_account' || !is_array($data['entry'] ?? null)) {
            throw new \InvalidArgumentException('Not a WhatsApp Business Account webhook.');
        }
        $events = [];
        foreach (array_slice($data['entry'], 0, 1000) as $entry) {
            foreach (array_slice(is_array($entry['changes'] ?? null) ? $entry['changes'] : [], 0, 1000) as $change) {
                $field = (string) ($change['field'] ?? '');
                $value = is_array($change['value'] ?? null) ? $change['value'] : [];
                $phoneId = (string) ($value['metadata']['phone_number_id'] ?? '');
                if ($field === 'messages') {
                    $profiles = [];
                    foreach (is_array($value['contacts'] ?? null) ? $value['contacts'] : [] as $contact) {
                        $id = (string) ($contact['user_id'] ?? $contact['wa_id'] ?? '');
                        $profiles[$id] = ['name' => self::text($contact['profile']['name'] ?? null, 120),
                            'username' => self::text($contact['profile']['username'] ?? null, 64),
                            'wa_id' => self::digits($contact['wa_id'] ?? null)];
                    }
                    foreach (is_array($value['messages'] ?? null) ? $value['messages'] : [] as $message) {
                        $event = self::message($message, $profiles, $phoneId);
                        if ($event !== null) { $events[] = $event; }
                    }
                    foreach (is_array($value['statuses'] ?? null) ? $value['statuses'] : [] as $status) {
                        $event = self::status($status, $phoneId);
                        if ($event !== null) { $events[] = $event; }
                    }
                } elseif ($field === 'smb_message_echoes') {
                    // What the business wrote in the WhatsApp Business app, never a customer message.
                    foreach (is_array($value['message_echoes'] ?? null) ? $value['message_echoes'] : [] as $echo) {
                        $event = self::echoed($echo, $phoneId);
                        if ($event !== null) { $events[] = $event; }
                    }
                } elseif ($field === 'message_template_status_update') {
                    $name = (string) ($value['message_template_name'] ?? '');
                    if ($name !== '') {
                        $events[] = ['kind' => 'template_status', 'name' => $name,
                            'language' => (string) ($value['message_template_language'] ?? ''),
                            'status' => strtoupper((string) ($value['event'] ?? '')),
                            'reason' => self::text($value['reason'] ?? null, 200),
                            'key' => 'tpl:' . hash('sha256', $name . '|' . ($value['message_template_id'] ?? '') . '|'
                                . ($value['event'] ?? '') . '|' . ($entry['time'] ?? ''))];
                    }
                } elseif ($field === 'user_preferences') {
                    foreach (is_array($value['user_preferences'] ?? null) ? $value['user_preferences'] : [] as $pref) {
                        $bsuid = (string) ($pref['user_id'] ?? '');
                        $phone = self::digits($pref['wa_id'] ?? null);
                        $choice = strtolower((string) ($pref['value'] ?? ''));
                        if (($bsuid !== '' || $phone !== null) && in_array($choice, ['stop', 'resume'], true)) {
                            $events[] = ['kind' => 'preference', 'bsuid' => $bsuid !== '' ? $bsuid : null, 'phone' => $phone,
                                'category' => (string) ($pref['category'] ?? 'marketing_messages'), 'value' => $choice,
                                'timestamp' => (int) ($pref['timestamp'] ?? 0),
                                'key' => 'pref:' . hash('sha256', $bsuid . '|' . $phone . '|' . $choice . '|' . ($pref['timestamp'] ?? ''))];
                        }
                    }
                }
            }
        }
        return $events;
    }

    private static function text(mixed $value, int $max): ?string
    {
        if (!is_string($value)) { return null; }
        $value = trim((string) preg_replace('/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/u', '', $value));
        return $value === '' ? null : mb_substr($value, 0, $max);
    }

    private static function digits(mixed $value): ?string
    {
        return is_string($value) && preg_match('/\A\d{8,15}\z/', $value) === 1 ? $value : null;
    }

    /** @param array<string,array<string,?string>> $profiles */
    private static function message(mixed $m, array $profiles, string $phoneId): ?array
    {
        if (!is_array($m) || !is_string($m['id'] ?? null) || $m['id'] === '') {
            return null;
        }
        $type = in_array($m['type'] ?? '', self::TYPES, true) ? (string) $m['type'] : 'unsupported';
        $bsuid = (string) ($m['from_user_id'] ?? '');
        $phone = self::digits($m['from'] ?? null);
        $profile = $profiles[$bsuid] ?? ($phone !== null ? ($profiles[$phone] ?? []) : []);
        $phone ??= $profile['wa_id'] ?? null;
        if ($bsuid === '' && $phone === null) {
            return null;
        }
        $event = ['kind' => 'message', 'wamid' => mb_substr($m['id'], 0, 191), 'bsuid' => $bsuid !== '' ? $bsuid : null,
            'phone' => $phone, 'name' => $profile['name'] ?? null, 'username' => $profile['username'] ?? null,
            'timestamp' => (int) ($m['timestamp'] ?? 0), 'type' => $type, 'phone_number_id' => $phoneId,
            'text' => null, 'reply_id' => null, 'reply_title' => null, 'media' => null,
            'context_wamid' => self::text($m['context']['id'] ?? null, 191), 'key' => 'msg:' . $m['id'],
            // The ad or post that opened the chat: what the customer means by "I want more information".
            'ad' => self::text(trim(($m['referral']['headline'] ?? '') . '. ' . ($m['referral']['body'] ?? ''), '. '), 500)];
        switch ($type) {
            case 'text':
                $event['text'] = self::text($m['text']['body'] ?? null, 4096);
                break;
            case 'button':
                $event['reply_id'] = self::text($m['button']['payload'] ?? null, 256);
                $event['reply_title'] = self::text($m['button']['text'] ?? null, 256);
                $event['text'] = $event['reply_title'];
                break;
            case 'interactive':
                $reply = $m['interactive']['button_reply'] ?? $m['interactive']['list_reply'] ?? [];
                $event['reply_id'] = self::text($reply['id'] ?? null, 256);
                $event['reply_title'] = self::text($reply['title'] ?? null, 256);
                $event['text'] = $event['reply_title'];
                break;
            case 'image': case 'audio': case 'video': case 'document': case 'sticker':
                $media = is_array($m[$type] ?? null) ? $m[$type] : [];
                $event['media'] = ['id' => self::text($media['id'] ?? null, 64), 'mime_type' => self::text($media['mime_type'] ?? null, 100),
                    'sha256' => self::text($media['sha256'] ?? null, 128), 'voice' => ($media['voice'] ?? false) === true];
                $event['text'] = self::text($media['caption'] ?? null, 1024);
                break;
            case 'location':
                $event['text'] = self::text(trim(($m['location']['name'] ?? '') . ' ' . ($m['location']['address'] ?? '')), 500);
                break;
            case 'system':
                $event['text'] = self::text($m['system']['body'] ?? null, 500);
                $event['system_new_bsuid'] = self::text($m['system']['user_id'] ?? null, 140);
                break;
        }
        return $event;
    }

    /** An app message (`echo`), or a later deletion or edit of one. The customer is `to` / `to_user_id`. */
    private static function echoed(mixed $e, string $phoneId): ?array
    {
        if (!is_array($e)) { return null; }
        foreach (['to', 'to_user_id'] as $recipient) {
            if (isset($e[$recipient]) && !is_string($e[$recipient])) { return null; }
        }
        if (($e['to_user_id'] ?? '') !== '' && !Phone::isBsuid($e['to_user_id'])) { return null; }
        $customer = ['id' => $e['id'] ?? null, 'from' => $e['to'] ?? null, 'from_user_id' => $e['to_user_id'] ?? null,
            'timestamp' => $e['timestamp'] ?? 0];
        $type = $e['type'] ?? '';
        if ($type !== 'revoke' && $type !== 'edit') {
            $event = self::message($customer + $e, [], $phoneId);
            // The app announces an album before its files: kept as an echo, but it is not a message to read.
            if ($event !== null && $type === 'unsupported' && ($e['unsupported']['type'] ?? null) === 'album') { $event['type'] = 'album'; }
            return $event === null ? null : ['kind' => 'echo', 'key' => 'echo:' . $event['wamid']] + $event;
        }
        $change = is_array($e[$type] ?? null) ? $e[$type] : [];
        $original = self::text($change['original_message_id'] ?? null, 191);
        $new = $type === 'edit' && is_array($change['message'] ?? null) ? $change['message'] : [];
        $event = self::message($customer + ['type' => $new['type'] ?? ''] + $new, [], $phoneId);
        if ($event === null || $original === null) { return null; }
        if ($type === 'edit') {
            // Only a new text, or a new (possibly empty) caption, is an edit the chat can show.
            $readable = $event['type'] === 'text' ? $event['text'] !== null
                : in_array($event['type'], ['image', 'video', 'document'], true) && is_array($new[$event['type']] ?? null);
            if (!$readable) { return null; }
        }
        return ['kind' => 'echo_' . $type, 'wamid' => $event['wamid'], 'original' => $original, 'bsuid' => $event['bsuid'],
            'phone' => $event['phone'], 'phone_number_id' => $phoneId, 'timestamp' => $event['timestamp'],
            'text' => $type === 'edit' ? $event['text'] : null,
            'key' => 'echo_' . $type . ':' . hash('sha256', $event['wamid'] . '|' . $original . '|' . $event['timestamp'] . '|' . $event['text'])];
    }

    private static function status(mixed $s, string $phoneId): ?array
    {
        $states = ['sent', 'delivered', 'read', 'failed', 'played'];
        if (!is_array($s) || !is_string($s['id'] ?? null) || !in_array($s['status'] ?? '', $states, true)) {
            return null;
        }
        $errors = [];
        foreach (is_array($s['errors'] ?? null) ? array_slice($s['errors'], 0, 5) : [] as $error) {
            $errors[] = ['code' => (int) ($error['code'] ?? 0), 'title' => self::text($error['title'] ?? null, 200)];
        }
        $pricing = is_array($s['pricing'] ?? null) ? $s['pricing'] : [];
        return ['kind' => 'status', 'wamid' => mb_substr($s['id'], 0, 191), 'status' => $s['status'],
            'timestamp' => (int) ($s['timestamp'] ?? 0), 'bsuid' => self::text($s['recipient_user_id'] ?? null, 140),
            'phone' => self::digits($s['recipient_id'] ?? null), 'opaque' => self::text($s['biz_opaque_callback_data'] ?? null, 512),
            'errors' => $errors, 'pricing_category' => self::text($pricing['category'] ?? null, 40),
            'pricing_type' => self::text($pricing['type'] ?? null, 40), 'phone_number_id' => $phoneId,
            'key' => 'st:' . $s['id'] . ':' . $s['status']];
    }
}
