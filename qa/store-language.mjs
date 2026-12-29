import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';

// Spanish (Colombia) storefront proof: product, add-to-cart notice, cart, checkout (both payment
// methods), a validation error, order received, and the customer and admin emails (Mailpit).
// Disposable local sandbox only (scripts/dev_sandbox.py, locale es_CO, no language pack installed).
//   BAKATA_QA_BASE_URL    http://localhost:<WP_PORT>/
//   BAKATA_QA_MAIL_URL    http://localhost:<MAILPIT_HTTP_PORT>/
//   BAKATA_QA_PRODUCT     product slug (default termo-de-prueba)
//   BAKATA_PLAYWRIGHT     optional path of a playwright-core install
// Writes screenshots, page texts and report.json under qa/reports/store-language/<run>/ (ignored by Git).
const require = createRequire(import.meta.url);
const playwright = await import(process.env.BAKATA_PLAYWRIGHT
  ? require('node:url').pathToFileURL(require.resolve(process.env.BAKATA_PLAYWRIGHT)).href
  : 'playwright');
const chromium = playwright.chromium ?? playwright.default.chromium;
const base = new URL(process.env.BAKATA_QA_BASE_URL || 'http://localhost:8080/');
const mail = new URL(process.env.BAKATA_QA_MAIL_URL || 'http://localhost:8025/');
assert(['localhost', '127.0.0.1'].includes(base.hostname), 'Local sandbox only');
assert(['localhost', '127.0.0.1'].includes(mail.hostname), 'Local Mailpit only');
const slug = process.env.BAKATA_QA_PRODUCT || 'termo-de-prueba';
const run = process.env.BAKATA_QA_RUN_ID || new Date().toISOString().replace(/\D/g, '').slice(0, 14);
assert(/^[A-Za-z0-9_-]{1,80}$/.test(run), 'Invalid run id');
const outDir = fileURLToPath(new URL(`./reports/store-language/${run}/`, import.meta.url));
await mkdir(outDir, { recursive: true });

// Unambiguous English function and commerce words. A line with one of them is reported for review.
const ENGLISH = /\b(the|your|you|and|with|for|of|is|are|has|have|been|this|that|from|will|please|order|address|payment|shipping|contact|information|billing|items?|quantity|price|delivery|required|summary|place|continue|apply|remove|edit|view|cart|checkout|free|add|details|thank|thanks|received|number|date|method|note|notes|coupon|phone|first|last|name|country|region|state|city|postcode|optional|use|same|login|account|password|search|home|shop|skip|content|menu|close|open|loading|error|invalid|enter|select|choose|back|next|save|update|cancel|sign|log|register|subscribe|newsletter|download|related|products?|description|reviews?|sku|category|tags?|stock|available|sale|off|new|sorry|hello|hi|customer|admin|store|site|website|link|click|here|below|above|once|when|if|not|can|could|would|should|may|must|just|only|also|all|any|each|every|other|more|less|about|before|after|during)\b/i;
const AMBIGUOUS_OK = /^(total|subtotal|email|nombre|bakat[aá].*)$/i;
const report = { run, base: base.href, steps: [], english: {}, failures: [] };
const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1280, height: 1000 }, locale: 'es-CO', reducedMotion: 'reduce',
});
await context.route('**/*', route => {
  const url = new URL(route.request().url());
  return [base.origin, mail.origin].includes(url.origin) || url.protocol === 'data:' ? route.continue() : route.abort();
});
const page = await context.newPage();
let orderPosts = 0; // placed-order requests (the Store API checkout without totals calculation)
page.on('request', r => {
  if (r.method() === 'POST' && /store\/v1\/checkout\?_locale/.test(r.url())) orderPosts += 1;
});

function lines(text) {
  return [...new Set(String(text).split(/\n+/).map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean))];
}
async function visibleText(p) {
  return p.evaluate(() => {
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    const text = document.body.innerText;
    const attrs = [...document.querySelectorAll('[placeholder],[aria-label],[title],[alt],input[type=submit],input[type=button]')]
      .flatMap(e => [e.getAttribute('placeholder'), e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('alt'),
        ['submit', 'button'].includes(e.type) ? e.value : null]).filter(Boolean);
    return text + '\n' + attrs.map(a => '[attr] ' + a).join('\n') + '\n' + out.length;
  });
}
async function capture(name, p = page, extra = '') {
  const text = (await visibleText(p)) + extra;
  await p.screenshot({ path: outDir + name + '.png', fullPage: true });
  await writeFile(outDir + name + '.txt', text, 'utf8');
  const flagged = lines(text).filter(l => ENGLISH.test(l) && !AMBIGUOUS_OK.test(l));
  report.english[name] = flagged;
  report.steps.push({ name, url: p.url(), lines: lines(text).length, englishLines: flagged.length });
  console.log(`${name}: ${flagged.length} English-looking line(s)`);
  for (const l of flagged) console.log('    ' + l);
  return text;
}
function expectText(name, text, patterns) {
  for (const pattern of patterns) {
    if (!pattern.test(text)) report.failures.push(`${name}: missing ${pattern}`);
  }
}
function forbidText(name, text, patterns) {
  for (const pattern of patterns) {
    if (pattern.test(text)) report.failures.push(`${name}: found ${pattern}`);
  }
}
const url = path => new URL(path, base).href;
const NEVER = [/contra\s+reembolso/i];

