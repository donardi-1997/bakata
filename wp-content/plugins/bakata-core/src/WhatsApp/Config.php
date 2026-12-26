<?php
declare(strict_types=1);

namespace Bakata\Core\WhatsApp;

interface Clock
{
    public function now(): int;
}

final class SystemClock implements Clock
{
    public function now(): int { return time(); }
}

final class FixedClock implements Clock
{
    public function __construct(private int $now) {}
    public function now(): int { return $this->now; }
    public function advance(int $seconds): void { $this->now += $seconds; }
}

/**
 * Non-secret settings plus read-only access to secrets.
 *
 * Secrets come only from wp-config constants or environment variables
 * (BAKATA_BCC_*). They are never stored in the database, options, logs or Git.
 * Every commercial effect is disabled by default and gated twice: by its own
 * flag and by the emergency kill switch.
 */
final class Config
{
    public const OPTION = 'bakata_bcc_settings';
    public const KILL_OPTION = 'bakata_bcc_kill_switch';
    public const SECRETS = ['ACCESS_TOKEN', 'APP_SECRET', 'VERIFY_TOKEN', 'AI_API_KEY', 'HASH_KEY',
        'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN'];
    public const FLAGS = ['live_send', 'campaigns', 'order_writes', 'ai_external', 'media_ai'];

    /** Set by the current settings form: from here on every stored value is a deliberate choice. */
    public const SETTINGS_VERSION = 3;

    public const DEFAULTS = [
        'settings_version' => 0,
        'graph_version' => 'v24.0',
        'phone_number_id' => '',
        'waba_id' => '',
        'timezone' => 'America/Bogota',
        'language' => 'es_CO',
        'live_send' => false,
        'campaigns' => false,
        'order_writes' => false,
        'auto_reply' => false,
        'ask_permission' => true,
        'ai_external' => false,
        'media_ai' => false,
        'ai_provider' => 'rules',
        'ai_model' => '',
        'ai_endpoint' => '',
        'bedrock_region' => 'us-east-1',
        'bedrock_model_id' => 'amazon.nova-lite-v1:0',
        'ai_max_output_tokens' => 400,
        'ai_timeout_seconds' => 15,
        'ai_budget_micros_usd' => 0,
        'ai_daily_call_cap' => 200,
        'ai_cache_ttl' => 0,
        'ai_input_price_micros_per_mtok' => 60000,
        'ai_output_price_micros_per_mtok' => 240000,
        // 0 = no cap: messages are not limited by the store, only an amount the operator chooses stops them.
        'monthly_budget_minor' => 0,
        'daily_message_cap' => 0,
        // Ley 2300 de 2023 (arts. 3 and 5): at most one advertising contact per customer and day.
        'marketing_per_contact_days' => 1,
        'retention_days' => 180,
        // Estimated per-message prices in COP minor units; replace with Meta's rate card for Colombia.
        'price_marketing_minor' => 0,
        'price_utility_minor' => 0,
        'price_authentication_minor' => 0,
        'price_service_minor' => 0,
        'checkout_base_url' => '',
        'catalog_base_url' => '',
        'faq_auto_handoff_after' => 3,
        'tone' => 'neutral',
        'attention_window' => 'colombia',
        'attention_start' => '07:00',
        'attention_end' => '19:00',
        'attention_saturday_start' => '08:00',
        'attention_saturday_end' => '15:00',
        'policy_shipping' => '',
        'policy_returns' => '',
        'policy_payment' => '',
        // Who sells: only name and tax number are told to customers. Never an address or a personal phone.
        'seller_name' => '',
        'seller_nit' => '',
        'seller_contact' => '',
        'breaker_threshold' => 5,
        'breaker_cooldown' => 900,
    ];

    /** @var array<string,mixed> */
    private array $settings;
    /** @var \Closure(string):?string */
    private \Closure $secrets;

    /**
     * @param array<string,mixed> $settings
     * @param callable(string):?string $secrets
     */
    public function __construct(array $settings = [], ?callable $secrets = null, private bool $killSwitch = false)
    {
        $this->settings = self::sanitize($settings);
        $this->secrets = \Closure::fromCallable($secrets ?? static fn(string $name): ?string => null);
    }

    public static function fromWordPress(): self
    {
        $stored = function_exists('get_option') ? get_option(self::OPTION, []) : [];
        $kill = (defined('BAKATA_BCC_KILL_SWITCH') && constant('BAKATA_BCC_KILL_SWITCH') === true)
            || (function_exists('get_option') && get_option(self::KILL_OPTION, '0') === '1');
        return new self(is_array($stored) ? self::withoutFormerDefaults($stored) : [], [self::class, 'environmentSecret'], $kill);
    }

    /**
     * Older settings forms stored every field, so former defaults ended up saved without anyone choosing them: the caps,
     * and a text about payments that the form did not even show. Exactly those values are ignored; any other value, and
     * whatever is saved by the current form, is the operator's decision and is kept.
     */
    private static function withoutFormerDefaults(array $stored): array
    {
        $version = (int) ($stored['settings_version'] ?? 0);
        $formers = $version < 2 ? ['daily_message_cap' => 200, 'marketing_per_contact_days' => 7] : [];
        if ($version < 3) {
            $formers['policy_payment'] = 'Pago contra entrega en efectivo al recibir el pedido.';
        }
        foreach ($formers as $key => $former) {
            if (isset($stored[$key]) && is_scalar($stored[$key]) && (string) $stored[$key] === (string) $former) {
                unset($stored[$key]);
            }
        }
        return $stored;
    }

