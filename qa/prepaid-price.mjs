import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
// Two prices by payment method: product page, cart, checkout, placed orders and attempts to cheat.
// Needs the fixtures of scripts/product-fixtures-ci.php and scripts/checkout-fixtures-ci.php and, in
// the disposable sandbox only, the fake prepaid gateway described in docs/payment-prices.md.
const require = createRequire(import.meta.url);
assert.equal(process.env.BAKATA_CI_FIXTURES, '1');
const base = new URL(process.env.BAKATA_QA_BASE_URL || 'http://localhost:8080/');
assert(['localhost', '127.0.0.1'].includes(base.hostname), 'Local fixture only');
const reports = new URL('./reports/', import.meta.url);
await mkdir(reports, { recursive: true });
const out = name => fileURLToPath(new URL(name, reports));
const browser = await chromium.launch();
const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const PREPAID = 'woo-mercado-pago-fake';
const results = [], failures = [];
// Comprar names the chosen price; the secondary button only adds.
const ADD = '.single_add_to_cart_button:not(.bk-buy-now,[hidden])', BUY = '.single_add_to_cart_button.bk-buy-now';
const money = text => Number(String(text).replace(/\D/g, ''));

async function context(width, extra = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce', ...extra });
  await ctx.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
  return ctx;
}
async function axeClean(page, label) {
  await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
  const axe = await page.evaluate(tags => window.axe.run(document, { runOnly: { type: 'tag', values: tags } }), tags);
  assert.equal(axe.violations.length, 0, label + ' ' + JSON.stringify(axe.violations.map(v => ({ id: v.id, nodes: v.nodes.map(n => n.target) }))));
}
async function openProduct(page, slug) {
  const response = await page.goto(new URL('product/' + slug + '/', base).href, { waitUntil: 'load' });
  assert(response?.ok(), 'Product request failed: ' + slug);
  await page.locator('.bk-product-detail .product_title').waitFor({ state: 'visible' });
}
async function noOverflow(page, label) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert(overflow <= 1, label + ' horizontal overflow ' + overflow);
}

// 1. Product page, every width: the two options, the button, targets, axe.
async function productPage(width) {
  const ctx = await context(width);
  const page = await ctx.newPage();
  try {
    await openProduct(page, 'ci-pay-regular');
    const box = page.locator('.bk-pay');
    await box.waitFor({ state: 'visible' });
    assert.equal(await page.locator('.bk-pay legend').innerText(), 'Elige cómo pagar');
    const options = page.locator('.bk-pay__option');
    assert.equal(await options.count(), 2);
    assert.match(await options.nth(0).innerText(), /Pago anticipado\s+Ahorras \$ 10\.000\s+\$ 89\.900/);
    assert.match(await options.nth(1).innerText(), /Pago contra entrega\s+\$ 99\.900/);
    assert.doesNotMatch(await box.innerText(), /d[ií]as|h[aá]biles|horas|semanas/i, 'No delivery times');
    const button = page.locator(BUY);
    await page.waitForFunction(() => /^Comprar por/.test(document.querySelector('.bk-buy-now')?.textContent || ''));
    assert.equal((await button.innerText()).trim(), 'Comprar por $ 89.900');
    await options.nth(1).locator('input').check();
    assert.equal((await button.innerText()).trim(), 'Comprar por $ 99.900');
    await options.nth(0).locator('input').check();
    assert.equal((await button.innerText()).trim(), 'Comprar por $ 89.900');
    assert.equal((await page.locator(ADD).innerText()).trim(), 'Agregar al carrito');
    for (const handle of [options.nth(0), options.nth(1), button, page.locator(ADD)]) {
      const area = await handle.boundingBox();
      assert(area.height >= 44 - 0.5 && area.width >= 44 - 0.5, 'Target at least 44 px: ' + JSON.stringify(area));
    }
    await noOverflow(page, 'product ' + width);
    await page.screenshot({ path: out('prepaid-product-' + width + '.png'), fullPage: true });
    await axeClean(page, 'product ' + width);
    results.push({ step: 'product-page', width });
  } catch (error) {
    failures.push({ step: 'product-page', width, error: String(error) });
    await page.screenshot({ path: out('failure-prepaid-product-' + width + '.png'), fullPage: true }).catch(() => {});
  } finally { await ctx.close(); }
}

