// Full-funnel sale rehearsal: catalog -> product -> cart -> checkout ->
// simulated offline payment -> order. The companion WP-CLI verifier checks the
// created order, processes the simulated payment and rehearses rollback.
// Disposable local store only; no real gateway, customer or delivery.
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

assert.equal(process.env.BAKATA_CI_FIXTURES, '1');
const base = new URL(process.env.BAKATA_QA_BASE_URL || 'http://localhost:8080/');
assert.equal(base.protocol, 'http:');
assert(['localhost', '127.0.0.1'].includes(base.hostname), 'Local fixture only');
assert.equal(base.pathname, '/');
assert(!base.username && !base.password && !base.search && !base.hash, 'Plain local fixture URL only');
const reports = new URL('./reports/', import.meta.url);
await mkdir(reports, { recursive: true });
const out = name => fileURLToPath(new URL(name, reports));
const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
await context.route('**/*', route =>
  new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
const page = await context.newPage();
const report = { schema: 'bakata-funnel-e2e-v1', passed: false, orderId: null,
  currency: null, totalMinor: null, shippingMinor: null,
  externalRequests: 0 };
page.on('request', request => {
  if (new URL(request.url()).origin !== base.origin) report.externalRequests += 1;
});
async function storeCart() {
  return page.evaluate(async () => {
    const link = document.querySelector('link[rel="https://api.w.org/"]')?.href;
    const url = link ? new URL(link) : new URL('/wp-json/', location.origin);
    if (url.origin !== location.origin) throw Error('Unexpected API origin');
    if (url.searchParams.has('rest_route')) url.searchParams.set('rest_route', '/wc/store/v1/cart');
    else url.pathname = url.pathname.replace(/\/?$/, '/') + 'wc/store/v1/cart';
    const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok) throw Error('Cart API ' + response.status);
    return response.json();
  });
}
async function waitCart(predicate, message) {
  const deadline = Date.now() + 20000;
  let cart;
  do {
    cart = await storeCart();
    if (predicate(cart)) return cart;
    await new Promise(resolve => setTimeout(resolve, 250));
  } while (Date.now() < deadline);
  throw Error(message + '; last cart: ' + JSON.stringify(cart?.totals));
}
function orderIdFrom(url, text) {
  for (const pattern of [/[?&]order-received=(\d+)/, /\/order-received\/(\d+)/, /[?&]order_id=(\d+)/]) {
    const match = url.match(pattern);
    if (match) return Number(match[1]);
  }
  const match = text.match(/(?:Pedido|Order)\s*(?:n[.º°o]*|number|#)?\s*[:#]?\s*(\d{2,})/i);
  return match ? Number(match[1]) : null;
}
let phase = 'catalog';
try {
  await page.goto(base.href, { waitUntil: 'load' });
  const card = page.locator('.bk-product-card')
    .filter({ has: page.getByRole('heading', { name: 'CI Funnel Product', exact: true }) });
  await card.waitFor({ state: 'visible' });
  const cartUrl = new URL(await card.locator('form').getAttribute('action'), base);
  assert.equal(cartUrl.origin, base.origin);
  phase = 'cart';
  await Promise.all([
    page.waitForURL(u => u.href === cartUrl.href, { waitUntil: 'load' }),
    card.getByRole('button', { name: 'Añadir al carrito: CI Funnel Product', exact: true }).click(),
  ]);
  const row = page.locator('.wc-block-cart-items__row').filter({ hasText: 'CI Funnel Product' });
  await row.waitFor({ state: 'visible' });
  const initial = await waitCart(c => c.items.length === 1 && c.items[0].quantity === 1, 'One item in cart');
  assert.equal(initial.totals.currency_code, 'COP');
  const checkoutLink = page.locator('.wc-block-cart__submit-button');
  await checkoutLink.waitFor({ state: 'visible' });
  const checkoutUrl = new URL(await checkoutLink.getAttribute('href'), base);
  assert.equal(checkoutUrl.origin, base.origin);

  phase = 'checkout';
  await Promise.all([
    page.waitForURL(u => u.href === checkoutUrl.href, { waitUntil: 'load' }),
    checkoutLink.click(),
  ]);
  const form = page.locator('main.bk-checkout');
  await form.locator('.wc-block-checkout__form').waitFor({ state: 'visible' });
  const email = form.locator('#email');
  await email.waitFor({ state: 'visible' });
  await email.fill('funnel-fixture@example.invalid');
  for (const [key, value] of Object.entries({ first_name: 'CI', last_name: 'Funnel', address_1: 'Calle de prueba 123', city: 'Bogotá' })) {
    const field = form.locator('#shipping-' + key);
    await field.waitFor({ state: 'visible' });
    await field.fill(value);
  }
  const country = form.locator('#shipping-country');
  if (await country.count() && await country.isVisible() && await country.evaluate(el => el.tagName === 'SELECT')) {
    await country.selectOption('CO');
  }
  const state = form.locator('#shipping-state');
  await state.waitFor({ state: 'visible' });
  if (await state.evaluate(el => el.tagName === 'SELECT')) await state.selectOption('CO-DC');
  else { await state.fill('Capital District'); await state.press('ArrowDown'); await state.press('Enter'); }
  const postcode = form.locator('#shipping-postcode');
  if (await postcode.count() && await postcode.isVisible()) await postcode.fill('110111');
  const phone = form.locator('#shipping-phone');
  if (await phone.count() && await phone.isVisible()) await phone.fill('3000000000');
  await email.focus();
  const ready = await waitCart(c => c.shipping_address?.country === 'CO'
    && c.shipping_address?.state === 'CO-DC'
    && Number(c.totals.total_shipping) > 0, 'Colombian address and shipping total');
  report.shippingMinor = Number(ready.totals.total_shipping);
  report.currency = ready.totals.currency_code;
  report.totalMinor = Number(ready.totals.total_price);

  const payment = form.locator('input[type=radio][value=bacs], input#bacs, #payment-method-bacs');
  await payment.first().waitFor({ state: 'attached' });
  await payment.first().check({ force: true }).catch(async () => {
    await form.getByText('CI Funnel Offline payment', { exact: true }).first().click();
  });
  const terms = form.locator('.wc-block-checkout__terms input[type=checkbox], #terms');
  if (await terms.count() && await terms.first().isVisible() && !(await terms.first().isChecked())) {
    await terms.first().check({ force: true });
  }
  const place = form.locator('.wc-block-components-checkout-place-order-button');
  await place.waitFor({ state: 'visible' });
  await page.waitForFunction(() => !Array.from(document.querySelectorAll('.wc-block-components-skeleton'))
    .some(el => el.getClientRects().length > 0), { timeout: 15000 });
  phase = 'place-order';
  await place.click();
  await page.waitForURL(u => /order-received|\/order-pay\/|\/order-received\//.test(u.href) || u.searchParams.has('order-received'),
    { timeout: 60000 });
  await page.waitForFunction(() => /order received|pedido recibido|thank you\. your order/i
    .test(document.querySelector('main')?.innerText || ''), { timeout: 30000 });
  const error = page.locator('.wc-block-components-notice-banner.is-error, .woocommerce-error');
  assert.equal(await error.count(), 0, await error.first().innerText().catch(() => 'checkout error'));
  const text = await page.locator('main').first().innerText();
  report.orderId = orderIdFrom(page.url(), text);
  assert(Number.isInteger(report.orderId) && report.orderId > 0, 'Order id from confirmation');
  assert(text.includes('CI Funnel Product'), 'Confirmation names the purchased product');
  assert.equal((await storeCart()).items.length, 0, 'Cart emptied after order');
  assert.equal(report.externalRequests, 0, 'No external origin was requested');
  report.passed = true;
} catch (error) {
  report.phase = phase;
  report.error = String(error);
  await page.screenshot({ path: out('failure-funnel-e2e.png'), fullPage: true }).catch(() => {});
} finally {
  await context.close();
  await browser.close();
  await writeFile(out('funnel-e2e.json'), JSON.stringify(report, null, 2));
}
console.log(JSON.stringify(report));
if (!report.passed) process.exitCode = 1;
