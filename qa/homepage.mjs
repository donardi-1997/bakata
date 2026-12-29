import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { chromium, webkit } from 'playwright';

const require = createRequire(import.meta.url);
const base = new URL(process.env.BAKATA_QA_BASE_URL || process.env.BAKATA_QA_URL || 'http://localhost:8080/');
const mode = process.argv[2] ?? 'populated';
assert(['empty', 'populated'].includes(mode));
assert.equal(process.env.BAKATA_CI_FIXTURES, '1', 'Use only disposable local QA data');
const engine = process.env.BAKATA_QA_BROWSER ?? 'chromium';
assert(['chromium', 'webkit'].includes(engine), 'Unsupported QA browser');
const layoutOnly = process.env.BAKATA_QA_LAYOUT_ONLY ?? '0';
assert(['0', '1'].includes(layoutOnly), 'Invalid layout-only setting');
const scope = layoutOnly === '1' ? 'layout' : 'full';
const reportDir = new URL(engine === 'chromium' && scope === 'full'
  ? './reports/' : `./reports/${engine}-${scope}/`, import.meta.url);
await mkdir(reportDir, { recursive: true });
const output = (name) => fileURLToPath(new URL(name, reportDir));
const browser = await {chromium, webkit}[engine].launch({ headless: true });
const widths = mode === 'empty' ? [375, 1440] : [320, 375, 576, 768, 1024, 1440, 1920];
const results = [];
const failures = [];
const tags = ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa'];

async function openHome(page) {
  const response = await page.goto(base.href, { waitUntil: 'load' });
  assert(response?.ok(), 'Homepage request failed');
  await page.evaluate(() => document.fonts.ready);
}
async function visible(locator, message) {
  await locator.waitFor({ state: 'visible', timeout: 10000 });
  assert(await locator.isVisible(), message);
}
async function checkOpenHeaderTargets(page) {
  const search = page.locator('.bk-header-search');
  const actions = page.locator('.bk-header-actions');
  const order = await page.evaluate(() => {
    const box = selector => document.querySelector(selector).getBoundingClientRect();
    return {navBottom: box('.bk-header-mobile-nav').bottom, searchTop: box('.bk-header-search').top,
      searchBottom: box('.bk-header-search').bottom, actionsTop: box('.bk-header-actions').top};
  });
  assert(order.searchTop >= order.navBottom && order.actionsTop >= order.searchBottom,
    'Open header overlaps or visual order differs from DOM: ' + JSON.stringify(order));
  const controls = page.locator('.bk-header-search input[type="search"], .bk-header-search button[type="submit"], .bk-header-actions a');
  assert.equal(await search.locator('input[type="search"]').count(), 1);
  assert.equal(await search.locator('button[type="submit"]').count(), 1);
  assert(await actions.locator('a').count() > 0, 'Header actions missing');
  for (const control of await controls.all()) {
    await control.scrollIntoViewIfNeeded();
    const result = await control.evaluate(el => {
      const r = el.getBoundingClientRect();
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {width:r.width, height:r.height, hit:top === el || el.contains(top)};
    });
    assert(result.width >= 44 && result.height >= 44 && result.hit,
      'Header control too small or covered: ' + JSON.stringify(result));
  }
}
async function localContext(width) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce', locale: 'es-CO' });
  // The QA browser cannot make requests to suppliers, payment systems, or CDNs.
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    return url.origin === base.origin ? route.continue() : route.abort();
  });
  return context;
}