// 2. Products that must behave as today, and no JavaScript.
async function plainProducts() {
  const ctx = await context(390);
  const page = await ctx.newPage();
  try {
    for (const slug of ['ci-pay-none', 'ci-pay-sale-below', 'ci-pdp-simple']) {
      await openProduct(page, slug);
      assert.equal(await page.locator('.bk-pay').count(), 0, 'No options for ' + slug);
      assert.equal((await page.locator(ADD).innerText()).trim(), 'Agregar al carrito');
      assert.equal((await page.locator(BUY).innerText()).trim(), 'Comprar');
    }
    await openProduct(page, 'ci-pay-sale-above');
    assert.match(await page.locator('.bk-pay__option').nth(0).innerText(), /Ahorras \$ 5\.100\s+\$ 89\.900/);
    assert.match(await page.locator('.bk-pay__option').nth(1).innerText(), /\$ 95\.000/);
    results.push({ step: 'plain-products' });
  } catch (error) { failures.push({ step: 'plain-products', error: String(error) }); } finally { await ctx.close(); }
  const noJs = await context(390, { javaScriptEnabled: false });
  const plain = await noJs.newPage();
  try {
    await openProduct(plain, 'ci-pay-regular');
    const text = await plain.locator('.bk-pay').innerText();
    assert(text.includes('$ 89.900') && text.includes('$ 99.900'), 'Both prices readable without JavaScript');
    assert.equal((await plain.locator(ADD).innerText()).trim(), 'Agregar al carrito');
    assert.equal((await plain.locator(BUY).innerText()).trim(), 'Comprar', 'No price on the button without JavaScript');
    await Promise.all([plain.waitForLoadState('load'), plain.locator(ADD).click()]);
    // The block cart needs JavaScript to draw itself, so read the cart from the Store API.
    await plain.goto(new URL('wp-json/wc/store/v1/cart', base).href, { waitUntil: 'load' });
    const cart = JSON.parse(await plain.locator('body').innerText());
    assert.deepEqual(cart.items.map(i => [i.name, i.quantity]), [['CI Pay Regular', 1]]);
    results.push({ step: 'no-javascript' });
  } catch (error) { failures.push({ step: 'no-javascript', error: String(error) }); } finally { await noJs.close(); }
}

async function fillCheckout(page) {
  const form = page.locator('main.bk-checkout');
  await form.locator('#email').fill('prepaid-test@example.invalid');
  for (const [key, value] of Object.entries({ first_name: 'CI', last_name: 'Fixture', address_1: 'Calle de prueba 123', city: 'Bogotá' })) {
    await form.locator('#shipping-' + key).fill(value);
  }
  const state = form.locator('#shipping-state');
  if (await state.evaluate(el => el.tagName === 'SELECT')) await state.selectOption('CO-DC');
  const postcode = form.locator('#shipping-postcode');
  if (await postcode.count() && await postcode.isVisible()) await postcode.fill('110111');
  const phone = form.locator('#shipping-phone');
  if (await phone.count() && await phone.isVisible()) await phone.fill('3000000000');
}
async function totals(page) {
  await page.waitForFunction(() => !Array.from(document.querySelectorAll('.wc-block-components-skeleton')).some(el => el.getClientRects().length > 0), undefined, { timeout: 15000 });
  const [footer, fee] = await page.evaluate(() => [
    document.querySelector('.wc-block-components-totals-footer-item .wc-block-components-totals-item__value')?.innerText || '',
    document.querySelector('.wc-block-components-totals-fees')?.innerText || '',
  ]);
  return { total: money(footer), fee: fee.replace(/\s+/g, ' ').trim() };
}
async function expectTotal(page, expected, saving, label) {
  const deadline = Date.now() + 15000;
  let seen;
  do {
    seen = await totals(page);
    if (seen.total === expected) break;
    await page.waitForTimeout(250);
  } while (Date.now() < deadline);
  assert.equal(seen.total, expected, label + ' total ' + JSON.stringify(seen));
  if (saving) assert(seen.fee.includes('Ahorro por pago anticipado') && money(seen.fee) === saving, label + ' fee line ' + seen.fee);
  else assert(!seen.fee.includes('Ahorro por pago anticipado'), label + ' no saving line ' + seen.fee);
}
// A field still being edited syncs the address when it loses focus; wait for that before the next step.
async function settle(page) {
  await page.evaluate(() => document.activeElement?.blur());
  await page.waitForTimeout(1500);
  await page.waitForLoadState('networkidle');
}
async function chooseMethod(page, id) {
  await page.locator(`input[name="radio-control-wc-payment-method-options"][value="${id}"]`).check();
}