async function fillCheckout(email) {
  await page.locator('#email').fill(email);
  const shipping = page.locator('#shipping-first_name');
  // A returning session shows the saved address as a card: open the form to type over it.
  await page.waitForTimeout(1000);
  if (!(await shipping.isVisible())) await page.locator('.wc-block-components-address-card__edit').first().click();
  await shipping.waitFor({ state: 'visible' });
  await shipping.fill('Prueba');
  await page.locator('#shipping-last_name').fill('Idioma');
  await page.locator('#shipping-address_1').fill('Calle 1 # 2-3');
  await page.locator('#shipping-city').fill('Bogotá');
  const state = page.locator('#shipping-state');
  if (await state.count()) await state.selectOption({ index: 2 }).catch(() => {});
  const phone = page.locator('#shipping-phone');
  if (await phone.count()) await phone.fill('3001234567');
}
async function placeOrder(label) {
  // The block ignores a click while it is still recalculating the totals, so wait for quiet first
  // and press again if nothing was sent.
  const button = page.locator('.wc-block-components-checkout-place-order-button');
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    await page.waitForLoadState('networkidle').catch(() => {});
    await button.scrollIntoViewIfNeeded();
    await page.waitForTimeout(1500);
    const before = orderPosts;
    await button.click();
    try {
      // Once an order request went out, never press again: that would place a second order.
      await page.waitForURL(/order-received/, { timeout: attempt === 3 || orderPosts > before ? 60000 : 12000 });
      return;
    } catch (error) {
      if (attempt === 3 || orderPosts > before) {
        await capture(`zz-${label}-not-placed`);
        throw error;
      }
    }
  }
}

