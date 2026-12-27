// Browser proof for the Meta Pixel: what the browser would send to Meta, with Meta answered locally.
// Local sandbox only (scripts/dev_sandbox.py). connect.facebook.net and facebook.com are intercepted and answered here;
// every other non-local request is aborted and reported. No request leaves for Meta.
//
//   BAKATA_QA_BASE_URL=http://localhost:<port>/ BAKATA_META_SCENARIO=<name> node qa/meta-pixel.mjs
//
// Scenarios: variation, variation-ajax, variation-unknown (classic variable product, variation price differs from the parent), badfbc (malformed Meta cookies), blocks (Store API add-to-cart answered locally), nocons (no choice made), reject, buy (consent, product, cart, checkout, COD order, reload, back/forward),
// failed (failed-payment return to the cart, then a pending Mercado Pago order page), paid (the same order once paid),
// paid-again (the paid order page opened once more: nothing), admin (administrator session), empty (no pixel ID configured).
// Env: BAKATA_META_PIXEL (expected id), BAKATA_META_PRODUCT (path), BAKATA_META_PRODUCT_ID, BAKATA_META_PRICE,
// BAKATA_META_ORDER_ID and BAKATA_META_ORDER_KEY (failed, paid), BAKATA_META_ADMIN_USER and BAKATA_META_ADMIN_PASSWORD.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE
  || 'C:/Users/25fel/AppData/Roaming/npm/node_modules/@playwright/cli/node_modules/playwright-core');

const base = new URL(process.env.BAKATA_QA_BASE_URL || 'http://localhost:8080/');
const LOCAL = ['localhost', '127.0.0.1', 'shop.test']; // shop.test is mapped to 127.0.0.1 below, so cookies may carry a domain
assert(LOCAL.includes(base.hostname), 'Local sandbox only');
const scenario = process.env.BAKATA_META_SCENARIO || 'buy';
const pixel = process.env.BAKATA_META_PIXEL || '123456789012345';
const productPath = process.env.BAKATA_META_PRODUCT || '/product/dron-de-prueba/';
const productId = process.env.BAKATA_META_PRODUCT_ID || '10';
const price = Number(process.env.BAKATA_META_PRICE || 99900);
// BAKATA_META_REAL_FBEVENTS: path of a copy of the public https://connect.facebook.net/en_US/fbevents.js downloaded once
// by hand (never committed). It is served through interception; its config request is answered with a minimal stub.
const realPath = process.env.BAKATA_META_REAL_FBEVENTS || '';
const REAL = realPath ? readFileSync(realPath) : null;
const landing = process.env.BAKATA_META_LANDING || ''; // e.g. ?fbclid=IwAR0testclickid&utm_source=facebook
const at = (path) => new URL(path, base).href;

// Stand-in for fbevents.js. Deliberately nosy: it reports the address and referrer it can see, tries to read the
// address of the top page, and would send automatic button/form events unless autoConfig was switched off before init.
const FBEVENTS = `(function(){
  var f=window, cfg={}, pixels=[], auto=true;
  // Emulates what Meta's cookie plugin is documented to do (the real plugin is a separate download we do not fetch):
  // read _fbp/_fbc, create them when missing (_fbc from fbclid in the address) and send them as fbp/fbc.
  function ck(n){try{var m=document.cookie.match(new RegExp('(?:^|; )'+n+'=([^;]*)'));return m?decodeURIComponent(m[1]):null}catch(e){return null}}
  function ensure(){try{
    if(!ck('_fbp'))document.cookie='_fbp=fb.1.'+Date.now()+'.'+Math.floor(Math.random()*1e10)+';path=/;max-age=7776000;SameSite=Lax';
    var m=location.search.match(/[?&]fbclid=([^&]+)/);if(m&&!ck('_fbc'))document.cookie='_fbc=fb.1.'+Date.now()+'.'+m[1]+';path=/;max-age=7776000;SameSite=Lax';
  }catch(e){}}
  function send(id,ev,data,opts){
    ensure();
    var p=new URLSearchParams({id:id,ev:ev,dl:location.href,rl:document.referrer,'if':String(f!==f.top),ac:auto?'on':'off'});
    try{p.set('tl',f.top.location.href)}catch(e){p.set('tl','unreadable')}
    try{p.set('pl',f.parent.location.href)}catch(e){p.set('pl','unreadable')}
    if(data)Object.keys(data).forEach(function(k){p.set('cd['+k+']',JSON.stringify(data[k]))});
    if(opts&&opts.eventID)p.set('eid',opts.eventID);
    var fbp=ck('_fbp'),fbc=ck('_fbc');if(fbp)p.set('fbp',fbp);if(fbc)p.set('fbc',fbc);
    p.set('ts',String(Date.now()));
    new Image().src='https://www.facebook.com/tr/?'+p;
  }
  function run(a){
    var cmd=a[0];
    if(cmd==='set'&&a[1]==='autoConfig'){cfg[a[3]]=a[2];return}
    if(cmd==='init'){pixels.push(a[1]);auto=cfg[a[1]]!==false;
      if(auto){document.addEventListener('click',function(e){if(e.target.closest&&e.target.closest('button,a'))send(a[1],'SubscribedButtonClick')},true)}return}
    if(cmd==='track'&&pixels.length)pixels.forEach(function(id){send(id,a[1],a[2],a[3])});
  }
  var queued=(f.fbq&&f.fbq.queue)||[];
  f.fbq=function(){run([].slice.call(arguments))};f.fbq.loaded=true;f.fbq.version='stub';
  queued.forEach(function(a){run([].slice.call(a))});
})();`;
const GIF = Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64');