// Sandbox-only helpers of the disposable mu-plugin (docs/payment-prices.md): stored order and payment counter.
async function stored(page, id, key) {
  const response = await page.request.get(new URL('wp-json/bakata-qa/v1/order/' + id + '?key=' + encodeURIComponent(key), base).href);
  assert.equal(response.status(), 200, 'Stored order readable');
  return response.json();
}
async function attempts(page) {
  return (await (await page.request.get(new URL('wp-json/bakata-qa/v1/attempts', base).href)).json()).attempts;
}
function expectStored(order, { method, total, saving, status }, label) {
  assert.equal(order.payment_method, method, label + ' stored payment method');
  assert.equal(order.total, total, label + ' stored total');
  if (status) assert.match(order.status, status, label + ' status ' + order.status);
  assert.deepEqual(order.fees.filter(fee => fee.name === 'Ahorro por pago anticipado').map(fee => fee.total), saving ? [-saving] : [], label + ' saving line');
}
const isPrepaid = id => id.startsWith('woo-mercado-pago-');
const pending = { name: 'bakata_qa_pending', value: '1', url: base.origin };

// 3. A purchase: product page choice (preference), cart, checkout, switching both ways, placing.
// "sent" is the method the place-order request really carries when it is not the one shown (only payment_method is changed).
async function purchase({ slug = 'ci-pay-regular', qty = 1, preference, pay, sent, unit = 99900, prepaidUnit = 89900, expectMismatch = false, width = 390, shots = false, tag, cookies = [] }) {
  const ctx = await context(width);
  if (cookies.length) await ctx.addCookies(cookies);
  const page = await ctx.newPage();
  const label = tag || `${slug} x${qty} pref=${preference} pay=${pay}`;
  const record = { step: 'purchase', label };
  try {
    await openProduct(page, slug);
    if (preference) await page.locator(`.bk-pay input[value="${preference}"]`).check();
    if (qty > 1) await page.locator('input.qty').fill(String(qty));
    await Promise.all([page.waitForLoadState('load'), page.locator(ADD).click()]);
    await page.goto(new URL('cart/', base).href, { waitUntil: 'load' });
    await page.locator('.wc-block-cart-items__row').first().waitFor({ state: 'visible' });
    const prefGateway = preference === 'prepaid' ? PREPAID : 'cod';
    await page.goto(new URL('checkout/', base).href, { waitUntil: 'load' });
    await page.locator('main.bk-checkout .wc-block-checkout__form').waitFor({ state: 'visible' });
    await fillCheckout(page);
    await page.waitForFunction(() => document.querySelector('.wc-block-components-shipping-rates-control'), undefined, { timeout: 15000 });
    // Let the address updates finish: a late answer to one of them would draw an old cart over the new choice.
    await settle(page);
    const cod = unit * qty, prepaid = prepaidUnit * qty, saving = cod - prepaid;
    if (preference) assert.equal(await page.locator(`input[name="radio-control-wc-payment-method-options"][value="${prefGateway}"]`).isChecked(), true, 'Preference preselects ' + prefGateway);
    await expectTotal(page, preference === 'prepaid' ? prepaid : cod, preference === 'prepaid' ? saving : 0, label + ' preselected');
    await chooseMethod(page, 'cod');
    await expectTotal(page, cod, 0, label + ' cod');
    await chooseMethod(page, PREPAID);
    await expectTotal(page, prepaid, saving, label + ' prepaid');
    await chooseMethod(page, 'cod');
    await expectTotal(page, cod, 0, label + ' cod again');
    if (shots) {
      await chooseMethod(page, PREPAID);
      await expectTotal(page, prepaid, saving, label + ' prepaid shot');
      await page.screenshot({ path: out('prepaid-checkout-' + width + '.png'), fullPage: true });
      await noOverflow(page, 'checkout ' + width);
      await axeClean(page, 'checkout ' + width);
    }
    await chooseMethod(page, pay === 'cod' ? 'cod' : PREPAID);
    await expectTotal(page, pay === 'cod' ? cod : prepaid, pay === 'cod' ? 0 : saving, label + ' before confirming');
    const sentMethod = sent || (pay === 'cod' ? 'cod' : PREPAID);
    const beforeAttempts = await attempts(page);
    if (sent) {
      // Only payment_method changes; every other field stays as the browser built it.
      await page.route(/wc\/store\/v1\/checkout(\?(?!.*__experimental).*)?$/, async route => {
        const request = route.request();
        if (request.method() !== 'POST') return route.continue();
        const body = JSON.parse(request.postData() || '{}');
        body.payment_method = sent;
        return route.continue({ postData: JSON.stringify(body) });
      });
    }
    const response = page.waitForResponse(r => /wc\/store\/v1\/checkout/.test(r.url()) && r.request().method() === 'POST' && !/__experimental/.test(r.url()));
    await page.locator('main.bk-checkout .wc-block-components-checkout-place-order-button').click();
    const reply = await response;
    record.status = reply.status();
    if (expectMismatch) {
      // The shown total was lower than what the server computes for the method really sent: refused, nothing charged.
      const body = await reply.json();
      assert.equal(reply.status(), 409, label + ' status');
      assert.equal(body.code, 'woocommerce_rest_checkout_total_mismatch', label + ' error code');
      assert.equal(body.data.expected_total, prepaid, label + ' expected total is the one shown');
      assert.equal(body.data.actual_total, cod, label + ' actual total is the server one');
      assert.equal(await attempts(page), beforeAttempts, label + ' no payment attempted');
      const draft = await (await page.request.get(new URL('wp-json/wc/store/v1/checkout', base).href)).json();
      assert(!draft.order_id, label + ' no order created');
      record.code = body.code;
    } else {
      assert.equal(reply.status(), 200, label + ' place order status');
      await page.waitForURL(/order-received/, { timeout: 30000 });
      const url = new URL(page.url());
      record.orderId = Number(url.pathname.match(/order-received\/(\d+)/)?.[1]);
      record.key = url.searchParams.get('key');
      // The saved order, not the screen: method, total and saving line follow the method really sent.
      const order = await stored(page, record.orderId, record.key);
      expectStored(order, { method: sentMethod, total: isPrepaid(sentMethod) ? prepaid : cod, saving: isPrepaid(sentMethod) ? saving : 0, status: cookies.length ? /^pending$/ : undefined }, label);
      assert.equal(await attempts(page), beforeAttempts + 1, label + ' one payment attempted');
      record.stored = order;
    }
    results.push(record);
    return record;
  } catch (error) {
    failures.push({ ...record, error: String(error) });
    await page.screenshot({ path: out('failure-prepaid-' + label.replace(/\W+/g, '-') + '.png'), fullPage: true }).catch(() => {});
    return record;
  } finally { await ctx.close(); }
}

