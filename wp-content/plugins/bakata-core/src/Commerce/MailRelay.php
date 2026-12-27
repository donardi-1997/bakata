<?php
/**
 * Routes SMTPS for the one reviewed mail host through the commerce gateway's
 * raw TCP relay. The relay does not terminate TLS: the certificate is verified
 * here, for the real host name, not for the gateway alias.
 */
declare(strict_types=1);

namespace Bakata\Core\Commerce;

final class MailRelay
{
    private const MAIL_HOST = 'mail.spacemail.com';
    private const MAIL_PORT = 465;
    private const GATEWAY = 'bakata-commerce-proxy';

    public static function register(): void
    {
        if (!self::configured()) {
            return;
        }
        // Late: after WP Mail SMTP and any other plugin has set the mailer.
        add_action('phpmailer_init', [self::class, 'configure'], PHP_INT_MAX, 1);
    }

    public static function configure(object $mailer): void
    {
        if (!self::configured()
            || ($mailer->Mailer ?? '') !== 'smtp'
            || !is_string($mailer->Host ?? null)
            || strtolower(trim($mailer->Host)) !== self::MAIL_HOST
            || (int) ($mailer->Port ?? 0) !== self::MAIL_PORT
            || ($mailer->SMTPSecure ?? '') !== 'ssl') {
            return;
        }
        $options = is_array($mailer->SMTPOptions ?? null) ? $mailer->SMTPOptions : [];
        $ssl = is_array($options['ssl'] ?? null) ? $options['ssl'] : [];
        // Verification cannot be weakened by an earlier plugin or setting.
        $options['ssl'] = array_merge($ssl, [
            'verify_peer' => true,
            'verify_peer_name' => true,
            'allow_self_signed' => false,
            'peer_name' => self::MAIL_HOST,
        ]);
        $mailer->SMTPOptions = $options;
        $mailer->Host = self::GATEWAY;
    }

    private static function configured(): bool
    {
        return defined('BAKATA_COMMERCE_PROXY_CONFIG')
            && is_string(constant('BAKATA_COMMERCE_PROXY_CONFIG'))
            && constant('BAKATA_COMMERCE_PROXY_CONFIG') !== '';
    }
}
