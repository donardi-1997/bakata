<?php
declare(strict_types=1);

// Offline fixtures for PaidAmountCheck: a Mercado Pago order never becomes paid by itself for less than its total.
// The browser/HTTP proof with real stored orders is in docs/open-sales.md (replica run).

if (!getenv('BAKATA_REAL_WP')) {   // the fakes below stand in for WordPress; with the real one they would clash
function add_filter(string $hook, callable $cb, int $priority = 10, int $args = 1): void
{
    $GLOBALS['hooks'][$hook][] = [$cb, $priority];
}
function add_action(string $hook, callable $cb, int $priority = 10, int $args = 1): void
{
    add_filter($hook, $cb, $priority, $args);
}
function apply_filters(string $hook, $value, ...$args)
{
    foreach ($GLOBALS['hooks'][$hook] ?? [] as [$cb]) { $value = $cb($value, ...$args); }
    return $value;
}
function do_action(string $hook, ...$args): void { foreach ($GLOBALS['hooks'][$hook] ?? [] as [$cb]) { $cb(...$args); } }
function wc_get_is_paid_statuses(): array { return ['processing', 'completed']; }
function wc_price($amount): string { return (string) $amount; }
function is_user_logged_in(): bool { return $GLOBALS['manager'] ?? false; }
function current_user_can(string $cap): bool { return ($GLOBALS['manager'] ?? false) && $cap === 'manage_woocommerce'; }
}

final class FakeOrder
{
    public array $meta = [];
    public array $notes = [];
    public ?int $paid_date = 1;
    public ?int $saved_paid_date = null;
    public array $saved = [];
    public int $completions = 0;
    public function __construct(
        private int $id,
        private string $method,
        private float $total,
        private string $currency = 'COP',
        private string $status = 'pending'
    ) {}
    public function get_id(): int { return $this->id; }
    public function get_payment_method(): string { return $this->method; }
    public function get_total(): string { return (string) $this->total; }
    public function get_currency(): string { return $this->currency; }
    public function get_status(): string { return $this->status; }
    /** Like WC_Order::set_status() 11.3.1: a changed status runs maybe_set_date_paid(), which reads the status filter. */
    public function set_status(string $s): void
    {
        $from = $this->status;
        $this->status = $s;
        if ($from !== $s && !$this->paid_date) {
            $paidStatus = apply_filters('woocommerce_payment_complete_order_status', 'processing', $this->id, $this);
            if ($this->status === $paidStatus || ($paidStatus === 'processing' && $this->status === 'completed')) { $this->paid_date = 2; }
        }
    }
    public function update_status(string $s): void { $this->set_status($s); $this->save(); }
    public function save(): void
    {
        do_action('woocommerce_before_order_object_save', $this);
        $this->saved_paid_date = $this->paid_date;
        $this->saved[] = $this->status;
    }
    /** Like WC_Order::payment_complete() 11.3.1: date paid first, status filter, save, then the completion action. */
    public function payment_complete(): void
    {
        if (!in_array($this->status, apply_filters('woocommerce_valid_order_statuses_for_payment_complete', ['pending', 'on-hold', 'failed'], $this), true)) { return; }
        $this->paid_date ??= 3;
        $this->set_status(apply_filters('woocommerce_payment_complete_order_status', 'processing', $this->id, $this));
        $this->save();
        $this->completions++;
    }
    public function set_date_paid($d): void { $this->paid_date = $d; }
    public function get_date_paid($context = 'view') { return $this->paid_date; }
    /** Like WC_Data::get_base_data(): what is saved, without pending changes. */
    public function get_base_data(): array { return ['date_paid' => $this->saved_paid_date]; }
    public function get_meta(string $k, bool $single = true) { return $this->meta[$k] ?? ''; }
    public function update_meta_data(string $k, $v): void { $this->meta[$k] = $v; }
    public function add_order_note(string $n, int $customer = 0): int { $this->notes[] = [$n, $customer]; return count($this->notes); }
    /** What the plugin stores for a payment its notification handled. */
    public function payment(string $id, string $line): self
    {
        $this->meta['Mercado Pago - Payment ' . $id] = $line;
        $this->meta['_Mercado_Pago_Payment_IDs'] = $id;
        return $this;
    }
}

function line(string $amount, string $paid, string $coupon = '0', string $refund = '0'): string
{
    return "[Date 2026-12-26 10:00:00]/[Amount $amount]/[Paid $paid]/[Coupon $coupon]/[Refund $refund]";
}
function check(bool $ok, string $label): void
{
    if (!$ok) { throw new RuntimeException('PaidAmountCheck: ' . $label); }
    echo "ok: $label\n";
}

