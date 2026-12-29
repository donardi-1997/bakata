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

  // R4-001: a failed notice script request must not remove the first choice or the withdrawal control.
  for (const saved of [null, { analytics: true, advertising: false, clarity: false }]) {
    const blocked = await browser.newContext({ locale: 'es-CO' });
    await blocked.route('**/*', route => {
      const url = new URL(route.request().url());
      return url.origin === base.origin && !url.pathname.endsWith('/consent-notice.js') ? route.continue() : route.abort();
    });
    if (saved) await blocked.addCookies([{ name: 'bakata_consent', value: encodeURIComponent(JSON.stringify(saved)), url: base.origin }]);
    const visitor = await blocked.newPage();
    await visitor.goto(base.href, { waitUntil: 'load' });
    if (saved) await visitor.getByRole('button', { name: 'Preferencias de privacidad' }).click({ timeout: 5000 });
    await visitor.getByRole('region', { name: '¿Nos ayudas a mejorar Bakatá?' }).waitFor({ state: 'visible', timeout: 5000 });
    const requested = [];
    visitor.on('request', request => {
      if (/(^|\.)(googletagmanager\.com|clarity\.ms|connect\.facebook\.net)$/.test(new URL(request.url()).hostname)) requested.push(request.url());
    });
    await Promise.all([visitor.waitForNavigation({ waitUntil: 'load' }), visitor.getByRole('button', { name: 'No, gracias' }).click()]);
    await visitor.waitForTimeout(250);
    const cookie = (await blocked.cookies()).find(item => item.name === 'bakata_consent');
    assert.deepEqual(JSON.parse(decodeURIComponent(cookie?.value ?? 'null')), { analytics: false, advertising: false, clarity: false });
    assert.deepEqual(requested, [], 'No provider loads with the rejected choice');
    await blocked.close();
  }
  // Choices abandoned with Cerrar or Escape are not choices: reopening shows the stored ones and Save keeps only the intentional change.
  const rejected = encodeURIComponent(JSON.stringify({ analytics: false, advertising: false, clarity: false }));
  const observed = {};
  for (const dismissal of ['Cerrar', 'Escape']) {
    const isolated = await browser.newContext({ locale: 'es-CO' });
    await isolated.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
    await isolated.addCookies([{ name: 'bakata_consent', value: rejected, url: base.origin }]);
    const visitor = await isolated.newPage();
    const requested = [];
    visitor.on('request', request => {
      const url = new URL(request.url());
      if (url.hostname.endsWith('googletagmanager.com')) requested.push(url.pathname.includes('gtag/js') ? 'ga4' : 'gtm');
      if (url.hostname.endsWith('clarity.ms')) requested.push('clarity');
      if (url.hostname === 'connect.facebook.net') requested.push('meta');
    });
    const stored = async () => (await isolated.cookies()).find(item => item.name === 'bakata_consent')?.value;
    const box = purpose => visitor.locator(`[data-bakata-choice="${purpose}"]`);
    const preferences = visitor.getByRole('button', { name: 'Preferencias de privacidad' });
    await visitor.goto(base.href, { waitUntil: 'load' });
    // The link that reopens the choices must be readable on the page background.
    const readable = await preferences.evaluate(button => {
      const channel = value => { const v = value / 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; };
      const luminance = color => { const [r, g, b] = color.match(/\d+/g).slice(0, 3).map(Number); return .2126 * channel(r) + .7152 * channel(g) + .0722 * channel(b); };
      let surface = button;
      while (surface && /rgba\(.*, 0\)|transparent/.test(getComputedStyle(surface).backgroundColor)) surface = surface.parentElement;
      const high = luminance(getComputedStyle(button).color), low = luminance(getComputedStyle(surface || document.body).backgroundColor);
      return { ratio: (Math.max(high, low) + .05) / (Math.min(high, low) + .05), inBand: !!button.closest('.bk-footer-bottom') };
    });
    assert(readable.ratio >= 4.5, 'Privacy preferences link is not readable: contrast ' + readable.ratio.toFixed(2));
    assert(readable.inBand, 'Privacy preferences link must sit inside the footer band, not after it');
    await preferences.click();
    await box('advertising').check();
    if (dismissal === 'Cerrar') await visitor.getByRole('button', { name: 'Cerrar' }).click();
    else await visitor.keyboard.press('Escape');
    await visitor.waitForTimeout(250);
    const dismissed = { hidden: await visitor.locator('#bakata-consent').isHidden(), cookieKept: (await stored()) === rejected, requested: [...requested] };
    await preferences.click();
    const advertisingOnReopen = await box('advertising').isChecked();
    await box('analytics').check();
    await Promise.all([visitor.waitForNavigation({ waitUntil: 'load' }), visitor.getByRole('button', { name: 'Guardar preferencias' }).click()]);
    await visitor.waitForTimeout(250);
    observed[dismissal] = { dismissed, advertisingOnReopen, saved: JSON.parse(decodeURIComponent((await stored()) ?? 'null')),
      providers: [...new Set(requested)].sort() };
    await isolated.close();
  }
  const expected = { dismissed: { hidden: true, cookieKept: true, requested: [] }, advertisingOnReopen: false,
    saved: { analytics: true, advertising: false, clarity: false }, providers: ['ga4', 'gtm'] };
  assert.deepEqual(observed, { Cerrar: expected, Escape: expected }, 'Abandoned choices are never shown again nor saved');
  console.log('Analytics browser privacy E2E: OK');
} finally {
  await context.close();
  await browser.close();
}
