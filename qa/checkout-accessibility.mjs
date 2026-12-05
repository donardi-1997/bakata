import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';

const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  await page.setContent(`
    <label for="email">Correo electrónico</label>
    <input id="email" aria-describedby="guest-notice">
    <p id="guest-notice">Compra como invitado</p>
    <div role="alert"><p id="email-error" hidden></p></div>
  `);
  await page.addScriptTag({
    path: fileURLToPath(new URL('../wp-content/themes/bakata/assets/js/checkout-accessibility.js', import.meta.url)),
  });

  const email = page.locator('#email');
  await email.evaluate(field => {
    const error = document.querySelector('#email-error');
    error.textContent = 'Introduce un correo electrónico válido.';
    error.hidden = false;
    field.setAttribute('aria-errormessage', error.id);
    field.setAttribute('aria-invalid', 'true');
  });
  await page.waitForFunction(() => document.querySelector('#email')?.getAttribute('aria-describedby') === 'guest-notice email-error');
  assert.equal(await email.getAttribute('aria-errormessage'), 'email-error', 'Preserve native error relation');

  await email.evaluate(field => field.setAttribute('aria-describedby', 'checkout-help'));
  await page.waitForFunction(() => document.querySelector('#email')?.getAttribute('aria-describedby') === 'checkout-help email-error');

  await email.evaluate(field => field.setAttribute('aria-invalid', 'false'));
  await page.waitForFunction(() => document.querySelector('#email')?.getAttribute('aria-describedby') === 'checkout-help');
  assert.equal(await page.locator('#email-error').innerText(), 'Introduce un correo electrónico válido.', 'Do not rewrite WooCommerce error text');

  await email.evaluate(field => {
    field.setAttribute('aria-invalid', 'true');
    field.setAttribute('aria-errormessage', 'missing-error');
  });
  await page.waitForFunction(() => document.querySelector('#email')?.getAttribute('aria-describedby') === 'checkout-help');

  await email.evaluate(field => {
    field.setAttribute('aria-errormessage', 'email-error');
    field.setAttribute('aria-describedby', 'guest-notice email-error');
  });
  await page.waitForFunction(() => document.querySelector('#email')?.getAttribute('aria-describedby') === 'guest-notice email-error');
  await email.evaluate(field => field.removeAttribute('aria-errormessage'));
  await page.waitForFunction(() => document.querySelector('#email')?.getAttribute('aria-describedby') === 'guest-notice');
  assert.equal(await email.getAttribute('aria-errormessage'), null, 'Clear removed error relation');
  console.log('Checkout accessibility relationships: OK');
} finally {
  await browser.close();
}
