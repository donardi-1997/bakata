import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

assert.equal(process.env.BAKATA_CI_FIXTURES, '1');
const base = new URL(process.env.BAKATA_QA_BASE_URL || process.env.BAKATA_QA_URL || 'http://localhost:8080/');
assert(base.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(base.hostname));
const reports = new URL('./reports/', import.meta.url);
await mkdir(reports, { recursive: true });
const results = [], failures = [];
const browser = await chromium.launch();
for (const test of [
  { name: 'simple-stock', slug: 'ci-pdp-simple', quantity: '6' },
  { name: 'variable-stock', slug: 'ci-pdp-variable', quantity: '6', color: 'Verde' },
  { name: 'variable-missing-selection', slug: 'ci-pdp-variable', quantity: '2' },
  { name: 'buy-simple-stock', slug: 'ci-pdp-simple', quantity: '6', buy: true },
  { name: 'buy-variable-stock', slug: 'ci-pdp-variable', quantity: '6', color: 'Verde', buy: true },
  { name: 'buy-variable-missing-selection', slug: 'ci-pdp-variable', quantity: '2', buy: true },
]) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  // A rejected add never redirects. Never follow one: a Buy that slipped through would open checkout.
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    const routes = [decodeURIComponent(url.pathname), ...url.searchParams.getAll('rest_route')];
    if (url.origin !== base.origin || routes.some(path => /(?:^|\/)(?:checkout|wc\/store\/v\d+\/(?:checkout|batch))(?:\/|$)/i.test(path))) return route.abort();
    if (request.method() !== 'POST' || !request.isNavigationRequest()) return route.continue();
    const upstream = await route.fetch({ maxRedirects: 0 });
    return upstream.status() < 300 ? route.fulfill({ response: upstream })
      : route.fulfill({ status: 409, contentType: 'text/html', body: '<!doctype html><title>Unexpected redirect</title>' });
  });
  const page = await context.newPage();
  try {
    await page.goto(new URL('product/' + test.slug + '/', base).href, { waitUntil: 'load' });
    const form = page.locator('.summary form.cart');
    if (test.color) {
      await page.waitForFunction(() => document.querySelector('.summary .single_add_to_cart_button')?.classList.contains('wc-variation-selection-needed'));
      await form.locator('select[name=attribute_color]').selectOption({ label: test.color });
      await page.waitForFunction(() => Number(document.querySelector('.summary input[name=variation_id]')?.value) > 0);
    }
    // Bypass client-side quantity/variation validation to exercise Woo's server validation.
    const [post] = await Promise.all([
      page.waitForResponse(r => r.request().isNavigationRequest() && r.request().method() === 'POST'),
      form.evaluate((element, { quantity, selector }) => {
        element.querySelector('input.qty').value = quantity;
        const button = element.querySelector(selector);
        if (button.name && !element.querySelector(`input[name="${button.name}"]`)) {
          const field = document.createElement('input');
          field.type = 'hidden'; field.name = button.name; field.value = button.value;
          element.append(field);
        }
        HTMLFormElement.prototype.submit.call(element);
      }, { quantity: test.quantity, selector: test.buy ? '.bk-buy-now' : '.single_add_to_cart_button:not(.bk-buy-now,[hidden])' })
    ]);
    await page.waitForLoadState('load');
    assert.equal(post.status(), 200, 'Invalid submission must not trigger success redirect');
    assert.equal(new URL(page.url()).pathname, new URL('product/' + test.slug + '/', base).pathname, 'Rejected add stays on the product');
    await page.locator('.woocommerce-error, .wc-block-components-notice-banner.is-error').first().waitFor({ state: 'visible' });
    const items = await page.evaluate(async () => {
      const url = new URL(document.querySelector('link[rel="https://api.w.org/"]')?.href || '/wp-json/', location.href);
      if (url.origin !== location.origin) throw Error('Unexpected API origin');
      if (url.searchParams.has('rest_route')) url.searchParams.set('rest_route', '/wc/store/v1/cart');
      else url.pathname = url.pathname.replace(/\/?$/, '/') + 'wc/store/v1/cart';
      const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) throw Error('Store API ' + response.status);
      return (await response.json()).items;
    });
    assert.deepEqual(items, [], 'Rejected add must not change cart');
    results.push({ name: test.name, status: post.status(), cartItems: items.length });
  } catch (error) {
    failures.push({ name: test.name, error: String(error), url: page.url() });
    await page.screenshot({ path: fileURLToPath(new URL('failure-product-validation-' + test.name + '.png', reports)), fullPage: true }).catch(() => {});
  } finally {
    await context.close();
  }
}
// Enter in quantity must meet WooCommerce's own click guard, like a click on "Agregar al carrito".
const enterCases = [
  { name: 'guard-enter-missing-selection', colors: [], message: 'i18n_make_a_selection_text' },
  { name: 'guard-enter-out-of-stock', colors: ['Arena'], message: 'i18n_unavailable_text' },
  { name: 'guard-enter-reset-selection', colors: ['Verde', ''], message: 'i18n_make_a_selection_text' },
];
for (const test of [...enterCases, ...enterCases.map(test => ({ ...test, name: test.name + '-no-theme-script', noThemeScript: true }))]) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    return url.origin === base.origin && !(test.noThemeScript && /\/payment-options(?:\.min)?\.js$/.test(url.pathname))
      ? route.continue() : route.abort();
  });
  const page = await context.newPage();
  const posts = [], dialogs = [];
  page.on('dialog', dialog => { dialogs.push(dialog.message()); dialog.dismiss(); });
  try {
    await page.goto(new URL('product/ci-pdp-variable/', base).href, { waitUntil: 'load' });
    const form = page.locator('.summary form.cart');
    await page.waitForFunction(() => document.querySelector('.summary .single_add_to_cart_button')?.classList.contains('wc-variation-selection-needed'));
    for (const color of test.colors) {
      await form.locator('select[name=attribute_color]').selectOption(color ? { label: color } : '');
      // Arena is the fixture's sold-out variation. Wait for Woo's own button state, not just the ID.
      await page.waitForFunction(chosen => {
        const add = document.querySelector('.summary .single_add_to_cart_button:not(.bk-buy-now,[hidden])').classList;
        if (chosen === '') return add.contains('wc-variation-selection-needed');
        if (chosen === 'Arena') return add.contains('wc-variation-is-unavailable');
        return !add.contains('disabled');
      }, color);
    }
    const cart = () => page.evaluate(async () => {
      const url = new URL(document.querySelector('link[rel="https://api.w.org/"]')?.href || '/wp-json/', location.href);
      if (url.origin !== location.origin) throw Error('Unexpected API origin');
      if (url.searchParams.has('rest_route')) url.searchParams.set('rest_route', '/wc/store/v1/cart');
      else url.pathname = url.pathname.replace(/\/?$/, '/') + 'wc/store/v1/cart';
      const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) throw Error('Store API ' + response.status);
      return (await response.json()).items.map(({ id, quantity }) => ({ id, quantity }));
    });
    const before = await cart();
    const expected = await page.evaluate(key => window.wc_add_to_cart_variation_params[key], test.message);
    page.on('request', request => { if (request.method() === 'POST' && request.isNavigationRequest()) posts.push(new URL(request.url()).pathname); });
    await form.locator('input.qty').fill('2');
    await form.locator('input.qty').press('Enter');
    await page.waitForTimeout(1000);
    await page.waitForLoadState('load');
    assert.deepEqual(posts, [], 'Enter without a purchasable variation must send no POST');
    assert.deepEqual(dialogs, [expected], 'WooCommerce explains why, once');
    assert.deepEqual(await cart(), before, 'Cart unchanged');
    results.push({ name: test.name, posts: posts.length, cartItems: before.length });
  } catch (error) {
    failures.push({ name: test.name, error: String(error), url: page.url() });
    await page.screenshot({ path: fileURLToPath(new URL('failure-product-validation-' + test.name + '.png', reports)), fullPage: true }).catch(() => {});
  } finally {
    await context.close();
  }
}
await browser.close();
await writeFile(fileURLToPath(new URL('summary-product-validation.json', reports)), JSON.stringify({ results, failures }, null, 2));
console.log(JSON.stringify({ results, failures }));
if (failures.length) process.exitCode = 1;
