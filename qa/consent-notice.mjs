// Browser proof for the consent notice. Local sandbox only (scripts/dev_sandbox.py prod).
// Every request that is not local is aborted and reported BEFORE the first navigation; no pixel ID is configured.
//
//   BAKATA_QA_BASE_URL=http://localhost:<port>/ BAKATA_CONSENT_MODE=<shots|check|keyboard|cookies> \
//   BAKATA_CONSENT_OUT=<dir outside the repository> BAKATA_CONSENT_LABEL=<before|after> node qa/consent-notice.mjs
//
// shots:    screenshots of the notice on home, product, cart, checkout and order received at 320, 390, 768 and 1440 px.
// check:    notice visible without scrolling, not a wall, no horizontal overflow, no layout shift, buy / cart / place-order /
//           payment controls and the footer reachable with the notice open (elementFromPoint), at 100 % and 200 % zoom,
//           contrast AA, names and landmarks.
// keyboard: tab order, visible focus, no focus trap, Escape never accepts, reduced motion.
// cookies:  accept / reject / configure / change later; prints the raw cookies so before and after can be compared.
// axe:     axe-core (wcag2a, wcag2aa, wcag21aa, best-practice) on every page at 390 and 1440 px with the notice open and after "No, gracias";
//           violations are listed with their selector; those inside the notice or the footer link fail, the rest are the theme's / WooCommerce's.
//           BAKATA_AXE_PATH = path to axe.min.js (read from disk, never from the network).
// hero:    home, fresh preferences, at 768 / 1024 / 1440 / 1920 px: the open notice covers neither the hero's buttons nor its carousel
//           controls (pointer hit test on first view and after scrolling each into view; at 1440 px all are in the first view), and the
//           privacy link points at the local privacy page (BAKATA_CONSENT_PRIVACY, default /politica-de-privacidad/), opens it, and leaves the choice unset.
// Env: BAKATA_CONSENT_PRODUCT (path), BAKATA_CONSENT_PRODUCT_ID, BAKATA_CONSENT_ORDER (order-received path with its key).
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE
  || 'C:/Users/25fel/AppData/Roaming/npm/node_modules/@playwright/cli/node_modules/playwright-core');

const base = new URL(process.env.BAKATA_QA_BASE_URL || 'http://localhost:8080/');
assert(['localhost', '127.0.0.1'].includes(base.hostname), 'Local sandbox only');
const mode = process.env.BAKATA_CONSENT_MODE || 'check';
const label = process.env.BAKATA_CONSENT_LABEL || 'after';
const outDir = process.env.BAKATA_CONSENT_OUT || path.join(tmpdir(), 'bakata-consent-qa');
const productPath = process.env.BAKATA_CONSENT_PRODUCT || '/product/dron-de-prueba/';
const productId = process.env.BAKATA_CONSENT_PRODUCT_ID || '11';
const orderPath = process.env.BAKATA_CONSENT_ORDER || '';
mkdirSync(outDir, { recursive: true });

// BAKATA_CONSENT_VIEWPORTS="768x1024,1920x1080" overrides the sizes (the hero proof uses 768, 1024, 1440 and 1920).
const VIEWPORTS = process.env.BAKATA_CONSENT_VIEWPORTS
  ? process.env.BAKATA_CONSENT_VIEWPORTS.split(',').map((s) => s.split('x').map(Number))
  : [[320, 568], [390, 844], [768, 1024], [1440, 900]];
const PAGES = { home: '/', product: productPath, cart: '/cart/', checkout: '/checkout/', order: orderPath };
const TARGETS = {
  product: ['.single_add_to_cart_button:not(.bk-buy-now,[hidden])', '.single_add_to_cart_button.bk-buy-now'],
  cart: ['.checkout-button, .wc-block-cart__submit-button'],
  checkout: ['#place_order, .wc-block-components-checkout-place-order-button', '.wp-block-woocommerce-checkout-payment-block, .wc_payment_methods'],
};
const COOKIE = (v) => encodeURIComponent(JSON.stringify(v));

