import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const root = fileURLToPath(new URL('../', import.meta.url));
// Exercise the script returned by PHP, not a separately maintained JS copy.
const script = execFileSync(process.env.PHP_BINARY || 'php', ['-r',
  `require 'wp-content/plugins/bakata-core/src/Payments/MercadoPagoAdminGuard.php'; echo \\Bakata\\Core\\Payments\\MercadoPagoAdminGuard::script();`,
], { cwd: root, encoding: 'utf8' });
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => route.abort());
  await page.setContent('<form id="settings"><div id="supportModal"></div></form>');
  await page.addScriptTag({ content: script });
  await page.addScriptTag({ content: script });
  for (const id of ['mp-pagination', 'selectAllCheckbox', 'downloadSelected']) {
    assert.equal(await page.locator(`#${id}`).count(), 1);
    assert.equal(await page.locator(`#supportModal > #${id}`).count(), 1);
    assert.equal(await page.locator(`#${id}`).evaluate(el => el.hidden), true);
  }
  assert.equal(await page.locator('#downloadSelected').getAttribute('type'), 'button');
  assert.equal(await page.locator('#selectAllCheckbox').getAttribute('type'), 'checkbox');
  await page.locator('#downloadSelected').evaluate(el => el.click());
  assert.equal(page.url(), 'about:blank');
  await page.setContent('<div id="supportModal"><button id="downloadSelected" type="button">Original</button></div>');
  await page.addScriptTag({ content: script });
  assert.equal(await page.locator('#downloadSelected').textContent(), 'Original');
  assert.equal(await page.locator('#downloadSelected').evaluate(el => el.hidden), false);
  await page.setContent('<form id="settings"></form>');
  await page.addScriptTag({ content: script });
  assert.equal(await page.locator('#mp-pagination, #selectAllCheckbox, #downloadSelected').count(), 0);
  assert.deepEqual(errors, []);
  console.log('PASS: empty modal, idempotence, inert controls, existing nodes, absent modal; no pageerrors');
} finally {
  await browser.close();
}