const requests = [];
const spied = new Map();
const leaks = [];
let step = 'start';
const browser = await chromium.launch({ args: ['--host-resolver-rules=MAP shop.test 127.0.0.1'] });
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: 'es-CO' });
// Every read of the referrer, parent, cookies or storage inside any frame is counted (what the real script tries).
await context.addInitScript(() => {
  const note = (what) => console.debug('__spy ' + what + ' @ ' + location.href);
  try { const d = Object.getOwnPropertyDescriptor(Document.prototype, 'referrer'); Object.defineProperty(Document.prototype, 'referrer', { configurable: true, get() { note('document.referrer'); return d.get.call(this); } }); } catch (e) {}
  try { const d = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie'); Object.defineProperty(Document.prototype, 'cookie', { configurable: true, get() { note('document.cookie get'); return d.get.call(this); }, set(v) { note('document.cookie set'); return d.set.call(this, v); } }); } catch (e) {}
  try { const d = Object.getOwnPropertyDescriptor(Window.prototype, 'localStorage') || Object.getOwnPropertyDescriptor(window, 'localStorage'); if (d && d.get) Object.defineProperty(window, 'localStorage', { configurable: true, get() { note('localStorage'); return d.get.call(this); } }); } catch (e) {}
  try { const d = Object.getOwnPropertyDescriptor(window, 'parent'); let own = d; if (!own || own.configurable) Object.defineProperty(window, 'parent', { configurable: true, get() { note('window.parent'); return d && d.get ? d.get.call(this) : window.top === window ? window : (d ? d.value : undefined); } }); } catch (e) {}
});
context.on('console', (m) => { if (m.text().startsWith('__spy ')) spied.set(m.text(), (spied.get(m.text()) || 0) + 1); });
await context.route('**/*', (route) => {
  const url = new URL(route.request().url());
  if (LOCAL.includes(url.hostname)) return route.continue();
  leaks.push({ step, url: url.href });
  return route.abort();
});
await context.route(/^https:\/\/connect\.facebook\.net\//, (route) => {
  const request = route.request(), url = new URL(request.url());
  requests.push({ step, kind: 'script', method: request.method(), url: request.url(), frame: request.frame().url() });
  if (!REAL) return route.fulfill({ status: 200, contentType: 'application/javascript', body: FBEVENTS });
  if (url.pathname === '/en_US/fbevents.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: REAL });
  const config = url.pathname.match(/^\/signals\/config\/([A-Za-z0-9_-]+)$/);
  if (config) return route.fulfill({ status: 200, contentType: 'application/javascript', body: `(function(){var f=window.fbq;if(f&&f.instance&&f.instance.configLoaded)f.instance.configLoaded(${JSON.stringify(config[1])});})();` });
  return route.fulfill({ status: 200, contentType: 'application/javascript', body: '' });
});
await context.route(/^https:\/\/([a-z0-9-]+\.)?facebook\.com\//, (route) => {
  const request = route.request();
  requests.push({ step, kind: 'beacon', method: request.method(), url: request.url(), postData: request.postData(), frame: request.frame().url(),
    referer: request.headers().referer || null });
  return route.fulfill({ status: 200, contentType: 'image/gif', body: GIF });
});
const page = await context.newPage();
const navigations = [];
page.on('request', (r) => { if (r.isNavigationRequest() && r.frame() === page.mainFrame()) navigations.push(`[${step}] ${r.method()} ${r.url()}  Referer: ${r.headers().referer || '(none)'}`); });
const consentCookie = (value) => ({ name: 'bakata_consent', value: encodeURIComponent(JSON.stringify(value)), url: base.href });
const settle = (ms = 1200) => page.waitForTimeout(ms);
async function visit(name, path) { step = name; await page.goto(at(path), { waitUntil: 'load' }); await settle(); }
async function accept() { step = 'accept advertising'; await Promise.all([page.waitForNavigation(), page.click('[data-bakata-consent=all]')]); await settle(); }

