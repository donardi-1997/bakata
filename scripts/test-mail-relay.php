<?php
/**
 * Invoked inside a disposable PHP container (never by WordPress runtime).
 * Usage: php test-mail-relay.php <mode>
 * PHPMailer is WordPress's own copy (MAIL_RELAY_PHPMAILER_DIR).
 */
declare(strict_types=1);

use PHPMailer\PHPMailer\PHPMailer;

$mode = $argv[1] ?? '';
$dir = getenv('MAIL_RELAY_PHPMAILER_DIR') ?: '/usr/src/wordpress/wp-includes/PHPMailer';
$core = getenv('MAIL_RELAY_CORE_DIR') ?: '/candidate/wp-content/plugins/bakata-core';
require $dir . '/Exception.php';
require $dir . '/PHPMailer.php';
require $dir . '/SMTP.php';

$GLOBALS['actions'] = [];
function add_action(string $hook, $callback, int $priority = 10, int $args = 1): bool
{
    $GLOBALS['actions'][] = [$hook, $callback, $priority, $args];
    return true;
}

if (str_starts_with($mode, 'configured')) {
    define('BAKATA_COMMERCE_PROXY_CONFIG', '/run/commerce-secrets/client.json');
}
require $core . '/src/Commerce/MailRelay.php';
\Bakata\Core\Commerce\MailRelay::register();

function fail(string $message): never
{
    fwrite(STDERR, "FAIL: {$message}\n");
    exit(1);
}

function mailer(string $host = 'mail.spacemail.com', int $port = 465, string $secure = 'ssl'): PHPMailer
{
    $mail = new PHPMailer(true);
    $mail->isSMTP();
    $mail->Host = $host;
    $mail->Port = $port;
    $mail->SMTPSecure = $secure;
    $mail->SMTPAuth = true;
    $mail->Username = 'shop@bakata.store';
    $mail->Password = 'not-a-secret';
    $mail->Timeout = 8;
    $mail->setFrom('shop@bakata.store', 'Bakata');
    $mail->addAddress('buyer@example.test');
    $mail->Subject = 'relay proof';
    $mail->Body = 'relay proof body';
    return $mail;
}

function run_hook(PHPMailer $mail): void
{
    foreach ($GLOBALS['actions'] as [$hook, $callback]) {
        if ($hook === 'phpmailer_init') {
            $callback($mail);
        }
    }
}

if ($mode === 'unconfigured') {
    if ($GLOBALS['actions'] !== []) {
        fail('hook registered without a configured commerce proxy');
    }
    $mail = mailer();
    run_hook($mail);
    if ($mail->Host !== 'mail.spacemail.com' || $mail->SMTPOptions !== []) {
        fail('mailer changed without a configured commerce proxy');
    }
    echo "ok\n";
    exit(0);
}

if ($mode === 'configured') {
    if (count($GLOBALS['actions']) !== 1) {
        fail('expected exactly one action');
    }
    [$hook, $callback, $priority, $args] = $GLOBALS['actions'][0];
    if ($hook !== 'phpmailer_init' || $priority !== PHP_INT_MAX || $args !== 1) {
        fail('hook must be phpmailer_init at the latest priority');
    }
    $mail = mailer('MAIL.Spacemail.com');
    run_hook($mail);
    if ($mail->Host !== 'bakata-commerce-proxy' || $mail->Port !== 465 || $mail->SMTPSecure !== 'ssl') {
        fail('mail.spacemail.com must be reached through the gateway alias on 465/ssl');
    }
    $ssl = $mail->SMTPOptions['ssl'] ?? [];
    if (($ssl['verify_peer'] ?? null) !== true || ($ssl['verify_peer_name'] ?? null) !== true
        || ($ssl['allow_self_signed'] ?? null) !== false || ($ssl['peer_name'] ?? null) !== 'mail.spacemail.com') {
        fail('certificate must be verified for mail.spacemail.com');
    }
    if ($mail->Username !== 'shop@bakata.store' || $mail->SMTPAuth !== true) {
        fail('credentials must be untouched');
    }
    // A weaker earlier configuration is overridden, other options are kept.
    $weak = mailer();
    $weak->SMTPOptions = ['ssl' => ['verify_peer' => false, 'verify_peer_name' => false,
        'allow_self_signed' => true, 'peer_name' => 'evil.example', 'crypto_method' => 1]];
    run_hook($weak);
    $ssl = $weak->SMTPOptions['ssl'];
    if ($ssl['verify_peer'] !== true || $ssl['verify_peer_name'] !== true
        || $ssl['allow_self_signed'] !== false || $ssl['peer_name'] !== 'mail.spacemail.com') {
        fail('weak verification options survived');
    }
    // Everything else is left alone.
    $cases = [
        'other host' => mailer('smtp.example.test'),
        'lookalike host' => mailer('mail.spacemail.com.evil.example'),
        'subdomain' => mailer('x.mail.spacemail.com'),
        'port 587' => mailer('mail.spacemail.com', 587, 'tls'),
        'no encryption' => mailer('mail.spacemail.com', 465, ''),
    ];
    $other = mailer();
    $other->Mailer = 'mail';
    $cases['not smtp'] = $other;
    foreach ($cases as $name => $candidate) {
        $before = [$candidate->Host, $candidate->Port, $candidate->SMTPSecure, $candidate->SMTPOptions];
        run_hook($candidate);
        if ($before !== [$candidate->Host, $candidate->Port, $candidate->SMTPSecure, $candidate->SMTPOptions]) {
            fail("{$name} must not be rewritten");
        }
    }
    echo "ok\n";
    exit(0);
}

if ($mode === 'configured-send' || $mode === 'configured-send-weak') {
    $mail = mailer();
    if ($mode === 'configured-send-weak') {
        $mail->SMTPOptions = ['ssl' => ['verify_peer' => false, 'verify_peer_name' => false,
            'allow_self_signed' => true]];
    }
    run_hook($mail);
    try {
        $sent = $mail->send();
        echo json_encode(['sent' => $sent, 'error' => $mail->ErrorInfo]), "\n";
    } catch (\Throwable $e) {
        echo json_encode(['sent' => false, 'error' => $e->getMessage()]), "\n";
    }
    exit(0);
}

if ($mode === 'unconfigured-send') {
    $mail = mailer();
    run_hook($mail);
    try {
        echo json_encode(['sent' => $mail->send(), 'error' => $mail->ErrorInfo]), "\n";
    } catch (\Throwable $e) {
        echo json_encode(['sent' => false, 'error' => $e->getMessage()]), "\n";
    }
    exit(0);
}

fwrite(STDERR, "unknown mode\n");
exit(2);