    public static function environmentSecret(string $name): ?string
    {
        if (!in_array($name, self::SECRETS, true)) {
            return null;
        }
        $key = 'BAKATA_BCC_' . $name;
        $value = defined($key) ? constant($key) : getenv($key);
        return is_string($value) && $value !== '' ? $value : null;
    }

    /** @param array<string,mixed> $input @return array<string,mixed> */
    public static function sanitize(array $input): array
    {
        $out = self::DEFAULTS;
        foreach (self::DEFAULTS as $key => $default) {
            if (!array_key_exists($key, $input)) {
                continue;
            }
            $value = $input[$key];
            if (is_bool($default)) {
                $out[$key] = $value === true || $value === '1' || $value === 1;
            } elseif (is_int($default)) {
                $out[$key] = is_numeric($value) ? max(0, min(1_000_000_000_000, (int) $value)) : $default;
            } else {
                $out[$key] = is_string($value) ? trim(strip_tags($value)) : $default;
            }
        }
        if (preg_match('/\Av\d{2}\.0\z/', (string) $out['graph_version']) !== 1) {
            $out['graph_version'] = self::DEFAULTS['graph_version'];
        }
        foreach (['phone_number_id', 'waba_id'] as $id) {
            if ($out[$id] !== '' && preg_match('/\A\d{5,30}\z/', (string) $out[$id]) !== 1) {
                $out[$id] = '';
            }
        }
        if (!in_array($out['ai_provider'], ['rules', 'openai_compatible', 'anthropic', 'bedrock'], true)) {
            $out['ai_provider'] = 'rules';
        }
        foreach (['ai_endpoint', 'checkout_base_url', 'catalog_base_url'] as $url) {
            if ($out[$url] !== '' && preg_match('#\Ahttps://[^\s]+\z#', (string) $out[$url]) !== 1) {
                $out[$url] = '';
            }
        }
        if (preg_match('/\A[a-z]{2}(?:-[a-z]+)+-\d\z/', (string) $out['bedrock_region']) !== 1) {
            $out['bedrock_region'] = self::DEFAULTS['bedrock_region'];
        }
        if (preg_match('/\A[a-zA-Z0-9][a-zA-Z0-9._:-]{1,120}\z/', (string) $out['bedrock_model_id']) !== 1) {
            $out['bedrock_model_id'] = self::DEFAULTS['bedrock_model_id'];
        }
        $out['ai_max_output_tokens'] = max(64, min(4096, (int) $out['ai_max_output_tokens']));
        $out['ai_timeout_seconds'] = max(3, min(30, (int) $out['ai_timeout_seconds']));
        $out['ai_budget_micros_usd'] = max(0, min(1_000_000_000_000, (int) $out['ai_budget_micros_usd']));
        $out['ai_daily_call_cap'] = max(0, min(100000, (int) $out['ai_daily_call_cap']));
        $out['ai_cache_ttl'] = max(0, min(86400, (int) $out['ai_cache_ttl']));
        $out['ai_input_price_micros_per_mtok'] = max(0, min(1_000_000_000, (int) $out['ai_input_price_micros_per_mtok']));
        $out['ai_output_price_micros_per_mtok'] = max(0, min(1_000_000_000, (int) $out['ai_output_price_micros_per_mtok']));
        foreach (['policy_shipping', 'policy_returns', 'policy_payment'] as $text) {
            $out[$text] = trim(mb_substr((string) $out[$text], 0, 1000));
        }
        $out['seller_name'] = mb_substr((string) $out['seller_name'], 0, 120);
        $out['seller_contact'] = mb_substr((string) $out['seller_contact'], 0, 160);
        $out['seller_nit'] = preg_match('/\A[0-9.]{6,15}(?:-[0-9])?\z/', $out['seller_nit'] = str_replace(' ', '', (string) $out['seller_nit'])) === 1 ? $out['seller_nit'] : '';
        $out['retention_days'] = max(30, min(1825, (int) $out['retention_days']));
        $out['daily_message_cap'] = max(0, min(100000, (int) $out['daily_message_cap']));
        $out['marketing_per_contact_days'] = max(1, min(90, (int) $out['marketing_per_contact_days']));
        $out['breaker_threshold'] = max(1, min(100, (int) $out['breaker_threshold']));
        $out['breaker_cooldown'] = max(60, min(86400, (int) $out['breaker_cooldown']));
        $out['faq_auto_handoff_after'] = max(1, min(10, (int) $out['faq_auto_handoff_after']));
        if (!in_array($out['tone'], ['neutral', 'friendly', 'formal'], true)) {
            $out['tone'] = 'neutral';
        }
        if (!in_array($out['attention_window'], ['colombia', 'always'], true)) {
            $out['attention_window'] = 'colombia';
        }
        foreach (['attention_start', 'attention_end', 'attention_saturday_start', 'attention_saturday_end'] as $key) {
            $value = trim((string) $out[$key]);
            $out[$key] = preg_match('/\A(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\z/', $value) === 1
                ? substr($value, 0, 5) : self::DEFAULTS[$key];
        }
        if (self::minutes($out['attention_start']) >= self::minutes($out['attention_end'])) {
            $out['attention_start'] = self::DEFAULTS['attention_start'];
            $out['attention_end'] = self::DEFAULTS['attention_end'];
        }
        if (self::minutes($out['attention_saturday_start']) >= self::minutes($out['attention_saturday_end'])) {
            $out['attention_saturday_start'] = self::DEFAULTS['attention_saturday_start'];
            $out['attention_saturday_end'] = self::DEFAULTS['attention_saturday_end'];
        }
        return $out;
    }