const PII = { email: 'comprador.prueba@example.test', first: 'Rosalba', last: 'Quintero', phone: '3105550142', address: 'Calle 123 # 45-67 Apto 801', city: 'Bogota', postcode: '110111' };

async function fillAndPlace() {
  step = 'checkout fill';
  // A signed-in customer with a saved address (the administrator, on a second run) sees the address card instead.
  if (await page.locator('#billing-first_name').isVisible()) await fillAddress();
  await page.check('#radio-control-wc-payment-method-options-cod');
  await settle(1500);
  step = 'place order (cash on delivery)';
  await Promise.all([page.waitForURL(/order-received/, { timeout: 60000 }), page.click('.wc-block-components-checkout-place-order-button')]);
  await settle(2000);
}

async function fillAddress() {
  await page.fill('#email', PII.email);
  await page.fill('#billing-first_name', PII.first);
  await page.fill('#billing-last_name', PII.last);
  await page.fill('#billing-address_1', PII.address);
  await page.fill('#billing-city', PII.city);
  await page.selectOption('#billing-state', { index: 1 });
  await page.fill('#billing-postcode', PII.postcode);
  await page.fill('#billing-phone', PII.phone);
}

async function shopping() {
  await visit('product page', productPath);
  step = 'add to cart (product form)';
  await Promise.all([page.waitForNavigation(), page.click('.single_add_to_cart_button')]);
  await settle();
  await visit('cart page', '/cart/');
  await visit('checkout page', '/checkout/');
  await page.waitForSelector('#radio-control-wc-payment-method-options-cod', { state: 'attached', timeout: 30000 });
  await settle(1500);
}