const browser = await chromium.launch();
const external = [], aborted = [];
let failures = 0;
const results = [];
function ok(cond, text) { results.push((cond ? 'ok   ' : 'FAIL ') + text); if (!cond) failures++; }

async function context(viewport, extra = {}) {
  const ctx = await browser.newContext({ viewport: { width: viewport[0], height: viewport[1] }, locale: 'es-CO', ...extra });
  // Intercept first: nothing leaves for the Internet, whatever the page asks for.
  await ctx.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (['localhost', '127.0.0.1'].includes(url.hostname) || url.protocol === 'data:' || url.protocol === 'blob:') return route.continue();
    aborted.push(url.hostname); return route.abort();
  });
  ctx.on('requestfinished', (r) => { const u = new URL(r.url()); if (!['localhost', '127.0.0.1'].includes(u.hostname) && !['data:', 'blob:'].includes(u.protocol)) external.push(r.url()); });
  return ctx;
}
async function newPage(ctx, textZoom = false) {
  const page = await ctx.newPage();
  // Text size at 200 % from the very first paint, as a browser setting would (setting it later would itself shift the page).
  if (textZoom) await page.addInitScript(() => { const set = () => { if (document.documentElement) document.documentElement.style.fontSize = '200%'; else requestAnimationFrame(set); }; set(); });
  await page.addInitScript(() => {
    window.__cls = 0; window.__shifts = [];
    new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) { window.__cls += e.value; window.__shifts.push(e.value); } }).observe({ type: 'layout-shift', buffered: true });
  });
  return page;
}
async function seedCart(page) { await page.goto(new URL('/?add-to-cart=' + productId, base).href, { waitUntil: 'load' }); }
async function open(page, name, textZoom = false) {
  assert(PAGES[name], 'no address for ' + name);
  await page.goto(new URL(PAGES[name], base).href, { waitUntil: 'load' });
  await page.waitForSelector('#bakata-consent', { state: 'visible', timeout: 10000 });
  if (TARGETS[name]) await page.waitForSelector(TARGETS[name][0], { state: 'attached', timeout: 15000 });
  await page.waitForTimeout(700);
}
const cookies = async (ctx) => (await ctx.cookies()).filter((c) => c.name === 'bakata_consent');

// ---------------------------------------------------------------- shots
async function shots() {
  for (const vp of VIEWPORTS) {
    const ctx = await context(vp); const page = await newPage(ctx); await seedCart(page);
    for (const name of Object.keys(PAGES)) {
      if (!PAGES[name] || (process.env.BAKATA_CONSENT_ONLY && process.env.BAKATA_CONSENT_ONLY !== name)) continue;
      await open(page, name);
      await page.screenshot({ path: path.join(outDir, `${label}-${name}-${vp[0]}.png`) });
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      await page.waitForTimeout(150);
      await page.screenshot({ path: path.join(outDir, `${label}-${name}-${vp[0]}-bottom.png`) });
    }
    await ctx.close();
  }
}