// 4. The preferred method is missing at checkout (for example cash on delivery is not available for the chosen shipping):
// the method and the total really used must agree, on screen and in the saved order.
async function missingPreference(hide, tag) {
  const ctx = await context(390);
  await ctx.addCookies([{ name: 'bakata_qa_hide', value: hide.join(','), url: base.origin }]);
  const page = await ctx.newPage();
  const record = { step: 'missing-preference', label: tag };
  try {
    await openProduct(page, 'ci-pay-regular');
    await page.locator('.bk-pay input[value="cod"]').check(); // the product page still offers it: the gateway is enabled
    await Promise.all([page.waitForLoadState('load'), page.locator(ADD).click()]);
    await page.goto(new URL('checkout/', base).href, { waitUntil: 'load' });
    await page.locator('main.bk-checkout .wc-block-checkout__form').waitFor({ state: 'visible' });
    await fillCheckout(page);
    await page.waitForFunction(() => document.querySelector('.wc-block-components-shipping-rates-control'), undefined, { timeout: 15000 });
    await settle(page);
    const options = await page.locator('input[name="radio-control-wc-payment-method-options"]').evaluateAll(els => els.map(el => ({ value: el.value, checked: el.checked })));
    for (const id of hide) assert(!options.some(o => o.value === id), id + ' is really missing at checkout');
    const checked = options.filter(o => o.checked).map(o => o.value);
    assert.equal(checked.length, 1, 'One method is selected: ' + JSON.stringify(options));
    const method = checked[0];
    await expectTotal(page, isPrepaid(method) ? 89900 : 99900, isPrepaid(method) ? 10000 : 0, tag + ' total of the method shown (' + method + ')');
    await settle(page);
    const response = page.waitForResponse(r => /wc\/store\/v1\/checkout/.test(r.url()) && r.request().method() === 'POST' && !/__experimental/.test(r.url()));
    await page.locator('main.bk-checkout .wc-block-components-checkout-place-order-button').click();
    assert.equal((await response).status(), 200, tag + ' place order');
    await page.waitForURL(/order-received/, { timeout: 30000 });
    const url = new URL(page.url());
    const order = await stored(page, Number(url.pathname.match(/order-received\/(\d+)/)?.[1]), url.searchParams.get('key'));
    expectStored(order, { method, total: isPrepaid(method) ? 89900 : 99900, saving: isPrepaid(method) ? 10000 : 0 }, tag);
    record.method = method; record.stored = order;
    results.push(record);
  } catch (error) {
    failures.push({ ...record, error: String(error) });
    await page.screenshot({ path: out('failure-prepaid-' + tag.replace(/\W+/g, '-') + '.png'), fullPage: true }).catch(() => {});
  } finally { await ctx.close(); }
}