async function checkLayout(width) {
  const context = await localContext(width);
  const page = await context.newPage();
  const errors = [];
  const localFailures = [];
  page.on('pageerror', error => errors.push(String(error)));
  page.on('response', response => {
    if (new URL(response.url()).origin === base.origin && response.status() >= 400)
      localFailures.push(response.status() + ' ' + new URL(response.url()).pathname);
  });
  try {
    await openHome(page);
    for (const selector of ['.bk-store-header','.bk-hero','.bk-trust','.bk-categories','.bk-featured','.bk-store-footer']) {
      await visible(page.locator(selector), selector);
    }
    assert.equal(await page.locator('main h1').count(), 1, 'One main H1 required');
    assert.equal(await page.locator('main h1').innerText(), 'Pequeños cambios. Grandes días.');
    // The hero is a product carousel; product discovery lives in the header search.
    assert.equal(await page.locator('.bk-hero__search').count(), 0, 'Hero must not duplicate the header search');
    const headerSearch = page.locator('.bk-header-search');
    assert.equal(await headerSearch.count(), 1, 'Homepage product search');
    assert.equal(new URL(await headerSearch.getAttribute('action'), base).origin, base.origin);
    assert.equal(await headerSearch.locator('input[name=post_type]').inputValue(), 'product');
    for (const control of await headerSearch.locator('input[type=search], button[type=submit]').all()) {
      await visible(control, 'Header search control');
      const bounds = await control.boundingBox();
      assert(bounds && bounds.width >= 44 && bounds.height >= 44, 'Header search target too small');
    }
    assert.equal(await page.locator('.bk-hero__track').evaluate(el => getComputedStyle(el).columnGap), '2px', 'Hero slides keep a 2 px gap so a neighbour never shows at fractional zoom');
    const slides = page.locator('.bk-hero__slide');
    assert.equal(await slides.count(), 3, 'Hero carousel keeps three slides');
    for (const slide of await slides.all()) {
      assert.equal(await slide.locator('h2').count(), 1, 'Each slide has exactly one h2 title');
      assert((await slide.locator('h2').innerText()).trim().length > 0, 'Slide title must not be empty');
    }
    const heroControls = page.locator('.bk-hero__controls button');
    await heroControls.first().waitFor();
    const heroFrame = await page.locator('.bk-hero__frame').boundingBox();
    for (const control of await heroControls.all()) {
      const box = await control.boundingBox();
      assert(box && box.width >= 44 && box.height >= 44, 'Hero control is smaller than 44x44');
      assert(box.x >= heroFrame.x - 1 && box.x + box.width <= heroFrame.x + heroFrame.width + 1, 'Hero control is clipped by the frame');
    }
    // Autoplay and its pause button follow the visitor's motion preference, also when it changes with the page open.
    const pause = page.locator('.bk-hero__controls').getByRole('button', {name: 'Pausar', exact: true});
    const playing = page.locator('.bk-hero__frame.is-playing');
    assert.equal(await heroControls.count(), 5, 'Reduced motion leaves three dots, previous and next');
    assert.equal(await playing.count(), 0, 'Reduced motion must not autoplay');
    await page.emulateMedia({reducedMotion: 'no-preference'});
    await pause.waitFor();
    assert.equal(await playing.count(), 1, 'The carousel plays while motion is accepted');
    const pauseBox = await pause.boundingBox();
    assert(pauseBox && pauseBox.width >= 44 && pauseBox.height >= 44, 'Pause control is smaller than 44x44');
    await pause.focus();
    await page.emulateMedia({reducedMotion: 'reduce'});
    await pause.waitFor({state: 'detached'});
    assert.equal(await playing.count(), 0, 'Autoplay must stop when reduced motion is turned on');
    assert(await page.evaluate(() => document.activeElement.matches('.bk-hero__controls button')), 'Removing the pause button must not strand focus');
    const stolen = await page.evaluate(() => [...document.querySelectorAll('.bk-hero__slide:not([inert]) .bk-hero__actions a')].filter(link => {
      link.scrollIntoView({block: 'center'});
      const r = link.getBoundingClientRect();
      return r.width && [[.5, .5], [.06, .5], [.94, .5], [.5, .1], [.5, .9]].some(([x, y]) => !link.contains(document.elementFromPoint(r.left + r.width * x, r.top + r.height * y)));
    }).map(link => link.textContent.trim()));
    assert.deepEqual(stolen, [], 'Hero controls must not cover the slide actions');
    for (const image of await page.locator('.bk-hero__media img').all()) {
      assert((await image.getAttribute('alt') ?? '').trim().length > 0, 'Every slide picture needs its text alternative');
    }
    const clipped = await page.evaluate(() => {
      const root = document.documentElement;
      root.style.fontSize = '200%';
      const frame = document.querySelector('.bk-hero__frame').getBoundingClientRect();
      const out = [...document.querySelectorAll('.bk-hero__slide:not([inert]) .bk-hero__content > *')].filter(node => {
        const range = document.createRange();
        range.selectNodeContents(node);
        return [...range.getClientRects()].some(r => r.width && (r.left < frame.left - 1 || r.right > frame.right + 1));
      }).map(node => node.className);
      root.style.fontSize = '';
      return out;
    });
    assert.deepEqual(clipped, [], 'Hero copy must wrap inside the frame with 200% text');
    await page.locator('.bk-hero__cta').focus();
    await page.keyboard.press('ArrowRight');
    assert(await page.evaluate(() => { const f = document.activeElement; return f !== document.body && !f.closest('[inert]'); }), 'Arrow keys on a slide CTA must not strand focus');
    await openHome(page); // The checks below count Tab stops from the top of the page.
    const categoryCards = page.locator('.bk-category-grid a');
    assert(await categoryCards.count() <= 9, 'Homepage category limit exceeded');
    for (const href of await categoryCards.evaluateAll(links => links.map(link => link.href))) {
      assert.equal(new URL(href).origin, base.origin, 'Category link must be local');
    }
    if (await categoryCards.count()) {
      assert(await page.locator('.bk-category-nav a').count() > 0, 'Desktop category navigation missing');
      assert.equal(await page.locator('.bk-category-nav').isVisible(), width >= 1024);
      if (width >= 1024) {
        const mega = page.locator('.bk-mega');
        const trigger = mega.locator('summary');
        await trigger.focus();
        await page.keyboard.press('Enter');
        await visible(mega.locator('.bk-mega-panel'), 'Mega menu keyboard disclosure');
        assert(await mega.locator('.bk-mega-heading').count() > 0);
        for (const href of await mega.locator('a').evaluateAll(links => links.map(link => link.href))) {
          assert.equal(new URL(href).origin, base.origin);
        }
        await page.keyboard.press('Enter');
        assert(!(await mega.evaluate(el => el.open)), 'Mega menu did not close');
      }
    }
    assert.equal(await page.locator('.bk-featured .bk-product-card').count(), mode === 'empty' ? 0 : 2);
    assert.equal(await page.locator('.bk-recent').count(), mode === 'empty' ? 0 : 1);
    assert.equal(await page.locator('.bk-recent .bk-product-card').count(), mode === 'empty' ? 0 : 1);
    if (mode === 'populated') {
      assert.equal(await page.locator('.bk-recent .bk-product-title').innerText(), 'CI Not Featured');
      assert.equal(await page.locator('.bk-featured .bk-product-title').filter({hasText:'CI Not Featured'}).count(), 0);
      const ids = await page.locator('.bk-product-card').evaluateAll(cards => cards.map(card => card.dataset.productId));
      assert.equal(new Set(ids).size, ids.length, 'Duplicate homepage products');
      for (const name of ['CI Featured Hidden', 'CI Featured Search Only', 'CI Featured Draft']) {
        assert.equal(await page.locator('.bk-product-title').filter({hasText:name}).count(), 0, 'Non-catalog product leaked: ' + name);
      }
    }
    assert.equal(await page.locator('.bk-collections').count(), mode === 'empty' ? 0 : 1);
    if (mode === 'populated') {
      const collection = page.locator('.bk-collection-card');
      assert.equal(await collection.count(), 1, 'Exactly one link per configured editorial collection');
      await visible(collection, 'Editorial collection');
      assert.equal(new URL(await collection.getAttribute('href'), base).origin, base.origin);
    }
    assert.equal(await page.locator('.bk-catalog-empty').count(), mode === 'empty' ? 2 : 0);
    await page.locator('.bk-store-footer').scrollIntoViewIfNeeded();
    await page.locator('.bk-hero').scrollIntoViewIfNeeded();
    const layout = await page.evaluate(() => {
      const root = document.documentElement;
      const fonts = ['Inter','Plus Jakarta Sans'].map(f => ({
        name: f,
        loaded: [...document.fonts].some(face => face.family.replace(/['"]/g, '') === f && face.status === 'loaded')
      }));
      const img = document.querySelector('.bk-hero__media img');
      return { viewport: root.clientWidth, scrollWidth: root.scrollWidth, fonts,
        imageLoaded: !!img?.complete && img.naturalWidth > 0 };
    });
    assert(layout.scrollWidth <= layout.viewport + 1, 'Horizontal overflow: ' + JSON.stringify(layout));
    // The header strip, header bar and footer are full bleed: no side gap at any width.
    const edges = await page.evaluate(() => ['.bk-header-strip', '.bk-store-header', '.bk-store-footer'].map(selector => {
      const r = document.querySelector(selector).getBoundingClientRect();
      return { selector, left: Math.round(r.left), right: Math.round(document.documentElement.clientWidth - r.right) };
    }));
    assert(edges.every(e => e.left === 0 && e.right === 0), 'Header and footer must reach both screen edges: ' + JSON.stringify(edges));
    // Nothing may hang below the footer band: the page ends where the band ends.
    // While the first-visit privacy card is open the page reserves room under the footer for it, on purpose.
    const below = await page.evaluate(() => {
      const card = document.querySelector('#bakata-consent');
      if (card && getComputedStyle(card).display !== 'none') return 0;
      return Math.round(document.documentElement.scrollHeight - (document.querySelector('.bk-store-footer').getBoundingClientRect().bottom + window.scrollY));
    });
    assert(below <= 1, 'Page must end with the footer band, found ' + below + ' px below it');
    // Dark mode: the header toggle is a 44 px switch that sets data-theme and remembers the choice.
    // It runs on its own page so the click does not move the keyboard focus used by the checks below.
    const probe = await page.context().newPage();
    try {
      await openHome(probe);
      const themeToggle = probe.locator('.bk-theme-toggle');
      await visible(themeToggle, 'Theme toggle');
      const toggleBox = await themeToggle.boundingBox();
      assert(toggleBox && toggleBox.width >= 44 && toggleBox.height >= 44, 'Theme toggle target too small');
      assert.equal(await themeToggle.getAttribute('aria-pressed'), 'false');
      await themeToggle.click();
      assert.equal(await themeToggle.getAttribute('aria-pressed'), 'true');
      assert.equal(await probe.evaluate(() => document.documentElement.getAttribute('data-theme')), 'dark');
      assert.equal(await probe.evaluate(() => localStorage.getItem('bakata-theme')), 'dark');
      assert.equal(await probe.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(13, 12, 11)', 'Dark page background');
      await themeToggle.click();
      assert.equal(await probe.evaluate(() => document.documentElement.getAttribute('data-theme')), 'light');
    } finally {
      await probe.close();
    }
    assert(layout.fonts.every(f => f.loaded), 'Local fonts did not load: ' + JSON.stringify(layout.fonts));
    assert(layout.imageLoaded, 'Hero image did not load');
    const menu = page.locator('.bk-header-menu > summary');
    if (width < 1024) {
      await visible(menu, 'Mobile menu');
      // Tab navigation must actually reach the disclosure.
      let reached = false;
      for (let i = 0; i < 18; i++) {
        await page.keyboard.press('Tab');
        if (await menu.evaluate(el => el === document.activeElement)) { reached = true; break; }
      }
      assert(reached, 'Mobile menu not keyboard reachable');
      await page.keyboard.press('Enter');
      await visible(page.locator('.bk-header-mobile-nav'), 'Open mobile navigation');
      assert(await menu.evaluate(el => getComputedStyle(el).outlineStyle !== 'none'), 'Menu focus indicator missing');
      if (mode === 'populated') {
        const nested = page.locator('.bk-mobile-category').filter({has: page.getByText('CI Category Alpha', {exact:true})});
        const nestedTrigger = nested.locator('summary');
        assert.equal(await nested.count(), 1, 'Real fixture category disclosure missing');
        assert.notEqual(await nestedTrigger.evaluate(el => getComputedStyle(el).listStyleType), 'none', 'Nested list marker hidden');
        assert.notEqual(await nestedTrigger.evaluate(el => getComputedStyle(el, '::-webkit-details-marker').display), 'none', 'Nested WebKit marker hidden');
        let reachedNested = false;
        for (let i = 0; i < 20; i++) {
          await page.keyboard.press('Tab');
          if (await nestedTrigger.evaluate(el => el === document.activeElement)) { reachedNested = true; break; }
        }
        assert(reachedNested, 'Nested disclosure not reachable by Tab');
        assert(await nestedTrigger.evaluate(el => {
          const style = getComputedStyle(el);
          return style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
        }), 'Nested disclosure focus indicator missing');
        await page.keyboard.press('Enter');
        assert(await nested.evaluate(el => el.open), 'Nested disclosure did not open with keyboard');
        await page.keyboard.press('Enter');
        assert(!(await nested.evaluate(el => el.open)), 'Nested disclosure did not close with keyboard');
        let reachedSearch = false;
        for (let i = 0; i < 150; i++) {
          await page.keyboard.press('Tab');
          assert(!(await nested.evaluate(el => el.contains(document.activeElement))), 'Closed disclosure links remain in Tab order');
          if (await page.locator('.bk-header-search input[type="search"]').evaluate(el => el === document.activeElement)) {
            reachedSearch = true;
            break;
          }
        }
        assert(reachedSearch, 'Tab sequence after closed disclosure did not reach search');
        await nestedTrigger.focus();
        await checkOpenHeaderTargets(page);
        if (width === 375) {
          await page.setViewportSize({width, height:480});
          await checkOpenHeaderTargets(page);
          await page.setViewportSize({width, height:900});
        }
        await page.keyboard.press('Enter');
        assert(await nested.evaluate(el => el.open), 'Nested disclosure did not reopen with keyboard');
        await checkOpenHeaderTargets(page);
        if (width === 375) {
          await page.setViewportSize({width, height:480});
          await checkOpenHeaderTargets(page);
          await page.setViewportSize({width, height:900});
        }
        await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
        const nestedAxe = await page.evaluate(async tags => window.axe.run(document, {runOnly:{type:'tag',values:tags}}), tags);
        assert.equal(nestedAxe.violations.length, 0, 'Open navigation axe violations: ' + JSON.stringify(nestedAxe.violations.map(v => v.id)));
        await page.keyboard.press('Tab'); // Parent category link.
        const childLink = nested.getByRole('link', {name:'CI Category Child', exact:true});
        await page.keyboard.press('Tab');
        assert(await childLink.evaluate(el => el === document.activeElement), 'Child link not reachable by Tab');
        const childUrl = new URL(await childLink.getAttribute('href'), base);
        assert.equal(childUrl.origin, base.origin);
        await Promise.all([page.waitForURL(childUrl.href), page.keyboard.press('Enter')]);
        await openHome(page);
      } else {
        await page.keyboard.press('Enter');
        assert(!(await page.locator('.bk-header-menu').evaluate(el => el.open)), 'Disclosure did not close');
      }
    } else {
      await visible(page.locator('.bk-header-desktop-nav'), 'Desktop navigation');
      assert(!(await menu.isVisible()), 'Mobile navigation visible on desktop');
    }
    await page.evaluate(() => { document.activeElement?.blur(); window.scrollTo(0,0); });
    await page.screenshot({ path: output(mode + '-' + width + '.png'), fullPage: true, animations: 'disabled' });
    await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
    const axe = await page.evaluate(async tags => window.axe.run(document, {runOnly:{type:'tag',values:tags}}), tags);
    await writeFile(output('axe-' + mode + '-' + width + '.json'), JSON.stringify(axe, null, 2));
    const violations = axe.violations.map(v => ({id:v.id, impact:v.impact, nodes:v.nodes.map(n => n.target)}));
    results.push({ mode, width, layout, violations, errors, localFailures });
    assert.equal(errors.length, 0, 'JavaScript errors: ' + errors.join('; '));
    assert.equal(localFailures.length, 0, 'Local HTTP failures: ' + localFailures.join('; '));
    assert.equal(violations.length, 0, 'WCAG axe violations: ' + JSON.stringify(violations));
  } catch (error) {
    failures.push({width, error: String(error), stack: error.stack});
    await page.screenshot({path: output('failure-' + mode + '-' + width + '.png'), fullPage: true}).catch(() => {});
  } finally {
    await context.close();
  }
}

async function checkShopping() {
  const context = await localContext(1440);
  const page = await context.newPage();
  try {
    await openHome(page);
    const shop = page.locator('.bk-hero__cta');
    const shopUrl = new URL(await shop.getAttribute('href'), base);
    assert.equal(shopUrl.origin, base.origin);
    const shopResponse = await page.goto(shopUrl.href, {waitUntil:'load'});
    assert(shopResponse?.ok(), 'Shop link failed');
    await openHome(page);
    const productLink = page.locator('.bk-product-title a').filter({hasText:'CI Featured Visible'});
    const productUrl = new URL(await productLink.getAttribute('href'), base);
    assert.equal(productUrl.origin, base.origin);
    const search = page.locator('.bk-header-search input[type=search]');
    // Product search runs through the header form (the hero carousel has none).
    const heroSearch = search;
    await heroSearch.fill('CI Featured');
    await Promise.all([
      page.waitForURL(url => url.searchParams.get('s') === 'CI Featured' && url.searchParams.get('post_type') === 'product'),
      heroSearch.press('Enter')
    ]);
    // Native archive links wrap the heading and price, so their accessible name
    // is not necessarily the exact product title. Assert the actual title and destination.
    const searchResults = page.locator('main.bk-shop ul.products li.product');
    await searchResults.first().waitFor({state:'visible',timeout:10000});
    async function verifySearchProduct(name, expectedUrl = null) {
      const result = searchResults.filter({has:page.getByRole('heading',{name,exact:true})});
      assert.equal(await result.count(),1,'Expected exactly one product: '+name);
      await visible(result.getByRole('heading',{name,exact:true}),'Expected search title: '+name);
      const href = await result.locator('a.woocommerce-LoopProduct-link, a.woocommerce-loop-product__link').first().getAttribute('href');
      assert(href,'Product link missing: '+name);
      const destination = new URL(href,base);
      assert.equal(destination.origin,base.origin);
      if (expectedUrl) assert.equal(destination.href,expectedUrl.href,'Wrong product URL');
      else assert(destination.pathname.includes('ci-featured-search-only') || destination.searchParams.has('p'),'Unexpected search-only destination');
    }
    await verifySearchProduct('CI Featured Visible',productUrl);
    await verifySearchProduct('CI Featured Search Only');
    const refine = page.locator('.bk-search-refine');
    assert.equal(await refine.count(),1,'Search refinement form');
    assert.equal(await refine.locator('input[name=s]').inputValue(),'CI Featured');
    assert.equal(await refine.locator('input[name=post_type]').inputValue(),'product');
    await refine.locator('input[name=s]').fill('bakata-no-such-fixture-9482');
    await Promise.all([
      page.waitForURL(url=>url.searchParams.get('s')==='bakata-no-such-fixture-9482' && url.searchParams.get('post_type')==='product'),
      refine.getByRole('button',{name:'Buscar productos',exact:true}).click()
    ]);
    await page.locator('.bk-search-intro').waitFor({state:'visible'});
    assert.equal(await page.locator('main.bk-shop ul.products li.product').count(),0,'No fabricated search results');
    await openHome(page);
    await search.fill('CI Featured');
    await Promise.all([
      page.waitForURL(url=>url.searchParams.get('s')==='CI Featured' && url.searchParams.get('post_type')==='product'),
      search.press('Enter')
    ]);
    await searchResults.first().waitFor({state:'visible',timeout:10000});

    for (const name of ['CI Featured Catalog Only','CI Featured Hidden','CI Featured Draft']) {
      assert.equal(await page.locator('main').getByRole('heading',{name,exact:true}).count(),0,'Non-searchable product leaked: '+name);
    }
    await openHome(page);
    // WooCommerce may redirect an exact single-result search to its canonical product page.
    const exact = page.locator('.bk-header-search input[type=search]');
    await exact.fill('CI Featured Visible');
    const [searchResponse] = await Promise.all([
      page.waitForResponse(response => {
        const url = new URL(response.url());
        return response.request().isNavigationRequest() && url.origin === base.origin
          && url.searchParams.get('s') === 'CI Featured Visible' && url.searchParams.get('post_type') === 'product';
      }),
      exact.press('Enter')
    ]);
    assert([200,301,302,303,307,308].includes(searchResponse.status()), 'Exact search HTTP failure');
    await page.waitForURL(url => url.href === productUrl.href || (url.origin === base.origin && url.searchParams.get('s') === 'CI Featured Visible' && url.searchParams.get('post_type') === 'product'));
    if (new URL(page.url()).href === productUrl.href) {
      await visible(page.locator('main').getByRole('heading',{name:'CI Featured Visible',exact:true}).first(), 'Expected single-result product');
    } else {
      await verifySearchProduct('CI Featured Visible',productUrl);
    }
    await openHome(page);
    const card = page.locator('.bk-product-card').filter({has:page.getByRole('heading',{name:'CI Featured Visible',exact:true})});
    const action = card.locator('form');
    const cartUrl = new URL(await action.getAttribute('action'), base);
    assert.equal(cartUrl.origin, base.origin);
    const button = card.getByRole('button',{name:'Añadir al carrito: CI Featured Visible',exact:true});
    await visible(button, 'Accessible purchase button');
    await Promise.all([
      page.waitForURL(url => url.origin === cartUrl.origin && url.pathname === cartUrl.pathname && (!cartUrl.search || url.searchParams.get('page_id') === cartUrl.searchParams.get('page_id'))),
      button.click()
    ]);
    await visible(page.getByText('CI Featured Visible',{exact:true}).first(), 'Fixture product missing from cart');
    // Native Store API confirms cart contents, independent of visible labels.
    const cart = await page.evaluate(async () => {
      const link = document.querySelector('link[rel="https://api.w.org/"]')?.href;
      const url = link ? new URL(link) : new URL('/wp-json/', location.origin);
      if (url.origin !== location.origin) throw new Error('Unexpected API origin');
      if (url.searchParams.has('rest_route')) url.searchParams.set('rest_route','/wc/store/v1/cart');
      else url.pathname = url.pathname.replace(/\/?$/, '/') + 'wc/store/v1/cart';
      const response = await fetch(url, {credentials:'same-origin'});
      if (!response.ok) throw new Error('Store API: ' + response.status);
      return response.json();
    });
    assert(cart.items.some(item => item.name === 'CI Featured Visible' && item.quantity === 1), 'Cart item/quantity mismatch');
    await page.screenshot({path:output('cart-fixture.png'),fullPage:true});
    results.push({shopping:'passed', cartQuantity:1});
  } catch (error) {
    failures.push({shopping:String(error), url:page.url(), mainText:(await page.locator('main').first().innerText({timeout:2000}).catch(()=>'' )).slice(0,1800)});
    await page.screenshot({path:output('failure-cart.png'),fullPage:true}).catch(() => {});
  } finally { await context.close(); }
}

try {
  for (const width of widths) await checkLayout(width);
  if (mode === 'populated' && layoutOnly === '0') await checkShopping();
} finally {
  await browser.close();
  await writeFile(output('summary-' + mode + '.json'), JSON.stringify({mode, engine, scope, results, failures}, null, 2));
}
for (const result of results) console.log(JSON.stringify(result));
if (failures.length) {
  console.error(JSON.stringify(failures, null, 2));
  process.exitCode = 1;
}
