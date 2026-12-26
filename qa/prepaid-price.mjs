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
    const button = page.locator('.single_add_to_cart_button');
    await page.waitForFunction(() => /^Comprar por/.test(document.querySelector('.single_add_to_cart_button')?.textContent || ''));
    assert.equal((await button.innerText()).trim(), 'Comprar por $ 89.900');
    await options.nth(1).locator('input').check();
    assert.equal((await button.innerText()).trim(), 'Comprar por $ 99.900');
    await options.nth(0).locator('input').check();
    assert.equal((await button.innerText()).trim(), 'Comprar por $ 89.900');
    for (const handle of [options.nth(0), options.nth(1), button]) {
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
      assert.match((await page.locator('.single_add_to_cart_button').innerText()).trim(), /^Agregar al carrito/);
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
    assert.equal((await plain.locator('.single_add_to_cart_button').innerText()).trim(), 'Agregar al carrito');
    await Promise.all([plain.waitForLoadState('load'), plain.locator('.single_add_to_cart_button').click()]);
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
  const read = async selector => (await page.locator(selector).first().innerText());
  const footer = money(await read('.wc-block-components-totals-footer-item .wc-block-components-totals-item__value'));
  const fee = page.locator('.wc-block-components-totals-fees');
  const feeText = await fee.count() ? (await fee.first().innerText()) : '';
  return { total: footer, fee: feeText.replace(/\s+/g, ' ').trim() };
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
async function chooseMethod(page, id) {
  await page.locator(`input[name="radio-control-wc-payment-method-options"][value="${id}"]`).check();
}

// 3. A purchase: product page choice (preference), cart, checkout, switching both ways, placing.
// tamper(route) can change the place-order request to try to cheat.
async function purchase({ slug = 'ci-pay-regular', qty = 1, preference, pay, unit = 99900, prepaidUnit = 89900, tamper, expectBlocked = false, width = 390, shots = false, tag }) {
  const ctx = await context(width);
  const page = await ctx.newPage();
  const label = tag || `${slug} x${qty} pref=${preference} pay=${pay}`;
  const record = { step: 'purchase', label };
  try {
    await openProduct(page, slug);
    await page.locator(`.bk-pay input[value="${preference}"]`).check();
    if (qty > 1) await page.locator('input.qty').fill(String(qty));
    await Promise.all([page.waitForLoadState('load'), page.locator('.single_add_to_cart_button').click()]);
    // The cart shows the price of the product, never a payment preference; the preference only preselects a method.
    await page.goto(new URL('cart/', base).href, { waitUntil: 'load' });
    await page.locator('.wc-block-cart-items__row').first().waitFor({ state: 'visible' });
    const prefGateway = preference === 'prepaid' ? PREPAID : 'cod';
    await page.goto(new URL('checkout/', base).href, { waitUntil: 'load' });
    await page.locator('main.bk-checkout .wc-block-checkout__form').waitFor({ state: 'visible' });
    await fillCheckout(page);
    await page.waitForFunction(() => document.querySelector('.wc-block-components-shipping-rates-control'), undefined, { timeout: 15000 });
    // Let the address updates finish: a late answer to one of them would draw an old cart over the new choice.
    await page.waitForLoadState('networkidle');
    const cod = unit * qty, prepaid = prepaidUnit * qty, saving = cod - prepaid;
    // The preference preselects the method at checkout and the total already matches it.
    assert.equal(await page.locator(`input[name="radio-control-wc-payment-method-options"][value="${prefGateway}"]`).isChecked(), true, 'Preference preselects ' + prefGateway);
    await expectTotal(page, preference === 'prepaid' ? prepaid : cod, preference === 'prepaid' ? saving : 0, label + ' preselected');
    // Change the method both ways: the total is right after every change, before confirming.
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
    const placed = [];
    if (tamper) {
      await page.route(/wc\/store\/v1\/checkout(?!.*__experimental)/, async route => {
        const request = route.request();
        if (request.method() !== 'POST') return route.continue();
        const body = JSON.parse(request.postData() || '{}');
        placed.push({ before: body.payment_method });
        await tamper(body);
        return route.continue({ postData: JSON.stringify(body) });
      });
    }
    const response = page.waitForResponse(r => /wc\/store\/v1\/checkout/.test(r.url()) && r.request().method() === 'POST' && !/__experimental/.test(r.url()));
    await page.locator('main.bk-checkout .wc-block-components-checkout-place-order-button').click();
    const reply = await response;
    record.status = reply.status();
    if (expectBlocked) {
      assert(reply.status() >= 400, label + ' mismatching request must not place an order, got ' + reply.status());
      record.blocked = true;
    } else {
      assert.equal(reply.status(), 200, label + ' place order status');
      await page.waitForURL(/order-received/, { timeout: 30000 });
      const orderId = Number(new URL(page.url()).pathname.match(/order-received\/(\d+)/)?.[1]);
      const text = await page.locator('main').innerText();
      record.orderId = orderId;
      record.confirmationText = text.replace(/\s+/g, ' ').slice(0, 400);
    }
    results.push(record);
    return record;
  } catch (error) {
    failures.push({ ...record, error: String(error) });
    await page.screenshot({ path: out('failure-prepaid-' + label.replace(/\W+/g, '-') + '.png'), fullPage: true }).catch(() => {});
    return record;
  } finally { await ctx.close(); }
}

try {
  for (const width of [320, 390, 768, 1440]) await productPage(width);
  await plainProducts();
  await purchase({ preference: 'prepaid', pay: 'prepaid', shots: true, width: 390, tag: 'prepaid one unit' });
  await purchase({ preference: 'cod', pay: 'cod', tag: 'cod one unit' });
  await purchase({ preference: 'prepaid', pay: 'prepaid', qty: 2, tag: 'prepaid two units' });
  await purchase({ preference: 'cod', pay: 'cod', qty: 2, tag: 'cod two units' });
  await purchase({ preference: 'prepaid', pay: 'prepaid', width: 1440, shots: true, tag: 'prepaid wide' });
  // Cheating: the preference says one thing, the method used says another; the server follows the method used.
  await purchase({ preference: 'prepaid', pay: 'cod', tag: 'cheat prepaid preference, pay cod' });
  await purchase({ preference: 'cod', pay: 'prepaid', tag: 'cod preference, pay prepaid' });
  // The browser shows the prepaid total, then the place-order request is changed to cash on delivery.
  await purchase({ preference: 'prepaid', pay: 'prepaid', expectBlocked: true, tag: 'shown prepaid, sent cod',
    tamper: body => { body.payment_method = 'cod'; body.extensions = { 'bakata-prepaid': { payment_method: PREPAID } }; body.price = 1; body.total = 1; body.payment_data = []; } });
  // The browser shows cash on delivery, the request is changed to prepaid: charged what the method used costs.
  await purchase({ preference: 'cod', pay: 'cod', tag: 'shown cod, sent prepaid',
    tamper: body => { body.payment_method = PREPAID; } });
} finally {
  await browser.close();
  await writeFile(out('prepaid-price-summary.json'), JSON.stringify({ results, failures }, null, 2));
}
console.log(JSON.stringify({ results, failures }, null, 1));
if (failures.length) process.exitCode = 1;