// 5. Paying an existing order (pay-for-order). An order that carries the saving line can only be paid with a prepaid gateway.
const orderPayUrl = (id, key) => new URL('checkout/order-pay/' + id + '/?pay_for_order=true&key=' + encodeURIComponent(key), base).href;
const BILLING = { first_name: 'CI', last_name: 'Fixture', address_1: 'Calle de prueba 123', address_2: '', city: 'Bogotá', state: 'CO-DC', postcode: '110111', country: 'CO', email: 'prepaid-test@example.invalid', phone: '3000000000' };
async function storeApiNonce(page) {
  const response = await page.request.get(new URL('wp-json/wc/store/v1/cart', base).href);
  const nonce = response.headers()['nonce'];
  assert(nonce, 'Store API nonce');
  return nonce;
}
async function emptyCart(page) {
  assert.equal((await (await page.request.get(new URL('wp-json/wc/store/v1/cart', base).href)).json()).items.length, 0, 'Buyer cart is empty');
}
async function payExisting({ via, tag, pendingPreference, tryMethod, retryMethod, apiPath = 'wp-json/wc/store/v1/checkout/{id}', slug = 'ci-pay-regular' }) {
  // An unfinished order: placed with the gateway of the preference and left pending.
  const offer = slug !== 'ci-pay-none'; // a product without prepaid price is priced the same for every method
  const made = await purchase({ slug, preference: offer ? pendingPreference : undefined, pay: pendingPreference === 'prepaid' ? 'prepaid' : 'cod', prepaidUnit: offer ? 89900 : 99900, cookies: [pending], tag: tag + ' (pending order)' });
  if (!made.orderId) return;
  const prepaidOrder = pendingPreference === 'prepaid';
  const total = offer && prepaidOrder ? 89900 : 99900;
  const saving = offer && prepaidOrder ? 10000 : 0;
  const original = prepaidOrder ? PREPAID : 'cod';
  const ctx = await context(390);
  const page = await ctx.newPage();
  const record = { step: 'pay-existing', label: tag, orderId: made.orderId };
  try {
    await emptyCart(page);
    const url = orderPayUrl(made.orderId, made.key);
    const before = await attempts(page);
    const apiUrl = new URL(apiPath.replace('{id}', made.orderId) + '?key=' + encodeURIComponent(made.key) + '&billing_email=' + encodeURIComponent(BILLING.email), base).href;
    if (tryMethod) {
      if (via === 'classic') {
        await page.goto(url, { waitUntil: 'load' });
        const offered = await page.locator('input[name="payment_method"]').evaluateAll(els => els.map(el => el.value));
        record.offered = offered;
        const nonce = await page.locator('input[name="woocommerce-pay-nonce"]').first().getAttribute('value');
        const reply = await page.request.post(url, { form: { woocommerce_pay: '1', 'woocommerce-pay-nonce': nonce, payment_method: tryMethod }, maxRedirects: 0 });
        record.tryStatus = reply.status();
        if (offer) assert.notEqual(reply.status(), 302, tag + ' the other kind of method is not sent to a payment');
      } else {
        const reply = await page.request.post(apiUrl, { headers: { Nonce: await storeApiNonce(page) }, data: { billing_address: BILLING, payment_method: tryMethod } });
        record.tryStatus = reply.status();
        const body = await reply.json().catch(() => ({ code: 'not-json', text: 'unexpected reply' }));
        if (offer) {
          assert.equal(reply.status(), 400, tag + ' refused');
          assert.equal(body.code, 'woocommerce_rest_checkout_payment_method_disabled', tag + ' refusal code');
        }
      }
      const order = await stored(page, made.orderId, made.key);
      if (offer) {
        expectStored(order, { method: original, total, saving, status: /^pending$/ }, tag + ' after the refused attempt');
        assert.equal(await attempts(page), before, tag + ' no payment attempted');
        if (via === 'classic') assert(record.offered.length && record.offered.every(id => isPrepaid(id) === prepaidOrder), tag + ' only gateways of the priced kind are offered: ' + JSON.stringify(record.offered));
      }
    }
    // Pay it: prepaid orders with the prepaid gateway (empty cart), cod-priced orders with cash on delivery.
    if (via === 'classic') {
      await page.goto(url, { waitUntil: 'load' });
      await page.locator(`input[name="payment_method"][value="${retryMethod}"]`).check();
      const terms = page.locator('input[name="terms"]');
      if (await terms.count()) await terms.check();
      await Promise.all([page.waitForURL(/order-received/, { timeout: 30000 }), page.locator('#place_order').click()]);
    } else {
      const reply = await page.request.post(apiUrl, { headers: { Nonce: await storeApiNonce(page) }, data: { billing_address: BILLING, payment_method: retryMethod } });
      assert.equal(reply.status(), 200, tag + ' retry status ' + await reply.text().then(t => t.slice(0, 200)));
    }
    const order = await stored(page, made.orderId, made.key);
    expectStored(order, { method: retryMethod, total, saving, status: /^(on-hold|processing)$/ }, tag + ' after paying');
    assert.equal(await attempts(page), before + 1, tag + ' one payment attempted');
    record.stored = order;
    results.push(record);
  } catch (error) {
    failures.push({ ...record, error: String(error) });
  } finally { await ctx.close(); }
}