let orderUrl = '';
switch (scenario) {
  case 'nocons':
  case 'reject':
    await visit('home', '/');
    if (scenario === 'reject') { step = 'reject'; await Promise.all([page.waitForNavigation(), page.click('[data-bakata-consent=none]')]); await settle(); }
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    step = 'reload order page'; await page.reload(); await settle();
    break;
  case 'buy':
    await visit('home', '/' + landing);
    await accept();
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    step = 'reload order page'; await page.reload(); await settle(2000);
    step = 'back'; await page.goBack(); await settle(1500);
    step = 'forward'; await page.goForward(); await settle(1500);
    step = 'second reload'; await page.reload(); await settle(1500);
    step = 'link to shop'; await Promise.all([page.waitForNavigation(), page.evaluate(() => document.querySelector('a[href*="/shop"]').click())]); await settle();
    break;
  case 'failed':
  case 'paid':
  case 'paid-again': {
    const id = process.env.BAKATA_META_ORDER_ID, key = process.env.BAKATA_META_ORDER_KEY;
    assert(id && key, 'BAKATA_META_ORDER_ID and BAKATA_META_ORDER_KEY');
    await context.addCookies([consentCookie({ analytics: true, advertising: true, clarity: true })]);
    if (scenario === 'failed') {
      await visit('failed payment return to cart (WooCommerce cancel)', `/cart/?cancel_order=true&order=${key}&order_id=${id}&redirect&_wpnonce=a1b2c3d4e5`);
      await visit('failed payment return to cart (Mercado Pago names)', `/cart/?collection_status=null&payment_id=null&status=null&external_reference=${id}&preference_id=1-abc&merchant_order_id=null`);
      step = 'link to shop from the cart'; await Promise.all([page.waitForNavigation(), page.evaluate(() => document.querySelector('a[href*="/shop"]').click())]); await settle();
    }
    orderUrl = at(`/checkout/order-received/${id}/?key=${key}&collection_status=approved&payment_id=998877&status=approved&external_reference=${id}&preference_id=1-abc`);
    step = scenario !== 'failed' ? 'order page of the paid Mercado Pago order' : 'order page while the Mercado Pago order is pending';
    await page.goto(orderUrl); await settle(2000);
    step = 'reload order page'; await page.reload(); await settle(1500);
    break;
  }
  case 'variation':
  case 'variation-ajax':
  case 'variation-unknown': {
    // Classic variable product: the selected variation (80000) differs from the parent price (50000); quantity 2.
    // variation-ajax needs the sandbox filter woocommerce_ajax_variation_threshold = 1 (variations load through AJAX);
    // variation-unknown forgets the price the page learned, so there is nothing right to send.
    await context.addCookies([consentCookie({ analytics: true, advertising: true, clarity: true })]);
    await visit('variable product page', process.env.BAKATA_META_VARIABLE || '/product/camiseta-variable/');
    const embedded = await page.evaluate(() => { const v = document.querySelector('form.variations_form')?.getAttribute('data-product_variations'); return v !== null && v !== 'false' && v !== ''; });
    console.log(`variations embedded in the form: ${embedded}`);
    assert.equal(embedded, scenario === 'variation' || scenario === 'variation-unknown', 'sandbox mode matches the scenario');
    step = 'select the 80000 variation, quantity 2, add to cart';
    await page.selectOption('select[name="attribute_color"]', 'Azul');
    await page.waitForFunction(() => Number(document.querySelector('input[name="variation_id"]')?.value) > 0);
    await settle(800);
    await page.fill('input[name="quantity"]', '2');
    await settle(300);
    if (scenario === 'variation-unknown') await page.evaluate(() => { const f = document.querySelector('form.variations_form'); f.removeAttribute('data-product_variations'); f.__bakataVariation = null; });
    await Promise.all([page.waitForNavigation(), page.click('.single_add_to_cart_button')]);
    await settle(2000);
    break;
  }
  case 'badfbc':
    // A malformed percent escape in a Meta cookie is missing attribution, not a reason to lose the conversion.
    await visit('home', '/');
    await accept();
    await context.addCookies([{ name: '_fbc', value: '%E0%A4%A', url: base.href }]);
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    step = 'reload order page'; await page.reload(); await settle(1500);
    break;
  case 'blocks': {
    // Store API add-to-cart (checkout blocks and block buttons): the Store API is answered here with a cart, the real
    // page code reads it. Covers the single route and the batch route.
    await context.addCookies([consentCookie({ analytics: true, advertising: true, clarity: true })]);
    const cartBody = { items: [{ id: Number(productId), quantity: 2, prices: { price: String(price), currency_minor_unit: 0 } }] };
    await page.route(/wc\/store\/v1\/cart\/add-item/, (route) => route.fulfill({ status: 201, contentType: 'application/json', body: JSON.stringify(cartBody) }));
    await page.route(/wc\/store\/v1\/batch/, (route) => route.fulfill({ status: 207, contentType: 'application/json', body: JSON.stringify({ responses: [{ status: 200, body: cartBody }] }) }));
    await visit('product page', productPath);
    step = 'Store API add-item, quantity 2';
    await page.evaluate((id) => fetch('/wp-json/wc/store/v1/cart/add-item', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, quantity: 2 }) }), Number(productId));
    await settle(2200);
    step = 'Store API batch add-item, quantity 2';
    await page.evaluate((id) => fetch('/wp-json/wc/store/v1/batch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ requests: [{ path: '/wc/store/v1/cart/add-item', method: 'POST', body: { id, quantity: 2 } }] }) }), Number(productId));
    await settle(2200);
    break;
  }
  case 'late': {
    // The buyer has not answered the notice when the order page renders; answers on that page, seconds later.
    await visit('home', '/');
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    await accept();
    step = 'reload order page'; await page.reload(); await settle(1500);
    break;
  }
  case 'blockedframe': {
    // Consent given, but the browser blocks the frame while the order page renders; then it works again.
    await context.addCookies([consentCookie({ analytics: true, advertising: true, clarity: true })]);
    await visit('home', '/');
    await page.route(/bakata_meta_frame/, (route) => { requests.push({ step, kind: 'blocked-frame', url: route.request().url() }); return route.abort(); });
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    await page.unroute(/bakata_meta_frame/);
    step = 'reload order page with the frame reachable again'; await page.reload(); await settle(2000);
    break;
  }
  case 'admin': {
    step = 'admin login';
    await page.goto(at('/wp-login.php')); await page.fill('#user_login', process.env.BAKATA_META_ADMIN_USER);
    await page.fill('#user_pass', process.env.BAKATA_META_ADMIN_PASSWORD);
    await Promise.all([page.waitForNavigation(), page.click('#wp-submit')]);
    await context.addCookies([consentCookie({ analytics: true, advertising: true, clarity: true })]);
    await visit('home', '/');
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    step = 'reload order page'; await page.reload(); await settle();
    break;
  }
  case 'empty': {
    await context.addCookies([consentCookie({ analytics: true, advertising: true, clarity: true })]);
    await visit('home', '/');
    await shopping();
    await fillAndPlace(); orderUrl = page.url();
    step = 'frame address'; const frame = await page.goto(at('/?bakata_meta_frame=1')); await settle();
    console.log('frame address with no pixel id: HTTP ' + frame.status());
    break;
  }
  default: throw new Error('unknown scenario ' + scenario);
}
const html = await page.content();
const fbCookies = (await context.cookies()).filter((c) => /^_fb/.test(c.name)).map((c) => `${c.name}=${c.value}`);
await browser.close();