if ($replicaRoot = getenv('BAKATA_REAL_WP')) {   // the same rules on real WooCommerce orders and a real database (replica)
    $_SERVER['HTTP_HOST'] = getenv('BAKATA_REAL_HOST') ?: 'localhost';
    require $replicaRoot . '/wp-load.php';
    $admin = get_users(['role' => 'administrator', 'number' => 1])[0]->ID;
    $mk = static function (string $total, ?string $pay = null): int {
        $p = new WC_Product_Simple(); $p->set_name('t'); $p->set_regular_price($total); $p->save();
        $o = wc_create_order(['status' => 'pending']);
        $o->add_product($p, 1); $o->set_currency('COP'); $o->set_payment_method('woo-mercado-pago-basic'); $o->calculate_totals();
        if ($pay !== null) { $o->update_meta_data('Mercado Pago - Payment 9', line($pay, $pay)); $o->update_meta_data('_Mercado_Pago_Payment_IDs', '9'); }
        $o->save();
        return $o->get_id();
    };
    $db = static function (int $id): array {   // what is stored, not what the object remembers
        wp_cache_flush(); $o = wc_get_order($id); $d = $o->get_date_paid('edit');
        return [$o->get_status(), $d ? $d->getTimestamp() : null];
    };
    $gateway = static function (int $id): void { $o = wc_get_order($id); $o->payment_complete(); $o->update_status('processing'); };
    $as = static fn (int $user, callable $f) => (function () use ($user, $f) { wp_set_current_user($user); $f(); wp_set_current_user(0); })();
    $o = $mk('100000', '100000'); $gateway($o);
    check($db($o)[0] === 'processing' && $db($o)[1] !== null, 'real: full payment completes with its paid date');
    $o = $mk('100000', '90000'); $gateway($o);
    check($db($o) === ['on-hold', null], 'real: underpayment stays on hold, no paid date');
    $o = $mk('100000'); $gateway($o);
    check($db($o) === ['on-hold', null], 'real: unreadable amount stays on hold, no paid date');
    $o = $mk('100000', '90000'); $as($admin, fn () => $gateway($o));
    check($db($o) === ['on-hold', null], 'real: the notification opened in a manager\'s browser is still held');
    $o = $mk('100000'); $as($admin, fn () => wc_get_order($o)->update_status('processing'));
    check($db($o)[0] === 'processing' && $db($o)[1] !== null, 'real: manager reconciles by hand: Processing and the paid date saved');
    $o = $mk('100000', '100000'); $gateway($o); $before = $db($o)[1];
    $as($admin, fn () => wc_get_order($o)->update_status('on-hold'));
    $x = wc_get_order($o); $x->set_total('120000'); $x->save();
    $gateway($o); $gateway($o);
    check($db($o) === ['on-hold', $before] && $before !== null, 'real: paid, back on hold, total raised, repeat notice: on hold and the saved paid date kept');
    echo "PAID_AMOUNT_CHECK_REAL_PASS\n";
    return;
}
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/PaidAmountCheck.php';

use Bakata\Core\Payments\PaidAmountCheck;

const MP = 'woo-mercado-pago-basic';
$ids = 100;
function mp_order(float $total, string $amount, string $paid, array $more = []): FakeOrder
{
    global $ids;
    $o = (new FakeOrder(++$ids, MP, $total))->payment((string) (900000 + $ids), line($amount, $paid, ...$more));
    $o->paid_date = null;
    return $o;
}
function run(FakeOrder $o, string $wanted = 'processing'): string
{
    $status = PaidAmountCheck::filterStatus($wanted, $o->get_id(), $o);
    return $status;
}

PaidAmountCheck::register();
check(isset($GLOBALS['hooks']['woocommerce_payment_complete_order_status']), 'hooks the payment-complete status filter');
check(isset($GLOBALS['hooks']['woocommerce_before_order_object_save']), 'hooks the order save');

// Equal and higher pass, and leave no note.
$o = mp_order(100000, '100000', '100000');
check(run($o) === 'processing' && $o->notes === [], 'equal amount keeps processing, no note');
$o = mp_order(100000, '120000', '120000');
check(run($o, 'completed') === 'completed' && $o->notes === [], 'higher amount keeps the wanted status');