// BAKATA_QA_ONLY=<group> runs one group while debugging: pages, purchases, missing, existing.
const only = process.env.BAKATA_QA_ONLY;
const want = group => !only || only === group;
async function resumeCart() {
  const tag = 'cart checkout resumed with the other method';
  const ctx = await context(390);
  await ctx.addCookies([{ name: 'bakata_qa_pending', value: 'fail', url: base.origin }]);
  const page = await ctx.newPage();
  try {
    await openProduct(page, 'ci-pay-regular');
    await Promise.all([page.waitForLoadState('load'), page.locator(ADD).click()]);
    await page.goto(new URL('checkout/', base).href, { waitUntil: 'load' });
    await page.locator('main.bk-checkout .wc-block-checkout__form').waitFor({ state: 'visible' });
    await fillCheckout(page);
    const place = async method => {
      await chooseMethod(page, method);
      await settle(page);
      await expectTotal(page, method === PREPAID ? 89900 : 99900, method === PREPAID ? 10000 : 0, tag + ' ' + method);
      const response = page.waitForResponse(r => /wc\/store\/v1\/checkout/.test(r.url()) && r.request().method() === 'POST' && !/__experimental/.test(r.url()));
      await page.locator('main.bk-checkout .wc-block-components-checkout-place-order-button').click();
      return (await response).json();
    };
    const first = await place(PREPAID); // the payment fails: the order stays pending
    const one = await stored(page, first.order_id, first.order_key);
    expectStored(one, { method: PREPAID, total: 89900, saving: 10000, status: /^pending$/ }, tag + ' first');
    assert.equal(one.priced_for, 'prepaid', tag + ' first marker');
    const second = await place('cod');
    assert.equal(second.order_id, first.order_id, tag + ' same order');
    const two = await stored(page, first.order_id, first.order_key);
    expectStored(two, { method: 'cod', total: 99900, saving: 0, status: /^pending$/ }, tag + ' second');
    assert.equal(two.priced_for, 'other', tag + ' second marker');
    results.push({ step: 'resume-cart', label: tag, orderId: first.order_id });
  } catch (error) { failures.push({ step: 'resume-cart', label: tag, error: String(error) }); } finally { await ctx.close(); }
}