// ---------------------------------------------------------------- check
const measure = () => {
  const card = document.getElementById('bakata-consent');
  const r = card.getBoundingClientRect();
  const lum = (c) => { const [R, G, B] = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * R + 0.7152 * G + 0.0722 * B; };
  const parse = (s) => { const m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number); return { rgb: p.slice(0, 3), a: p.length > 3 ? p[3] : 1 }; };
  const bg = (el) => { for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a > 0.99) return c.rgb; } return [255, 255, 255]; };
  const contrast = [];
  for (const el of card.querySelectorAll('p, a, button, label, legend')) {
    if (!el.offsetParent && getComputedStyle(el).position !== 'fixed') continue;
    if (!(el.textContent || '').trim()) continue;
    const fg = parse(getComputedStyle(el).color); const b = bg(el);
    const l1 = lum(fg.rgb), l2 = lum(b); const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    contrast.push({ text: el.textContent.trim().slice(0, 28), ratio: Math.round(ratio * 100) / 100 });
  }
  const ids = [...document.querySelectorAll('[id]')].map((e) => e.id); const dupes = ids.filter((id, i) => ids.indexOf(id) !== i);
  const names = [...card.querySelectorAll('button, a, input')].filter((e) => e.offsetParent).map((e) => ({
    tag: e.tagName, name: (e.getAttribute('aria-label') || e.labels?.[0]?.textContent || e.textContent || '').trim(), visible: (e.textContent || '').trim(), h: Math.round(e.getBoundingClientRect().height), w: Math.round(e.getBoundingClientRect().width) }));
  const labelledby = card.getAttribute('aria-labelledby'); const title = labelledby && document.getElementById(labelledby);
  return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height, vh: innerHeight, vw: innerWidth,
    overflowX: document.documentElement.scrollWidth - innerWidth, contrast, dupes, names, region: card.tagName + '|' + (title ? title.textContent.trim() : ''),
    cls: window.__cls, role: card.getAttribute('role'), pos: getComputedStyle(card).position };
};
async function targetCovered(page, selector) {
  return page.evaluate(({ selector }) => {
    const card = document.getElementById('bakata-consent');
    const out = [];
    for (const el of document.querySelectorAll(selector)) {
      if (!el.getClientRects().length) continue;
      for (const block of ['center', 'end']) {
        el.scrollIntoView({ block, inline: 'nearest', behavior: 'instant' });
        const r = el.getBoundingClientRect();
        const x = Math.min(innerWidth - 1, Math.max(0, r.left + Math.min(r.width / 2, 40))), y = Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2));
        const hit = document.elementFromPoint(x, y);
        const cr = card.getBoundingClientRect();
        const free = cr.top - 12; // space above the card; a control taller than that can only be partly clear, but must still take the click
        const overlaps = r.height <= free && !card.hidden && r.bottom > cr.top && r.right > cr.left && r.left < cr.right && r.top < cr.bottom;
        out.push({ block, hit: !!hit && (el === hit || el.contains(hit)), coveredByNotice: !!hit && card.contains(hit), overlaps, inView: r.top >= 0 && r.bottom <= innerHeight });
      }
    }
    return out;
  }, { selector });
}
// WooCommerce gives some cart controls a layout box only after the page scrolls: scroll in fixed steps (bounded) until one has it.
async function scrollUntilLaidOut(page, selector) {
  for (let step = 0; step < 10; step++) {
    if (await page.evaluate((s) => [...document.querySelectorAll(s)].some((e) => e.getClientRects().length), selector)) return;
    await page.mouse.wheel(0, 200);
    await page.waitForTimeout(300);
  }
}
// The page's own shifts (WooCommerce blocks loading) are not ours: compare with the same page once a choice exists.
async function clsWithoutNotice(size, name, textZoom) {
  const ctx = await context(size); await ctx.addCookies([{ name: 'bakata_consent', value: COOKIE({ analytics: false, advertising: false, clarity: false }), url: base.href }]);
  const page = await newPage(ctx, textZoom); await seedCart(page);
  await page.goto(new URL(PAGES[name], base).href, { waitUntil: 'load' });
  if (TARGETS[name]) await page.waitForSelector(TARGETS[name][0], { state: 'attached', timeout: 15000 });
  await page.waitForTimeout(700);
  const cls = await page.evaluate(() => window.__cls); await ctx.close(); return cls;
}
async function check() {
  const zooms = [[1, 'zoom100'], [2, 'zoom200']];
  for (const [factor, zoomName] of zooms) {
    for (const vp of VIEWPORTS) {
      // 200 % on a desktop is half the CSS pixels; on a phone it is the text size at 200 % (a 160 px screen is not a real case).
      const textZoom = factor === 2 && vp[0] < 768;
      const size = factor === 2 && !textZoom ? [Math.round(vp[0] / factor), Math.round(vp[1] / factor)] : vp;
      const ctx = await context(size); const page = await newPage(ctx, textZoom); await seedCart(page);
      for (const name of Object.keys(PAGES)) {
        if (!PAGES[name]) continue;
        const tag = `${name} ${vp[0]}px ${zoomName}${textZoom ? ' (text 200%)' : ''} (${size[0]}x${size[1]})`;
        await open(page, name, textZoom);
        const m = await page.evaluate(measure);
        ok(m.top >= 0 && m.bottom <= m.vh + 0.5 && m.left >= 0 && m.right <= m.vw + 0.5, `${tag}: notice fully inside the first screen (${Math.round(m.top)}..${Math.round(m.bottom)} of ${m.vh})`);
        ok(m.height <= m.vh * 0.72, `${tag}: not a wall (${Math.round(m.height)} of ${m.vh}px)`);
        ok(m.pos === 'fixed', `${tag}: fixed card`);
        if (zoomName === 'zoom100') ok(m.overflowX <= 0, `${tag}: no horizontal overflow (${m.overflowX})`);
        const base0 = await clsWithoutNotice(size, name, textZoom);
        ok(m.cls <= base0 + 1e-9, `${tag}: the notice adds no layout shift (CLS ${m.cls}; same page with no notice ${base0})`);
        ok(m.contrast.length > 3 && m.contrast.every((c) => c.ratio >= 4.5), `${tag}: contrast AA ${JSON.stringify(m.contrast.filter((c) => c.ratio < 4.5))}`);
        ok(m.dupes.length === 0, `${tag}: unique ids ${m.dupes}`);
        for (const sel of TARGETS[name] || []) {
          await scrollUntilLaidOut(page, sel);
          const found = await targetCovered(page, sel);
          ok(found.length > 0, `${tag}: ${sel.split(',')[0]} exists`);
          ok(found.length > 0 && found.every((f) => f.hit && !f.coveredByNotice), `${tag}: ${sel.split(',')[0]} receives the click with the notice open (${JSON.stringify(found.map((f) => [f.block, f.hit, f.overlaps]))})`);
          ok(found.length > 0 && found.every((f) => !f.overlaps), `${tag}: ${sel.split(',')[0]} never sits under the notice`);
        }
        // The whole page is reachable: at the very bottom the last footer content is above the card.
        const bottom = await page.evaluate(() => { window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' }); const c = document.getElementById('bakata-consent').getBoundingClientRect();
          const last = [...document.querySelectorAll('footer a, .bk-footer-bottom a, .bk-footer-bottom small, footer small, main')].map((e) => e.getBoundingClientRect()).filter((r) => r.height).sort((a, b) => b.bottom - a.bottom)[0];
          return { cardTop: c.top, lastBottom: last ? last.bottom : 0, atEnd: Math.abs(innerHeight + scrollY - document.documentElement.scrollHeight) < 2 }; });
        ok(bottom.lastBottom <= bottom.cardTop + 1, `${tag}: last content clears the notice at the page end (${Math.round(bottom.lastBottom)} <= ${Math.round(bottom.cardTop)})`);
        if (zoomName === 'zoom100' && name === 'home') {
          ok(m.names.every((n) => n.name && (n.tag !== 'BUTTON' || n.h >= 44)), `${tag}: names present, buttons >= 44px ${JSON.stringify(m.names)}`);
          const [accept, reject] = [m.names.find((n) => /^Sí, acepto/.test(n.name)), m.names.find((n) => /^No, gracias/.test(n.name))];
          ok(accept && reject && accept.h === reject.h && accept.w === reject.w, `${tag}: accept and reject same size ${JSON.stringify([accept?.w, accept?.h, reject?.w, reject?.h])}`);
          ok(m.region.startsWith('SECTION|¿Nos ayudas a mejorar Bakatá?') && m.role === null, `${tag}: labelled region ${m.region}`);
        }
      }
      await ctx.close();
    }
  }
  // JavaScript off: nothing visible, nothing broken.
  const ctx = await context(VIEWPORTS[1], { javaScriptEnabled: false }); const page = await newPage(ctx);
  await page.goto(new URL('/', base).href, { waitUntil: 'load' });
  const nojs = await page.evaluate(() => { const c = document.getElementById('bakata-consent'); return { exists: !!c, shown: !!c && c.getClientRects().length > 0 }; }).catch(() => null);
  ok(nojs === null || !nojs.shown, `no JavaScript: notice is not shown (${JSON.stringify(nojs)})`);
  await page.screenshot({ path: path.join(outDir, `${label}-nojs-390.png`) });
  await ctx.close();
}