// Lower goes on hold with a private note in Spanish, through the real completion path of WooCommerce.
$o = mp_order(100000, '90000', '90000');
check(run($o) === 'on-hold' && $o->notes === [], 'lower amount: the status filter answers on-hold and only answers');
$o->payment_complete();
check($o->paid_date === null && $o->saved_paid_date === null && $o->saved === [] && $o->completions === 0, 'underpayment: no paid date, no save, no completion signal');
check(count($o->notes) === 1 && $o->notes[0][1] === 0, 'one private note');
check(str_contains($o->notes[0][0], 'menos que el total') && str_contains($o->notes[0][0], '$90.000') && str_contains($o->notes[0][0], '$100.000'), 'note is in Spanish and names both amounts');
$o->payment_complete();
check(count($o->notes) === 1, 'asking again adds no second note');
$o->update_status('processing');  // the plugin's own update right after payment_complete()
check($o->get_status() === 'on-hold' && $o->paid_date === null && $o->saved_paid_date === null, 'the plugin\'s later processing update is put back on hold, never with a paid date');
$o = mp_order(100000, '100000', '100000');
$o->payment_complete();
check($o->get_status() === 'processing' && $o->saved_paid_date !== null && $o->completions === 1, 'full payment completes as WooCommerce does');

// The buyer paying interest does not hide a low item amount; a lower paid amount is lower even if the item amount is full.
$o = mp_order(100000, '100000', '105000');
check(run($o) === 'processing', 'interest paid on top: amount counts, passes');
$o = mp_order(100000, '100000', '90000');
check(run($o) === 'on-hold', 'item amount full but less paid: on hold');
$o = mp_order(100000, '100000', '90000', ['10000']);
check(run($o) === 'processing', 'coupon covers the difference: passes');
$o = mp_order(100000, '100000', '100000', ['0', '5000']);
check(run($o) === 'on-hold', 'refunded part is not approved money');

// Unknown goes on hold too.
foreach ([
    'no payment id' => new FakeOrder(201, MP, 100000),
    'id without stored line' => (function () { $o = new FakeOrder(202, MP, 100000); $o->meta['_Mercado_Pago_Payment_IDs'] = '7'; return $o; })(),
    'line without amounts' => (new FakeOrder(203, MP, 100000))->payment('8', '[Date 2026-12-26 10:00:00]'),
    'garbage amounts' => (new FakeOrder(204, MP, 100000))->payment('9', line('abc', 'x')),
    'negative amounts' => (new FakeOrder(205, MP, 100000))->payment('10', line('-5', '-5')),
    'another currency' => (new FakeOrder(206, MP, 100000, 'USD'))->payment('11', line('100000', '100000')),
] as $label => $o) {
    check(run($o) === 'on-hold', "unknown ($label) goes on hold");
    $o->payment_complete();
    check($o->completions === 0 && $o->saved === [], "unknown ($label) does not complete");
    check(count($o->notes) === 1 && str_contains($o->notes[0][0], 'no se pudo leer'), "unknown ($label) says so in Spanish");
}

// Two approved payments add up; the same payment twice counts once.
$o = new FakeOrder(300, MP, 100000);
$o->payment('1', line('30000', '30000'));
check(run($o) === 'on-hold', 'first partial payment holds');
check(run($o) === 'on-hold', 'the same partial payment again still holds');
$o->payment('2', line('70000', '70000'));
check(run($o) === 'processing', 'the second payment completes the total');

// Other gateways are not touched, whatever the amounts.
foreach (['cod', 'stub_prepaid', 'woo-mercado-pagoX-not', 'bacs'] as $i => $method) {
    $o = (new FakeOrder(400 + $i, $method, 100000))->payment('5', line('1', '1'));
    check(run($o) === 'processing' && $o->notes === [] && $o->paid_date === 1, "gateway $method untouched");
    PaidAmountCheck::beforeSave($o);
}
$o = (new FakeOrder(410, 'cod', 100000));
$o->set_status('processing');
PaidAmountCheck::beforeSave($o);
check($o->get_status() === 'processing', 'save of an order never checked changes nothing');

// A status that is not a paid one is not ours to change.
$o = mp_order(100000, '1', '1');
check(run($o, 'on-hold') === 'on-hold' && $o->notes === [], 'non-paid wanted status passes through without a note');
check(run($o, 'failed') === 'failed', 'failed passes through');

// A manual change in another request (nothing held there) is not reverted.
$o = mp_order(100000, '1', '1');
$o->set_status('on-hold');
$o->set_status('processing');  // the status setter reads the filter, as WooCommerce's does
$o->save();
check($o->get_status() === 'processing' && $o->saved === ['processing'], 'manual processing by an admin, even on an unreadable or low amount, is not reverted');

