import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.BAKATA_PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.BAKATA_BASE_URL || 'http://localhost:19145');
assert.match(base.hostname, /^(localhost|127\.0\.0\.1|\[::1\])$/);
const target = '/product/cojin-para-asiento-con-calefaccion/';
const control = '/product/ci-control-pad/';
const excluded = /Gato-acogedor-en-su-transportin|Perro-dormido-en-cama-termica/i;
const browser = await chromium.launch();
try {
    const context = await browser.newContext({ reducedMotion: 'reduce', serviceWorkers: 'block' });
    const unexpected = [];
    await context.route('**/*', route => {
        const request = route.request();
        if (new URL(request.url()).origin === base.origin && request.method() === 'GET') {
            return route.continue();
        }
        unexpected.push(`${request.method()} ${request.url()}`);
        return route.abort();
    });
    const page = await context.newPage();
    assert.equal((await page.goto(new URL(control, base).href)).status(), 200);
    assert.equal(await page.locator('.bk-pet-intro').count(), 0);
    assert.equal(await page.locator('link[href*="product-pets.css"]').count(), 0);
    assert.equal(await page.locator('h1.product_title').innerText(), 'Control WooCommerce');
    assert.equal(await page.locator('form.cart button[name=bakata_buy_now]:visible').count(), 1);
    assert.equal(await page.locator('form.cart button[name=add-to-cart]:visible').count(), 1);
    assert.equal(await page.locator('.summary .price .woocommerce-Price-amount').count(), 1);
    assert.match(await page.locator('.woocommerce-Tabs-panel--description').innerText(), /asiento de su automóvil/);
    console.log('PASS: unrelated product preserves its price, purchase controls and description');

    for (const width of [320, 390, 768, 1024, 1440]) {
        await page.setViewportSize({ width, height: 980 });
        assert.equal((await page.goto(new URL(target, base).href)).status(), 200);
        assert.equal(await page.locator('h1').count(), 1);
        assert.equal(await page.locator('h1').innerText(), 'Un rincón calientico para tu gato o tu perro');
        assert.equal(await page.locator('link[href*="product-pets.css"]').count(), 1);
        assert.equal(await page.locator('form.cart, .summary .woocommerce-Price-amount').count(), 0);
        assert.match(await page.locator('.summary').innerText(), /Precio y disponibilidad por confirmar/);
        assert.doesNotMatch(await page.locator('main').innerText(), /asiento de su automóvil/);
        assert.equal(await page.locator('.bk-pet-gallery input[type=radio]').count(), 3);
        assert.doesNotMatch(await page.locator('.bk-pet-gallery').innerHTML(), excluded);
        const radios = page.locator('.bk-pet-gallery input[type=radio]');
        assert(await radios.nth(0).isChecked());
        await radios.nth(0).focus();
        await page.keyboard.press('ArrowRight');
        assert(await radios.nth(1).isChecked());
        const img = page.locator('.bk-pet-photo:visible img');
        assert.equal(await img.count(), 1);
        await img.evaluate(el => el.decode());
        assert.match(await img.getAttribute('src'), /Refugio-acogedor-para-perro/);
        await page.locator('.bk-pet-gallery label').nth(2).click();
        assert(await radios.nth(2).isChecked());
        assert.match(await img.getAttribute('src'), /Gato-atigrado-en-manta-termica/);
        await img.evaluate(el => el.decode());
        assert(await page.locator('#medidas').isVisible());
        assert(await page.locator('#uso').isVisible());
        assert.match(await page.locator('#uso').innerText(), /supervisa/i);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        if (width < 768) {
            assert(await page.locator('h1').evaluate(el => el.getBoundingClientRect().top <
                document.querySelector('.bk-pet-gallery').getBoundingClientRect().top));
        }
        console.log(`PASS: ${width}px heading, gallery, dimensions, care and no purchase controls`);
    }
    assert.deepEqual(unexpected, []);
} finally {
    await browser.close();
}
