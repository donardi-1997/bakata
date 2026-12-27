import assert from 'node:assert/strict';
import { chromium } from 'playwright';

assert.equal(process.env.BAKATA_CI_FIXTURES, '1', 'Use only disposable local QA data');
const base = new URL(process.env.BAKATA_QA_BASE_URL || process.env.BAKATA_QA_URL || 'http://localhost:8080/');
const browser = await chromium.launch();
const context = await browser.newContext({ locale: 'es-CO' });
const providers = [];
const page = await context.newPage();
page.on('request', request => {
  const url = new URL(request.url());
  if (url.hostname.endsWith('googletagmanager.com')) providers.push(url.pathname.includes('gtag/js') ? 'ga4' : 'gtm');
  if (url.hostname.endsWith('clarity.ms')) providers.push('clarity');
  if (url.hostname === 'connect.facebook.net') providers.push('meta');
});
await context.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
const pauseForProviderRequests = () => page.waitForTimeout(250);
const submitAndReload = async button => { await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), button.click()]); };
try {
  const home = await page.goto(base.href, { waitUntil: 'load' });
  assert(home?.ok(), 'Homepage request failed');
  await page.getByRole('region', { name: '¿Nos ayudas a mejorar Bakatá?' }).waitFor({ state: 'visible' });
  await pauseForProviderRequests();
  assert.deepEqual(providers, [], 'No external provider before consent');

  await page.getByRole('button', { name: 'Elegir qué compartir' }).click();
  await page.locator('[data-bakata-choice="analytics"]').check();
  await submitAndReload(page.getByRole('button', { name: 'Guardar preferencias' }));
  await pauseForProviderRequests();
  assert(providers.includes('ga4') && providers.includes('gtm'), 'Analytics consent loads GA4/GTM on storefront');
  assert(!providers.includes('clarity') && !providers.includes('meta'), 'Analytics consent does not grant advertising or Clarity');
  const consentMode = await page.evaluate(() => {
    const call = Array.from(window.dataLayer || []).find(item => item?.[0] === 'consent' && item?.[1] === 'default');
    return call?.[2] ?? null;
  });
  assert.deepEqual(consentMode, { analytics_storage: 'granted', ad_storage: 'denied', ad_user_data: 'denied', ad_personalization: 'denied' },
    'GTM consent mode keeps ad storage denied when only analytics is allowed');
  assert.deepEqual(await page.evaluate(() => JSON.parse(decodeURIComponent(document.cookie.match(/(?:^|; )bakata_consent=([^;]+)/)?.[1] ?? 'null'))),
    { analytics: true, advertising: false, clarity: false }, 'Consent is purpose-specific');

  providers.length = 0;
  const checkout = await page.goto(new URL('/checkout/', base).href, { waitUntil: 'load' });
  assert(checkout, 'Checkout route must respond');
  await pauseForProviderRequests();
  assert.deepEqual(providers, [], 'No analytics or advertising requests on sensitive checkout URL');

  await page.getByRole('button', { name: 'Preferencias de privacidad' }).click();
  await page.locator('[data-bakata-choice="advertising"]').check();
  await page.locator('[data-bakata-choice="clarity"]').check();
  await submitAndReload(page.getByRole('button', { name: 'Guardar preferencias' }));
  providers.length = 0;
  await page.goto(base.href, { waitUntil: 'load' });
  await pauseForProviderRequests();
  assert(['ga4', 'gtm', 'clarity', 'meta'].every(name => providers.includes(name)), 'Granted purposes load their providers on storefront');

  providers.length = 0;
  await page.getByRole('button', { name: 'Preferencias de privacidad' }).click();
  await submitAndReload(page.getByRole('button', { name: 'Rechazar' }));
  await pauseForProviderRequests();
  assert.deepEqual(providers, [], 'Rejecting/revoking consent stops every provider');
  const consent = await page.evaluate(() => JSON.parse(decodeURIComponent(document.cookie.match(/(?:^|; )bakata_consent=([^;]+)/)?.[1] ?? 'null')));
  assert.deepEqual(consent, { analytics: false, advertising: false, clarity: false });
  console.log('Analytics browser privacy E2E: OK');
} finally {
  await context.close();
  await browser.close();
}