// REG-001: a repeat completion attempt on an order that is already Processing must not arm the hold,
// or the gateway's following save would put a paid order on hold and clear its paid date.
$o = mp_order(100000, '90000', '90000');
$o->set_status('processing');
$o->paid_date = 5;
$o->save();
$o->saved = [];
$o->payment_complete();   // repeated notification: WooCommerce refuses (Processing is not eligible)
$o->update_status('processing');  // the plugin's approved flow still saves
check($o->get_status() === 'processing' && $o->paid_date === 5 && $o->saved_paid_date === 5, 'already processing + low amount: repeat attempt keeps processing and its paid date');
check($o->notes === [], 'already processing: no hold note for an order that is not eligible');
$o = mp_order(100000, '1', '1');
$o->set_status('processing');
$o->paid_date = 5;
$o->payment_complete();
$o->update_status('processing');
check($o->get_status() === 'processing' && $o->saved_paid_date === 5, 'already processing + unreadable/low amount: stays processing');
$o = mp_order(100000, '90000', '90000');
$o->set_status('on-hold');
$o->payment_complete();
$o->update_status('processing');
check($o->get_status() === 'on-hold' && $o->saved_paid_date === null && $o->completions === 0, 'on-hold underpayment first completion stays blocked, also after update_status(processing)');
$o = mp_order(100000, '90000', '90000');
$o->set_status('failed');
$o->payment_complete();
$o->update_status('processing');
check($o->get_status() === 'on-hold' && $o->saved_paid_date === null, 'failed underpayment first completion stays blocked');

// An ordinary move of an underpaid order to on-hold must not save a paid date (the status filter answers
// on-hold, so WooCommerce's maybe_set_date_paid() would take on-hold as the paid status).
$o = mp_order(100000, '99999', '99999');
$o->update_status('on-hold');
check($o->get_status() === 'on-hold' && $o->saved_paid_date === null && $o->paid_date === null && $o->completions === 0, 'underpaid order moved to on-hold: no saved paid date, no completion');
$o = mp_order(100000, '1', '1');
$o->update_status('on-hold');
check($o->saved_paid_date === null, 'unreadable/low order moved to on-hold: no saved paid date');
$o = mp_order(100000, '100000', '100000');
$o->update_status('on-hold');
check($o->saved_paid_date === null, 'fully paid order moved to on-hold: WooCommerce behaviour unchanged (no date)');
// A paid date saved before is never cleared by a later on-hold save of an underpaid order.
$o = mp_order(100000, '99999', '99999');
$o->set_status('processing');
$o->paid_date = 7;
$o->save();
$o->update_status('on-hold');
check($o->get_status() === 'on-hold' && $o->saved_paid_date === 7, 'previously saved paid date is kept');
// A repeat notice on an order that was paid, put back on hold and then raised: the saved date stays (R1).
$o = mp_order(100000, '99999', '99999');
$o->set_status('processing');
$o->paid_date = 7;
$o->save();
$o->update_status('on-hold');
$o->payment_complete();
$o->update_status('processing');
check($o->get_status() === 'on-hold' && $o->paid_date === 7 && $o->saved_paid_date === 7, 'repeat notice after on-hold: still held, saved paid date not erased');
// A shop manager's own change is stock WooCommerce (R3); the anonymous notification is not.
$GLOBALS['manager'] = true;
$o = mp_order(100000, '1', '1');
$o->update_status('processing');
check($o->get_status() === 'processing' && $o->saved_paid_date !== null, 'manager: Processing on an unreadable amount saves the paid date');
$o = mp_order(100000, '90000', '90000');
$o->set_status('on-hold');
$o->payment_complete();
$o->update_status('processing');
check($o->get_status() === 'on-hold' && $o->saved_paid_date === null, 'manager opening the notification: judged order stays held');
$GLOBALS['manager'] = false;
$o = mp_order(100000, '1', '1');
$o->update_status('processing');
check($o->saved_paid_date === null, 'anonymous: Processing on an unreadable amount saves no paid date');
// Mercado Pago's mediation path reads the filter and still gets on-hold.
$o = mp_order(100000, '99999', '99999');
check(apply_filters('woocommerce_payment_complete_order_status', 'processing', $o->get_id(), $o) === 'on-hold', 'status filter still answers on-hold');

// A direct filter call inside the gateway's notification stays strict even with a manager's session.
$GLOBALS['manager'] = true;
foreach ([['_GET', 'wc-api', 'WC_WooMercadoPago_Basic_Gateway'], ['_SERVER', 'REQUEST_URI', '/wc-api/WC_WooMercadoPago_Basic_Gateway/']] as [$bag, $key, $value]) {
    $GLOBALS[$bag][$key] = $value;
    $o = mp_order(100000, '99999', '99999');
    check(apply_filters('woocommerce_payment_complete_order_status', 'processing', $o->get_id(), $o) === 'on-hold', "manager session inside the notification ($bag): still on-hold");
    unset($GLOBALS[$bag][$key]);
}
$GLOBALS['manager'] = false;

echo "PAID_AMOUNT_CHECK_PASS\n";