// ---- report -------------------------------------------------------------------------------------------------------
const P = (b) => { const u = new URL(b.url); if (b.postData) for (const [k, v] of new URLSearchParams(b.postData)) u.searchParams.append(k, v); return u; };
const beacons = requests.filter((r) => r.kind === 'beacon');
const scripts = requests.filter((r) => r.kind === 'script');
console.log(`\n=== scenario: ${scenario} ===`);
console.log('order page address visited by the browser: ' + (orderUrl || '(none)'));
console.log(`requests answered locally in place of Meta: ${scripts.length} script, ${beacons.length} beacon; other non-local requests aborted: ${leaks.length}`);
for (const s of scripts) console.log(`[${s.step}] SCRIPT ${s.method} ${s.url}  (frame ${s.frame})`);
for (const b of beacons) {
  const u = P(b);
  console.log(`[${b.step}] ${b.method} ${b.url}`);
  console.log(`    sent from frame: ${b.frame}   Referer header: ${b.referer}`);
  console.log(`    ev=${u.searchParams.get('ev')} dl=${u.searchParams.get('dl')} rl=${JSON.stringify(u.searchParams.get('rl'))} tl=${u.searchParams.get('tl')} pl=${u.searchParams.get('pl')} if=${u.searchParams.get('if')} ac=${u.searchParams.get('ac')} eid=${u.searchParams.get('eid')}`);
  console.log(`    endpoint=${u.origin}${u.pathname} fbp=${u.searchParams.get('fbp')} fbc=${u.searchParams.get('fbc')} fbclid-in-dl=${/fbclid=/.test(u.searchParams.get('dl') || '')} advanced-matching(ud[...])=${[...u.searchParams.keys()].some((k) => k.startsWith('ud['))} params=${[...u.searchParams.keys()].join(',')}`);
  const cd = [...u.searchParams].filter(([k]) => k.startsWith('cd[')).map(([k, v]) => `${k.slice(3, -1)}=${v}`).join(' ');
  if (cd) console.log('    ' + cd);
}
console.log('first-party Meta cookies in the browser at the end: ' + (fbCookies.join(' ; ') || '(none)'));
console.log('reads attempted inside frames (referrer, parent, cookies, storage):');
for (const [k, n] of spied) console.log(`    ${n}x ${k.slice(6)}`);
console.log('page navigations of the browser and the Referer each carried:');
for (const n of navigations) console.log('    ' + n);
for (const l of leaks) console.log(`[${l.step}] ABORTED non-local ${l.url}`);

