// Guest purchase in a real browser against the open-sales replica (docs/open-sales.md), recording every request.
// Not part of CI: it needs the replica (real nginx files in front of a disposable WordPress) and a Playwright install.
// It submits real orders, so it refuses to run unless the target is explicitly a replica on this machine:
//   OPEN_SALES_URL=https://bakata.store OPEN_SALES_MAP="MAP bakata.store 127.0.0.1:18443" \
//   PLAYWRIGHT_MODULE=<path of the playwright package> OPEN_SALES_OUT=<folder outside the repository> node qa/open-sales.mjs [cod|mp]
// OPEN_SALES_URL has no default. The host must be loopback, or OPEN_SALES_MAP must send that host to a loopback address.
// Without that the script exits before opening a browser: once sales are live on bakata.store a run would place real orders.
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join } from 'node:path';

const isLoopback = (host) => /^(?:localhost|127(?:\.\d{1,3}){3}|\[::1\])$/i.test(host);
// The browser sends this host to `ip` when a `MAP host ip[:port]` rule says so; true only if every rule for it is loopback.
const mapsToLoopbackOnly = (host, map) => {
  const rules = String(map || '').split(',').map((r) => r.trim().split(/\s+/)).filter((r) => r[0] === 'MAP' && r[1]?.toLowerCase() === host.toLowerCase());
  return rules.length > 0 && rules.every((r) => isLoopback((r[2] || '').replace(/:\d+$/, '')));
};
const refuse = (why) => { console.error('REFUSED: ' + why + ' No browser was opened and no order was submitted.'); process.exit(2); };
if (!process.env.OPEN_SALES_URL) refuse('OPEN_SALES_URL is not set; there is no default target (the production storefront is never a default).');
let base;
try { base = new URL(process.env.OPEN_SALES_URL); } catch { refuse('OPEN_SALES_URL is not a valid URL.'); }
const replica = isLoopback(base.hostname) || mapsToLoopbackOnly(base.hostname, process.env.OPEN_SALES_MAP);
if (!replica) refuse(`${base.origin} is not a replica: its host is not loopback and OPEN_SALES_MAP does not send it to a loopback address.`);

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const out = process.env.OPEN_SALES_OUT;
assert.ok(out, 'OPEN_SALES_OUT must name a folder outside the repository');
await mkdir(out, { recursive: true });
const mode = process.argv[2] || 'cod';

const browser = await chromium.launch({ args: process.env.OPEN_SALES_MAP ? [`--host-resolver-rules=${process.env.OPEN_SALES_MAP}`] : [] });
const context = await browser.newContext({ ignoreHTTPSErrors: true, locale: 'es-CO', viewport: { width: 1280, height: 1600 } });
const page = await context.newPage();