    /** Minutes since midnight for a validated HH:MM value. */
    public static function minutes(string $hm): int
    {
        [$hours, $minutes] = array_map('intval', explode(':', $hm));
        return $hours * 60 + $minutes;
    }

    /** Instruction appended to optional AI prompts; it never weakens grounding. */
    public function toneInstruction(): string
    {
        return match ($this->settings['tone']) {
            'friendly' => 'Usa un tono cercano y amable, sin exageraciones ni emojis excesivos.',
            'formal' => 'Usa un tono formal y preciso, sin coloquialismos.',
            default => 'Usa un tono neutral, claro y breve.',
        };
    }

    public function get(string $key): mixed
    {
        return $this->settings[$key] ?? null;
    }

    /** @return array<string,mixed> */
    public function all(): array
    {
        return $this->settings;
    }

    public function secret(string $name): ?string
    {
        return in_array($name, self::SECRETS, true) ? ($this->secrets)($name) : null;
    }

    public function hasSecret(string $name): bool
    {
        return $this->secret($name) !== null;
    }

    public function killSwitch(): bool
    {
        return $this->killSwitch;
    }

    /** Live sending needs every gate: no kill switch, explicit flag, phone id and token. */
    public function liveSendAllowed(): bool
    {
        return !$this->killSwitch && $this->settings['live_send'] === true
            && $this->settings['phone_number_id'] !== '' && $this->hasSecret('ACCESS_TOKEN');
    }

    public function campaignsAllowed(): bool
    {
        return $this->liveSendAllowed() && $this->settings['campaigns'] === true;
    }

    public function orderWritesAllowed(): bool
    {
        return !$this->killSwitch && $this->settings['order_writes'] === true;
    }

    public function externalAiAllowed(): bool
    {
        if ($this->killSwitch || $this->settings['ai_external'] !== true) {
            return false;
        }
        return match ($this->settings['ai_provider']) {
            'bedrock' => $this->hasSecret('AWS_ACCESS_KEY_ID') && $this->hasSecret('AWS_SECRET_ACCESS_KEY'),
            'openai_compatible', 'anthropic' => $this->hasSecret('AI_API_KEY'),
            default => false,
        };
    }

    /** Bedrock additionally requires the explicit bedrock provider; rules remain the default. */
    public function bedrockAllowed(): bool
    {
        return $this->externalAiAllowed() && $this->settings['ai_provider'] === 'bedrock';
    }

    public function mediaAiAllowed(): bool
    {
        return $this->externalAiAllowed() && $this->settings['media_ai'] === true;
    }

    /** Keyed hash for phone numbers: links orders and contacts without storing the number. */
    public function phoneHash(string $e164Digits): string
    {
        $key = $this->secret('HASH_KEY') ?? (function_exists('wp_salt') ? wp_salt('auth') : 'bakata-bcc-test-key');
        return hash_hmac('sha256', 'phone:' . $e164Digits, $key);
    }

    /** @return array<string,bool> status for the admin page; never exposes values */
    public function secretStatus(): array
    {
        $out = [];
        foreach (self::SECRETS as $name) {
            $out[$name] = $this->hasSecret($name);
        }
        return $out;
    }
}

/** Colombian phone normalization to E.164 digits (no plus sign). */
final class Phone
{
    public static function normalize(string $raw, string $defaultCountry = '57'): ?string
    {
        $digits = preg_replace('/\D+/', '', $raw) ?? '';
        if (str_starts_with(trim($raw), '+')) {
            return strlen($digits) >= 8 && strlen($digits) <= 15 ? $digits : null;
        }
        if (strlen($digits) === 10 && str_starts_with($digits, '3')) {
            return $defaultCountry . $digits;
        }
        if (strlen($digits) === 12 && str_starts_with($digits, '573')) {
            return $digits;
        }
        return strlen($digits) >= 11 && strlen($digits) <= 15 && !str_starts_with($digits, '0') ? $digits : null;
    }

    public static function last4(string $digits): string
    {
        return substr($digits, -4);
    }

    public static function isBsuid(string $value): bool
    {
        return preg_match('/\A[A-Z]{2}\.(?:ENT\.)?[A-Za-z0-9]{1,128}\z/', $value) === 1;
    }
}