// ---------------------------------------------------------------- keyboard
async function keyboard() {
  const ctx = await context([1440, 900]); const page = await newPage(ctx);
  await page.goto(new URL('/', base).href, { waitUntil: 'load' });
  await page.waitForSelector('#bakata-consent', { state: 'visible' });
  const seen = [];
  for (let i = 0; i < 120; i++) {
    await page.keyboard.press('Tab');
    const d = await page.evaluate(() => { const e = document.activeElement; const c = document.getElementById('bakata-consent'); const cs = getComputedStyle(e);
      return { inCard: !!c && c.contains(e), tag: e.tagName, act: e.getAttribute('data-bakata-consent'), text: (e.textContent || '').trim().slice(0, 30), href: e.getAttribute('href'),
        outline: cs.outlineStyle + ' ' + cs.outlineWidth, fvis: e.matches(':focus-visible') }; });
    seen.push(d);
    if (i > 5 && !d.inCard && seen.slice(-2)[0].inCard) break;
  }
  const inCard = seen.filter((s) => s.inCard);
  ok(inCard.map((s) => s.act || 'link').join(',') === 'all,none,configure,link', 'tab order in the notice: ' + inCard.map((s) => s.act || 'link').join(','));
  ok(inCard.every((s) => s.fvis && !/^none/.test(s.outline) && !s.outline.endsWith(' 0px')), 'visible focus on every control: ' + JSON.stringify(inCard.map((s) => s.outline)));
  ok(!seen[seen.length - 1].inCard, 'focus leaves the notice with Tab (no trap)');
  ok(seen.findIndex((s) => s.inCard) > 3, 'the notice comes after the page content in the tab order');
  // Escape.
  await page.evaluate(() => { window.__marker = 1; });
  await page.focus('[data-bakata-consent=configure]'); await page.keyboard.press('Enter');
  ok(await page.isVisible('[data-bakata-consent-options]'), 'configure opens the choices');
  ok(await page.getAttribute('[data-bakata-consent=configure]', 'aria-expanded') === 'true', 'configure announces it is expanded');
  await page.keyboard.press('Tab'); await page.keyboard.press('Escape');
  ok(!(await page.isVisible('[data-bakata-consent-options]')), 'Escape closes the choices');
  ok(await page.evaluate(() => document.activeElement.getAttribute('data-bakata-consent')) === 'configure', 'focus returns to configure');
  await page.keyboard.press('Escape');
  ok((await page.evaluate(() => window.__marker)) === 1 && (await cookies(ctx)).length === 0 && await page.isVisible('#bakata-consent'), 'Escape never accepts nor rejects nor reloads');
  // Space/Enter on the buttons choose.
  await page.focus('[data-bakata-consent=none]');
  await Promise.all([page.waitForNavigation(), page.keyboard.press('Enter')]);
  ok(decodeURIComponent((await cookies(ctx))[0]?.value || '') === '{"analytics":false,"advertising":false,"clarity":false}', 'Enter on "No, gracias" saves the rejection');
  await page.waitForTimeout(300);
  ok(!(await page.isVisible('#bakata-consent')), 'notice goes away after choosing');
  const foot = await page.evaluate(() => { const b = document.getElementById('bakata-consent-open'); const r = b.getBoundingClientRect(); return { visible: r.height > 0, h: r.height, inFooter: !!b.closest('footer, .bk-store-footer, .site-footer'), text: b.textContent.trim() }; });
  ok(foot.visible && foot.h >= 44 && foot.text === 'Preferencias de privacidad', 'footer link available: ' + JSON.stringify(foot));
  await page.focus('#bakata-consent-open'); await page.keyboard.press('Enter');
  ok(await page.isVisible('#bakata-consent') && await page.isVisible('[data-bakata-consent-options]'), 'footer link reopens the choices');
  await page.keyboard.press('Escape');
  ok(!(await page.isVisible('#bakata-consent')) && await page.evaluate(() => document.activeElement.id) === 'bakata-consent-open', 'Escape closes the reopened notice and returns focus to the footer link');
  ok(decodeURIComponent((await cookies(ctx))[0]?.value || '') === '{"analytics":false,"advertising":false,"clarity":false}', 'Escape kept the earlier choice');
  // Unsaved selections are dropped on either dismissal; the stored cookie is not touched.
  for (const dismissal of ['Cerrar', 'Escape']) {
    const before = (await cookies(ctx))[0]?.value;
    await page.click('#bakata-consent-open'); await page.check('[data-bakata-choice=advertising]');
    if (dismissal === 'Cerrar') await page.click('[data-bakata-consent=close]');
    else await page.keyboard.press('Escape');
    ok(!(await page.isVisible('#bakata-consent')) && (await cookies(ctx))[0]?.value === before, `${dismissal} with an unsaved selection closes and keeps the cookie byte-identical`);
    await page.click('#bakata-consent-open');
    ok(!(await page.isChecked('[data-bakata-choice=advertising]')), `${dismissal}: the abandoned advertising box is unchecked on reopen`);
    await page.keyboard.press('Escape');
  }
  await ctx.close();
  // Reduced motion.
  const rm = await context([390, 844], { reducedMotion: 'reduce' }); const p2 = await newPage(rm);
  await p2.goto(new URL('/', base).href, { waitUntil: 'load' }); await p2.waitForSelector('#bakata-consent', { state: 'visible' });
  const anim = await p2.evaluate(() => { const cs = getComputedStyle(document.getElementById('bakata-consent')); return [cs.animationName, cs.transitionDuration]; });
  ok(anim[0] === 'none', 'reduced motion: no animation ' + JSON.stringify(anim));
  await rm.close();
  const nm = await context([390, 844]); const p3 = await newPage(nm);
  await p3.goto(new URL('/', base).href, { waitUntil: 'load' }); await p3.waitForSelector('#bakata-consent', { state: 'visible' });
  ok((await p3.evaluate(() => getComputedStyle(document.getElementById('bakata-consent')).animationName)) !== 'none', 'normal motion keeps the short fade');
  await nm.close();
}