try {
  if (want('pages')) {
    for (const width of [320, 390, 768, 1440]) await productPage(width);
    await plainProducts();
  }
  if (want('purchases')) {
  await purchase({ preference: 'prepaid', pay: 'prepaid', shots: true, width: 390, tag: 'prepaid one unit' });
  await purchase({ preference: 'cod', pay: 'cod', tag: 'cod one unit' });
  await purchase({ preference: 'prepaid', pay: 'prepaid', qty: 2, tag: 'prepaid two units' });
  await purchase({ preference: 'cod', pay: 'cod', qty: 2, tag: 'cod two units' });
  await purchase({ preference: 'prepaid', pay: 'prepaid', width: 1440, shots: true, tag: 'prepaid wide' });
  // Cheating: the preference says one thing, the method used says another; the server follows the method used.
  await purchase({ preference: 'prepaid', pay: 'cod', tag: 'cheat prepaid preference, pay cod' });
  await purchase({ preference: 'cod', pay: 'prepaid', tag: 'cod preference, pay prepaid' });
  // Only payment_method changes in the place-order request.
  // Shown prepaid, sent cod: the server total is higher than the confirmed one, so WooCommerce refuses (409) before any order or payment.
  await purchase({ preference: 'prepaid', pay: 'prepaid', sent: 'cod', expectMismatch: true, tag: 'shown prepaid, sent cod' });
  // Shown cod, sent prepaid: the server total is lower, which WooCommerce accepts; the order is charged what the method really sent costs.
  await purchase({ preference: 'cod', pay: 'cod', sent: PREPAID, tag: 'shown cod, sent prepaid' });
  }
  if (want('missing')) {
  // The preferred method is not available at checkout: method and total agree.
  await missingPreference(['cod'], 'cod missing, others available');
  await missingPreference(['cod', 'bacs'], 'cod and offline missing, only prepaid left');
  }
  if (want('existing')) {
  // Existing orders.
  await payExisting({ via: 'classic', tag: 'classic: pending prepaid order, try cod, retry prepaid', pendingPreference: 'prepaid', tryMethod: 'cod', retryMethod: PREPAID });
  await payExisting({ via: 'store-api', tag: 'store api: pending prepaid order, try cod, retry prepaid', pendingPreference: 'prepaid', tryMethod: 'cod', retryMethod: PREPAID });
  await payExisting({ via: 'classic', tag: 'classic: pending cod order paid with cod', pendingPreference: 'cod', retryMethod: 'cod' });
  await payExisting({ via: 'store-api', tag: 'store api: pending cod order paid with cod', pendingPreference: 'cod', retryMethod: 'cod' });
    // The kind of method an order was priced for: cod-priced orders are not retried with prepaid, upper-case route or not.
    const priced = { pendingPreference: 'cod', tryMethod: PREPAID, retryMethod: 'cod' };
    await payExisting({ via: 'classic', tag: 'classic: pending cod order, try prepaid, retry cod', ...priced });
    await payExisting({ via: 'store-api', tag: 'store api: pending cod order, try prepaid, retry cod', ...priced });
    await payExisting({ via: 'store-api', tag: 'store api upper-case route: pending cod order, try prepaid, retry cod', apiPath: 'wp-json/wc/store/v1/CHECKOUT/{id}', ...priced });
    const prepaidOrder = { pendingPreference: 'prepaid', tryMethod: 'cod', retryMethod: PREPAID };
    await payExisting({ via: 'store-api', tag: 'store api upper-case route: pending prepaid order, try cod', apiPath: 'wp-json/wc/store/v1/CHECKOUT/{id}', ...prepaidOrder });
    await payExisting({ via: 'store-api', tag: 'store api trailing slash: pending prepaid order, try cod', apiPath: 'wp-json/wc/store/v1/checkout/{id}/', ...prepaidOrder });
    // No prepaid price: priced the same for any method, so either method pays it as before.
    await payExisting({ via: 'store-api', tag: 'no offer: pending cod order paid with prepaid', pendingPreference: 'cod', retryMethod: PREPAID, slug: 'ci-pay-none' });
    await payExisting({ via: 'classic', tag: 'no offer: pending prepaid order paid with cod', pendingPreference: 'prepaid', retryMethod: 'cod', slug: 'ci-pay-none' });
    await resumeCart();
  }
} finally {
  await browser.close();
  await writeFile(out('prepaid-price-summary.json'), JSON.stringify({ results, failures }, null, 2));
}
console.log(JSON.stringify({ results: results.map(({ step, label, width, orderId, status, code, tryStatus }) => ({ step, label, width, orderId, status, code, tryStatus })), failures }, null, 1));
if (failures.length) process.exitCode = 1;