const trace = [];
let step = 'start';
const mark = (name) => { step = name; console.log('== ' + name); };
const shorten = (u) => {
  const url = new URL(u);
  // The order key and nonces are secrets even in a lab report: keep names, drop values.
  const names = [...url.searchParams.keys()].join('&');
  return url.origin === base.origin ? url.pathname + (names ? '?' + names : '') : url.origin + url.pathname;
};
// A batch is several requests in one: list what it carries, since the guard checks it item by item.
const carried = (req) => {
  if (!/\/wc\/store\/v1\/batch$/.test(new URL(req.url()).pathname)) return undefined;
  try { return JSON.parse(req.postData() || '{}').requests.map((r) => `${r.method || 'POST'} ${shorten(new URL(r.path, base).href)}`); } catch { return 'unreadable'; }
};
page.on('response', async (res) => {
  const req = res.request();
  if (!['document', 'xhr', 'fetch', 'other', 'script', 'stylesheet', 'image', 'font'].includes(req.resourceType())) return;
  const row = { step, method: req.method(), type: req.resourceType(), url: shorten(req.url()), status: res.status(), carries: carried(req) };
  if (new URL(req.url()).pathname.startsWith('/wp-json/')) row.query = new URL(req.url()).search;
  if (res.status() >= 400 && new URL(req.url()).pathname.startsWith('/wp-json/')) { const body = await res.json().catch(() => ({})); row.refused = body.code + ': ' + String(body.message || '').slice(0, 160); }
  trace.push(row);
});
page.on('requestfailed', (req) => trace.push({ step, method: req.method(), type: req.resourceType(), url: shorten(req.url()), status: 'failed: ' + (req.failure()?.errorText || '') }));
// Mercado Pago itself is out of reach: record where the browser is sent and stop there.
await context.route(/mercadopago\.test/, (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<title>mercadopago</title>' }));
// Nothing leaves the replica: any other origin (fonts, analytics, a real payment page) is refused and recorded.
await context.route((url) => url.origin !== base.origin && !/mercadopago\.test$/.test(url.hostname) && !['data:', 'blob:'].includes(url.protocol), (route) => { trace.push({ step, method: route.request().method(), type: route.request().resourceType(), url: new URL(route.request().url()).origin, status: 'blocked: outside the replica' }); return route.abort(); });

// judge:start
// null when the run reached what its mode expects, otherwise the reason it did not.
const judge = (mode, landed, status, text) => {
  if (String(landed).startsWith('stayed at')) return 'the browser never left the checkout (' + landed + ')';
  if (mode === 'mp') return /^https:\/\/(?:[a-z0-9-]+\.)*mercadopago\.test\//.test(landed) ? null : 'mp: expected the Mercado Pago page, landed at ' + landed;
  if (!/^\/checkout\/order-received\/\d+\//.test(landed)) return 'cod: expected the order-received page, landed at ' + landed;
  if (status !== 200) return 'cod: the order-received page answered ' + status;
  if (/error crítico|critical error|no se pudo|página no encontrada|page not found|not found|fatal error/i.test(text)) return 'cod: the order-received page shows an error';
  return /pedido (?:ha sido )?recibido|order received|gracias/i.test(text) ? null : 'cod: the order-received page does not say the order was received';
};
// judge:end

const go = async (path) => { const r = await page.goto(new URL(path, base).href, { waitUntil: 'load' }); return r?.status(); };
// What the cart page shows; the browser itself never reads the cart through the Store API.
const cartCount = async () => page.locator('.wc-block-cart-items__row .wc-block-components-product-name').allInnerTexts();

mark('home: add from the list');
assert.equal(await go('/'), 200);
await page.locator('.bk-product-card', { hasText: 'Termo de acero' }).locator('form button').first().click();
await page.waitForURL(/\/cart\/$/);
mark('product page: add with quantity');
await go('/product/lampara-solar/');
await page.locator('input.qty').fill('2');
await page.locator('button.single_add_to_cart_button:not(.bk-buy-now,[hidden])').click();
await page.waitForLoadState('load');
mark('cart: look');
await go('/cart/');
await page.waitForSelector('.wc-block-cart-items__row');
console.log(JSON.stringify(await cartCount()));
mark('cart: change quantity');
const row = page.locator('.wc-block-cart-items__row', { hasText: 'Termo de acero' });
await row.locator('.wc-block-components-quantity-selector__button--plus').click();
await page.waitForTimeout(1200);
await row.locator('.wc-block-components-quantity-selector__button--minus').click();
await page.waitForTimeout(1200);
const typed = row.locator('.wc-block-components-quantity-selector__input');
await typed.fill('3');
await typed.press('Tab');
await page.waitForTimeout(1200);
console.log(JSON.stringify(await cartCount()));
mark('cart: remove');
await page.locator('.wc-block-cart-items__row', { hasText: 'Lampara solar' }).locator('.wc-block-cart-item__remove-link').click();
await page.waitForTimeout(1500);
console.log(JSON.stringify(await cartCount()));

mark('checkout: open');
await page.locator('.wc-block-cart__submit-button').click();
await page.waitForURL(/\/checkout\/$/);
await page.waitForSelector('#email');
mark('checkout: fill');
await page.fill('#email', 'comprador@example.test');
await page.fill('#shipping-first_name', 'Ana');
await page.fill('#shipping-last_name', 'Prueba');
await page.fill('#shipping-address_1', 'Calle 1 # 2-3');
await page.fill('#shipping-city', 'Medellin');
const state = page.locator('#shipping-state');
if (await state.count()) { try { await state.selectOption({ label: 'Antioquia' }); } catch { await state.fill('Antioquia'); } }
if (await page.locator('#shipping-postcode').count()) await page.fill('#shipping-postcode', '050001');
await page.fill('#shipping-phone', '3001234567').catch(() => {});
await page.waitForTimeout(1500);
const rates = page.locator('.wc-block-components-shipping-rates-control input[type="radio"]');
if (await rates.count() > 1) {
  mark('checkout: choose another shipping rate');
  await rates.nth(1).check();
  await page.waitForTimeout(1500);
}
mark('checkout: payment method ' + mode);
await page.locator(mode === 'cod' ? 'label[for="radio-control-wc-payment-method-options-cod"]' : 'label[for="radio-control-wc-payment-method-options-woo-mercado-pago-basic"]').click();
await page.waitForTimeout(800);
await page.screenshot({ path: join(out, `checkout-${mode}.png`) });
mark('checkout: place order');
assert.ok(replica, 'refusing to place an order: the target is not a replica');
await page.locator('.wc-block-components-checkout-place-order-button').click();
let landed;
let landedStatus;
page.on('response', (res) => { if (res.request().resourceType() === 'document' && res.request().isNavigationRequest() && res.request().frame() === page.mainFrame()) landedStatus = res.status(); });
try {
  await page.waitForURL(/order-received|mercadopago\.test/, { timeout: 30000 });
  landed = shorten(page.url());
} catch { landed = 'stayed at ' + shorten(page.url()); await page.screenshot({ path: join(out, `checkout-${mode}-error.png`) }); }
console.log('landed: ' + landed);
await page.screenshot({ path: join(out, `after-${mode}.png`) });
const fullText = (await page.locator('body').innerText()).replace(/\s+/g, ' ');
console.log(fullText.slice(0, 400));
const failure = judge(mode, landed, landedStatus, fullText);
await context.storageState({ path: join(out, 'state.json') }).catch(() => {});
await writeFile(join(out, `trace-${mode}.json`), JSON.stringify({ landed, trace }, null, 1));
await browser.close();
const only = trace.filter((t) => t.url.startsWith('/') && !/\.(?:js|css|png|jpe?g|webp|svg|woff2?|ico)(?:\?|$)/.test(t.url));
for (const t of only) console.log(`${t.status}\t${t.method}\t${t.url}\t[${t.step}]${t.carries ? ' carries ' + JSON.stringify(t.carries) : ''}${t.query ? ' query ' + t.query : ''}${t.refused ? ' REFUSED ' + t.refused : ''}`);
if (failure) { console.error('FAILED: ' + failure); process.exit(1); }