// ---------------------------------------------------------------- cookies
async function raw(ctx) { return (await cookies(ctx)).map((c) => ({ value: c.value, path: c.path, sameSite: c.sameSite, httpOnly: c.httpOnly, ttlDays: Math.round((c.expires - Date.now() / 1000) / 86400) })); }
async function choose(page, action) { await Promise.all([page.waitForNavigation(), page.click(`[data-bakata-consent=${action}]`)]); await page.waitForLoadState('load'); }
async function cookiesMode() {
  const out = {};
  const fresh = async () => { const ctx = await context([390, 844]); const page = await newPage(ctx); await page.goto(new URL('/', base).href, { waitUntil: 'load' }); await page.waitForSelector('#bakata-consent', { state: 'visible' }); return [ctx, page]; };
  let [ctx, page] = await fresh();
  out.initialChecked = await page.$$eval('[data-bakata-choice]', (els) => els.map((e) => e.checked));
  out.initialCookie = await raw(ctx);
  await choose(page, 'all'); out.accept = await raw(ctx);
  out.acceptAfterReload = { noticeVisible: await page.isVisible('#bakata-consent'), footerLink: await page.isVisible('#bakata-consent-open') };
  // Change later: open from the footer, keep only analytics.
  await page.click('#bakata-consent-open'); await page.waitForSelector('[data-bakata-consent-options]', { state: 'visible' });
  out.changeLaterShows = await page.$$eval('[data-bakata-choice]', (els) => els.map((e) => e.checked));
  await page.uncheck('[data-bakata-choice=advertising]'); await page.uncheck('[data-bakata-choice=clarity]');
  await choose(page, 'save'); out.changeLater = await raw(ctx);
  await ctx.close();
  [ctx, page] = await fresh(); await choose(page, 'none'); out.reject = await raw(ctx);
  out.rejectAfterReload = { noticeVisible: await page.isVisible('#bakata-consent'), footerLink: await page.isVisible('#bakata-consent-open') };
  await ctx.close();
  [ctx, page] = await fresh(); await page.click('[data-bakata-consent=configure]'); await page.waitForSelector('[data-bakata-consent-options]', { state: 'visible' });
  await page.check('[data-bakata-choice=analytics]'); await page.check('[data-bakata-choice=clarity]'); await choose(page, 'save'); out.configure = await raw(ctx);
  await ctx.close();
  writeFileSync(path.join(outDir, `cookies-${label}.json`), JSON.stringify(out, null, 2));
  console.log(JSON.stringify(out, null, 2));
  const expect = (o) => o.length === 1 && o[0].path === '/' && o[0].sameSite === 'Lax' && o[0].ttlDays === 365;
  ok(out.initialChecked.every((c) => c === false) && out.initialCookie.length === 0, 'nothing preselected, no cookie before the choice');
  ok(expect(out.accept) && out.accept[0].value === COOKIE({ analytics: true, advertising: true, clarity: true }), 'accept cookie');
  ok(expect(out.reject) && out.reject[0].value === COOKIE({ analytics: false, advertising: false, clarity: false }), 'reject cookie');
  ok(expect(out.configure) && out.configure[0].value === COOKIE({ analytics: true, advertising: false, clarity: true }), 'configure cookie');
  ok(expect(out.changeLater) && out.changeLater[0].value === COOKIE({ analytics: true, advertising: false, clarity: false }), 'change-later cookie');
  ok(out.changeLaterShows.join() === 'true,true,true', 'change later shows the saved choice');
  ok(!out.acceptAfterReload.noticeVisible && out.acceptAfterReload.footerLink && !out.rejectAfterReload.noticeVisible && out.rejectAfterReload.footerLink, 'after choosing: notice gone, footer link stays');
}