const events = beacons.filter((b) => /^\/tr\/?$/.test(P(b).pathname)).map((b) => P(b).searchParams.get('ev'));
const failures = [];
const expect = (ok, label) => { if (!ok) failures.push(label); };
expect(leaks.every((l) => !/facebook|fbcdn|instagram|meta\.com/.test(l.url)), 'no request to any Meta host other than the two answered locally');
// Nothing identifying in any Meta request, in any parameter.
const forbidden = [PII.email, encodeURIComponent(PII.email), PII.first, PII.last, PII.phone, 'Calle', 'order-received', 'wc_order', 'key=', 'cancel_order', 'payment_id', 'external_reference', 'preference', '_wpnonce', '/cart', '/checkout', 'orderid'];
const orderId = process.env.BAKATA_META_ORDER_ID || (orderUrl.match(/order-received\/(\d+)/) || [])[1] || '';
const orderKey = process.env.BAKATA_META_ORDER_KEY || new URL(orderUrl || base.href).searchParams.get('key') || '';
for (const b of beacons) {
  const raw = decodeURIComponent(b.url.replace(/\+/g, ' '));
  for (const needle of forbidden.concat(orderKey ? [orderKey] : [])) expect(!raw.includes(needle), `Meta request never contains "${needle}" (${P(b).searchParams.get('ev')})`);
  const u = P(b);
  if (orderId) { const idPattern = new RegExp(`(^|[^0-9])${orderId}([^0-9]|$)`); expect(![...u.searchParams].filter(([k]) => ['dl', 'rl', 'tl', 'pl', 'eid'].includes(k)).some(([, v]) => idPattern.test(v)), 'order number not in address, referrer or event id'); }
  if (!REAL) expect(u.searchParams.get('ac') === 'off', 'autoConfig off before init');
  expect(!['SubscribedButtonClick', 'Microdata', 'FormSubmit'].includes(u.searchParams.get('ev')), 'no automatic events');
  expect(![...u.searchParams.keys()].some((k) => k.startsWith('ud[')), 'no advanced matching data');
  expect(b.referer === null || !/[?&]key=|order-received|cart|checkout/.test(b.referer), 'no sensitive Referer header');
}
const withParams = (ev) => beacons.filter((b) => P(b).searchParams.get('ev') === ev).map((b) => Object.fromEntries([...P(b).searchParams]));
const unq = (v) => (typeof v === 'string' ? v.replace(/^"|"$/g, '') : v);
const cdOf = (p) => ({ ids: p['cd[content_ids]'], type: unq(p['cd[content_type]']), value: p['cd[value]'], cur: unq(p['cd[currency]']), n: p['cd[num_items]'] });
const wantContent = (p, n) => { const c = cdOf(p); return c.ids === JSON.stringify([productId]) && c.type === 'product' && c.value === String(price * (n === 0 ? 1 : 1)) && c.cur === 'COP'; };
switch (scenario) {
  case 'nocons': case 'reject': case 'admin': case 'empty': case 'paid-again':
    expect(requests.length === 0, 'nothing reaches or is requested from Meta'); break;
  case 'buy': {
    expect(events.join(',') === 'PageView,PageView,ViewContent,PageView,ViewContent,AddToCart,InitiateCheckout,Purchase,PageView', 'exact event sequence: ' + events.join(','));
    const [vc] = withParams('ViewContent'), [atc] = withParams('AddToCart'), [ic] = withParams('InitiateCheckout'), purchases = withParams('Purchase');
    expect(vc && wantContent(vc) && vc['cd[num_items]'] === undefined, 'ViewContent parameters');
    expect(atc && wantContent(atc) && atc['cd[num_items]'] === undefined, 'AddToCart parameters');
    expect(ic && wantContent(ic) && ic['cd[num_items]'] === '1' && /^[a-f0-9]{32}$/.test(ic.eid || ''), 'InitiateCheckout parameters and event id');
    expect(purchases.length === 1 && wantContent(purchases[0]) && purchases[0]['cd[num_items]'] === '1' && /^[a-f0-9]{32}$/.test(purchases[0].eid || ''), 'exactly one Purchase with event id');
    if (landing && !REAL) {
      const fbc = fbCookies.find((c) => c.startsWith('_fbc=')), fbp = fbCookies.find((c) => c.startsWith('_fbp='));
      expect(Boolean(fbc) && Boolean(fbp), 'the pixel wrote _fbp and _fbc on the landing page');
      for (const ev of ['InitiateCheckout', 'Purchase']) for (const p of withParams(ev)) {
        expect(fbc && p.fbc === decodeURIComponent(fbc.slice(5)), `${ev} carries the page's _fbc (${p.fbc})`);
        expect(fbp && p.fbp === decodeURIComponent(fbp.slice(5)), `${ev} carries the page's _fbp (${p.fbp})`);
      }
    }
    for (const ev of ['InitiateCheckout', 'Purchase']) for (const p of withParams(ev)) {
      expect(p.dl === at('/?bakata_meta_frame=1') && p.rl === '' && (REAL || (p.tl === 'unreadable' && p.pl === 'unreadable')) && p.if === 'true', `${ev} comes from the clean frame address with no referrer and no view of the page around it`);
    }
    break;
  }
  case 'variation': case 'variation-ajax': {
    const [add] = withParams('AddToCart');
    expect(events.filter((e) => e === 'AddToCart').length === 1 && add, 'one AddToCart: ' + events.join(','));
    expect(add && cdOf(add).ids === JSON.stringify([productId]) && cdOf(add).value === '160000' && cdOf(add).cur === 'COP', 'AddToCart = selected variation price x quantity, parent id: ' + (add && JSON.stringify(cdOf(add))));
    break;
  }
  case 'variation-unknown':
    expect(!events.includes('AddToCart'), 'unknown variation price: no AddToCart rather than a wrong value: ' + events.join(','));
    break;
  case 'badfbc': {
    expect(events.filter((e) => e === 'Purchase').length === 1 && events.includes('InitiateCheckout'), 'one Purchase and the InitiateCheckout despite the malformed cookies: ' + events.join(','));
    for (const p of [...withParams('Purchase'), ...withParams('InitiateCheckout')]) expect(p.fbc === undefined, 'no fbc sent from the malformed cookie');
    break;
  }
  case 'blocks': {
    const adds = withParams('AddToCart');
    expect(events.join(',') === 'PageView,ViewContent,AddToCart,AddToCart', 'blocks event sequence: ' + events.join(','));
    expect(adds.length === 2 && adds.every((p) => cdOf(p).ids === JSON.stringify([productId]) && cdOf(p).value === String(price * 2) && cdOf(p).cur === 'COP' && cdOf(p).type === 'product'), 'AddToCart value is price x quantity for both Store API routes');
    break;
  }
  case 'late': {
    const purchases = withParams('Purchase');
    expect(events.join(',') === 'Purchase' && purchases.length === 1, 'consent given on the order page: one Purchase, none on reload: ' + events.join(','));
    break;
  }
  case 'blockedframe':
    console.log('blocked frame requests: ' + requests.filter((r) => r.kind === 'blocked-frame').length);
    expect(!events.includes('InitiateCheckout') && !events.includes('Purchase'), 'documented loss: with the frame blocked at render the server mark is spent and no conversion is sent later: ' + events.join(','));
    break;
  case 'failed':
    expect(!events.includes('Purchase') && !events.includes('InitiateCheckout'), 'failed return and pending order: no conversion events');
    expect(events.every((e) => e === 'PageView'), 'only PageView on the shop link: ' + events.join(','));
    break;
  case 'paid':
  case 'paid-again': {
    const purchases = withParams('Purchase');
    expect(events.join(',') === 'Purchase' && purchases.length === 1 && wantContent(purchases[0]) && /^[a-f0-9]{32}$/.test(purchases[0].eid || ''), 'exactly one Purchase for the paid Mercado Pago order: ' + events.join(','));
    break;
  }
}
if (['nocons', 'reject', 'admin', 'empty'].includes(scenario)) expect(!/fbevents|fbq\(|bakata-meta-frame/.test(html), 'no pixel code in the final page');
if (failures.length) { console.log('\nFAILED:\n - ' + failures.join('\n - ')); process.exit(1); }
console.log(`\nOK ${scenario}${REAL ? ' (real fbevents)' : ''}: events [${events.join(', ')}]`);