try {
  // Start with an empty Mailpit so that only this run's emails are read.
  await fetch(new URL('api/v1/messages', mail), { method: 'DELETE' });
  // 1. Product page.
  await page.goto(url(`product/${slug}/`), { waitUntil: 'load' });
  let text = await capture('01-product');
  expectText('product', text, [/Agregar al carrito|Añadir al carrito|Comprar/i]);
  forbidText('product', text, [/Add to cart/i, ...NEVER]);

  // 2. Add to cart: notice.
  await page.locator('.single_add_to_cart_button:not(.bk-buy-now,[hidden])').first().click();
  await page.waitForLoadState('load');
  await page.waitForTimeout(1200);
  text = await capture('02-added-notice');
  expectText('notice', text, [/(se ha añadido|se han añadido|agregado).*carrito/i, /Ver carrito/i]);
  forbidText('notice', text, [/has been added to your cart/i, /View cart/i]);

  // 3. Cart.
  await page.goto(url('cart/'), { waitUntil: 'load' });
  await page.locator('.wp-block-woocommerce-cart, .woocommerce-cart-form').first().waitFor({ state: 'visible' });
  await page.waitForTimeout(1500);
  text = await capture('03-cart');
  expectText('cart', text, [/Carrito/i, /Proceder al pago/i, /GRATIS/i]);
  forbidText('cart', text, [/Proceed to Checkout/i, /Cart totals/i, ...NEVER]);

  // 4. Checkout: validation error with an empty form.
  await page.goto(url('checkout/'), { waitUntil: 'load' });
  await page.locator('.wp-block-woocommerce-checkout').waitFor({ state: 'visible' });
  await page.waitForTimeout(2000);
  text = await capture('04-checkout');
  expectText('checkout', text, [/Información de contacto/i, /Dirección de envío/i, /Realizar el pedido/i, /Pago contra entrega/i]);
  forbidText('checkout', text, [/Contact information/i, /Place Order/i, ...NEVER]);

  // 5. Cash on delivery order (fresh page: the error state of the previous step is not the subject here).
  await page.goto(url('checkout/'), { waitUntil: 'load' });
  await page.locator('.wp-block-woocommerce-checkout').waitFor({ state: 'visible' });
  await page.waitForTimeout(2000);
  await fillCheckout('cliente-cod@example.test');
  await page.locator('label[for="radio-control-wc-payment-method-options-cod"]').click();
  await page.waitForTimeout(500);
  text = await capture('06-checkout-cod');
  expectText('checkout cod', text, [/Pago contra entrega/]);
  await placeOrder('cod');
  text = await capture('07-order-received-cod');
  expectText('order received cod', text, [/Pedido recibido|Gracias/i, /Pago contra entrega/, /diciembre|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre/]);
  forbidText('order received cod', text, [/Order received/i, /Thank you/i, /\b(January|February|March|April|May|June|July|August|September|October|November|December)\b/, ...NEVER]);

  // 6. Bank transfer order (second payment method).
  await page.goto(url(`product/${slug}/`), { waitUntil: 'load' });
  await page.locator('.single_add_to_cart_button:not(.bk-buy-now,[hidden])').first().click();
  await page.waitForLoadState('load');
  await page.waitForTimeout(1000);
  await page.goto(url('checkout/'), { waitUntil: 'load' });
  await page.locator('.wp-block-woocommerce-checkout').waitFor({ state: 'visible' });
  await page.waitForTimeout(2000);
  await fillCheckout('cliente-bacs@example.test');
  await page.locator('label[for="radio-control-wc-payment-method-options-bacs"]').click();
  await page.waitForTimeout(500);
  text = await capture('08-checkout-bacs');
  await placeOrder('bacs');
  text = await capture('09-order-received-bacs');
  expectText('order received bacs', text, [/Pedido recibido|Gracias/i]);

  // 6b. Validation error: an empty checkout form (a new visitor, so no saved address) with a product in the cart.
  const fresh = await browser.newContext({ viewport: { width: 1280, height: 1000 }, locale: 'es-CO', reducedMotion: 'reduce' });
  await fresh.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
  const visitor = await fresh.newPage();
  await visitor.goto(url(`product/${slug}/`), { waitUntil: 'load' });
  await visitor.locator('.single_add_to_cart_button:not(.bk-buy-now,[hidden])').first().click();
  await visitor.waitForLoadState('load');
  await visitor.waitForTimeout(1000);
  await visitor.goto(url('checkout/'), { waitUntil: 'load' });
  await visitor.locator('.wp-block-woocommerce-checkout').waitFor({ state: 'visible' });
  await visitor.waitForTimeout(2500);
  await visitor.locator('.wc-block-components-checkout-place-order-button').click();
  await visitor.waitForTimeout(1500);
  text = await capture('05-checkout-validation-error', visitor);
  expectText('validation', text, [/Por favor|válid|obligatori|introduce/i]);
  forbidText('validation', text, [/Please enter|is required|valid email/i]);
  await fresh.close();

  // 7. Emails (Mailpit): customer and admin.
  await page.waitForTimeout(2500);
  const list = await (await fetch(new URL('api/v1/messages?limit=50', mail))).json();
  const emails = [];
  for (const m of list.messages || []) {
    const detail = await (await fetch(new URL(`api/v1/message/${m.ID}`, mail))).json();
    emails.push({ id: m.ID, subject: m.Subject, to: (m.To || []).map(t => t.Address).join(','), html: detail.HTML || '', text: detail.Text || '' });
  }
  report.emails = emails.map(({ id, subject, to }) => ({ id, subject, to }));
  console.log('emails:', JSON.stringify(report.emails));
  const mailPage = await context.newPage();
  let n = 0;
  for (const e of emails.filter(e => /Prueba|pedido|order/i.test(e.subject + e.text))) {
    n += 1;
    const kind = /cliente-/.test(e.to) ? 'cliente' : 'admin';
    await mailPage.setContent(e.html || `<pre>${e.text}</pre>`);
    const name = `10-email-${String(n).padStart(2, '0')}-${kind}`;
    const t = await capture(name, mailPage, `\n[subject] ${e.subject}\n`);
    expectText(name, t, [/pedido/i]);
    forbidText(name, t, [/Thanks for your order|Order summary|New order:|Payment method:|Billing address/i, ...NEVER]);
  }
  assert(n >= 2, 'Expected the customer and admin emails in Mailpit');
} catch (error) {
  report.failures.push('script: ' + (error?.stack || error));
  await page.screenshot({ path: outDir + 'zz-error.png', fullPage: true }).catch(() => {});
} finally {
  await writeFile(outDir + 'report.json', JSON.stringify(report, null, 2), 'utf8');
  await browser.close();
}
console.log('report:', outDir + 'report.json');
if (report.failures.length) {
  console.error('FAILURES:\n' + report.failures.join('\n'));
  process.exit(1);
}
console.log('store language: ok');