// ---------------------------------------------------------------- axe
async function axeMode() {
  const axePath = process.env.BAKATA_AXE_PATH; assert(axePath, 'BAKATA_AXE_PATH is required');
  const ours = (target) => /bakata-consent/.test(String(target));
  const report = [];
  for (const vp of [[390, 844], [1440, 900]]) {
    for (const state of ['open', 'chosen']) {
      const ctx = await context(vp); const page = await newPage(ctx); await seedCart(page);
      if (state === 'chosen') await ctx.addCookies([{ name: 'bakata_consent', value: COOKIE({ analytics: false, advertising: false, clarity: false }), url: base.href }]);
      for (const name of Object.keys(PAGES)) {
        if (!PAGES[name]) continue;
        if (state === 'open') await open(page, name);
        else { await page.goto(new URL(PAGES[name], base).href, { waitUntil: 'load' }); await page.waitForSelector('#bakata-consent-open', { state: 'visible', timeout: 10000 }); if (TARGETS[name]) await page.waitForSelector(TARGETS[name][0], { state: 'attached', timeout: 15000 }); await page.waitForTimeout(700); }
        await page.addScriptTag({ path: axePath });
        const res = await page.evaluate(() => axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'best-practice'] } }));
        const tag = `${name} ${vp[0]}px ${state}`;
        for (const v of res.violations) for (const n of v.nodes) {
          const mine = ours(n.target);
          report.push(`${mine ? 'OURS ' : 'THEME'} ${tag}: ${v.id} (${v.impact}) ${n.target.join(' ')}`);
          if (mine) ok(false, `${tag}: axe ${v.id} ${n.target.join(' ')}`);
        }
        ok(true, `${tag}: axe ran (${res.violations.length} rules violated, ${res.passes.length} passed)`);
      }
      await ctx.close();
    }
  }
  results.push(...report);
  writeFileSync(path.join(outDir, `axe-${label}-violations.txt`), report.join('\n') + '\n');
}

// ---------------------------------------------------------------- hero
async function heroMode() {
  const privacyPath = process.env.BAKATA_CONSENT_PRIVACY || '/politica-de-privacidad/';
  const sizes = process.env.BAKATA_CONSENT_VIEWPORTS ? VIEWPORTS : [[768, 1024], [1024, 768], [1440, 900], [1920, 1080]];
  const SEL = '.bk-hero__slide:first-child .bk-hero__actions a, .bk-hero__ctrl';
  const probe = () => {
    const card = document.getElementById('bakata-consent').getBoundingClientRect();
    return [...document.querySelectorAll('.bk-hero__slide:first-child .bk-hero__actions a, .bk-hero__ctrl')].map((el) => {
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(Math.min(innerWidth - 1, r.left + r.width / 2), Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2)));
      const inView = r.top >= 0 && r.bottom <= innerHeight && r.width > 0;
      const overlaps = r.right > card.left && r.left < card.right && r.bottom > card.top && r.top < card.bottom;
      return { name: (el.getAttribute('aria-label') || el.textContent).trim().slice(0, 24), inView, overlaps, hit: !!hit && (el === hit || el.contains(hit)), byNotice: !!hit && !!hit.closest('#bakata-consent') };
    });
  };
  for (const vp of sizes) {
    const ctx = await context(vp); const page = await newPage(ctx);
    await page.goto(new URL('/', base).href, { waitUntil: 'load' });
    await page.waitForSelector('#bakata-consent', { state: 'visible', timeout: 10000 });
    await page.waitForSelector('.bk-hero__ctrl', { state: 'attached', timeout: 10000 });
    await page.waitForTimeout(700);
    const tag = `home ${vp[0]}x${vp[1]}`;
    const first = await page.evaluate(probe);
    ok(first.length >= 5, `${tag}: hero buttons and controls found (${first.map((f) => f.name)})`);
    ok(first.filter((f) => f.inView).every((f) => !f.overlaps && f.hit && !f.byNotice), `${tag}: first view, nothing in view sits under the notice ${JSON.stringify(first.filter((f) => f.inView && (f.overlaps || !f.hit)))}`);
    if (vp[0] === 1440) ok(first.every((f) => f.inView), `${tag}: all hero buttons and controls are in the first view ${JSON.stringify(first.filter((f) => !f.inView).map((f) => f.name))}`);
    const n = first.length;
    for (let i = 0; i < n; i++) {
      await page.evaluate(([sel, i]) => document.querySelectorAll(sel)[i].scrollIntoView({ block: 'center', behavior: 'instant' }), [SEL, i]);
      const p = (await page.evaluate(probe))[i];
      ok(p.hit && !p.byNotice && !p.overlaps, `${tag}: "${p.name}" scrolled into view is reachable, not under the notice ${JSON.stringify(p)}`);
    }
    await page.screenshot({ path: path.join(outDir, `${label}-hero-${vp[0]}.png`) });
    // The privacy link opens the seeded local page and does not store a choice.
    await page.evaluate(() => window.scrollTo(0, 0));
    const href = await page.getAttribute('.bakata-consent__link', 'href');
    const url = new URL(href, base);
    assert.equal(url.origin, base.origin, 'privacy link must stay on the local sandbox');
    ok(url.pathname === privacyPath, `${tag}: privacy link href resolves to ${privacyPath} (${href})`);
    await Promise.all([page.waitForURL(url.href), page.click('.bakata-consent__link')]);
    const response = await ctx.request.get(url.href, { maxRedirects: 0 });
    const h1 = await page.locator('h1').first().textContent();
    ok(response.status() === 200 && new URL(page.url()).pathname === privacyPath && /privacidad/i.test(h1), `${tag}: the privacy link opens the page (HTTP ${response.status()}, ${page.url()}, h1 "${(h1 || '').trim()}")`);
    ok((await cookies(ctx)).length === 0, `${tag}: following the link stores no choice`);
    await ctx.close();
  }
}

try {
  if (mode === 'hero') await heroMode();
  else if (mode === 'axe') await axeMode();
  else if (mode === 'shots') await shots();
  else if (mode === 'check') await check();
  else if (mode === 'keyboard') await keyboard();
  else if (mode === 'cookies') await cookiesMode();
  else throw new Error('unknown BAKATA_CONSENT_MODE ' + mode);
} finally {
  await browser.close();
  ok(external.length === 0, `no non-local request was allowed to leave (${external.length}); aborted hosts: ${[...new Set(aborted)].join(', ') || 'none'}`);
  const text = results.join('\n') + `\n${mode} (${label}): ${results.length - failures} ok, ${failures} failed\n`;
  console.log(text);
  writeFileSync(path.join(outDir, `${mode}-${label}.txt`), text);
  if (failures) process.exitCode = 1;
}
