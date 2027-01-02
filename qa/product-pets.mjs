import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.BAKATA_PLAYWRIGHT_MODULE || 'playwright');
const base = new URL(process.env.BAKATA_BASE_URL || 'http://localhost:19145');
assert.match(base.hostname, /^(localhost|127\.0\.0\.1|\[::1\])$/);
const target = '/product/cojin-para-asiento-con-calefaccion/';
const control = '/product/ci-control-pad/';
const blanket = '/product/manta-termica-electrica-para-mascotas/';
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
    const text = async selector => (await page.locator(selector).allTextContents()).map(value => value.replace(/\s+/g, ' ').trim());
    const shots = ['10_43_05-1', '10_43_06-2', '10_43_07-4', '10_43_06-3', '10_48_57', '10_43_08-5'];
    const presentation = 'Imagen de presentación';
    for (const width of [320, 390, 768, 1024, 1440]) {
        await page.setViewportSize({ width, height: 980 });
        assert.equal((await page.goto(new URL(blanket, base).href)).status(), 200);
        assert.deepEqual(await text('h1'), ['Un rincón calientico para tu gato o tu perro']);
        assert.deepEqual(await text('.bk-pet-intro .bk-story__kicker'), ['Manta térmica eléctrica para mascotas']);
        assert.deepEqual(await text('.bk-pet-intro .bk-story__lead'),
            ['Manta acolchada y flexible, con control externo y pantalla digital. La extiendes, la conectas y la ajustas desde el mando.']);
        assert.equal(await page.locator('link[href*="product-pets.css"]').count(), 1);
        assert.deepEqual(await text('.bk-pet-facts dt'), ['Color', 'Alimentación', 'Control', 'Formato']);
        assert.deepEqual(await text('.bk-pet-facts dd'), ['Gris', 'Conexión eléctrica con cable', 'Con pantalla y botones', 'Enrollable']);
        assert.deepEqual(await text('.bk-pet-care'), ['Úsala solo mientras estés presente y sigue las instrucciones del fabricante.']);
        assert.deepEqual(await text('.bk-pet-steps li'), [
            'Extiéndela sobre una superficie plana y seca.',
            'Conecta el control a la manta y después a la corriente.',
            'Enciéndela en el nivel más bajo y comprueba el calor con tu mano.',
            'Deja que tu mascota se acerque y se baje cuando quiera.',
            'Apágala y desconéctala antes de enrollarla.',
        ]);
        assert.deepEqual(await text('#cuidado h2'), ['Cuida a tu mascota']);
        assert.deepEqual(await text('#cuidado li'), [
            'Deja el cable y el control fuera de su alcance.',
            'No la uses si muerde cables, con cachorros muy pequeños ni con mascotas que no puedan moverse.',
            'Desconéctala si se moja, si el cable está dañado o si calienta demasiado.',
        ]);
        assert.deepEqual(await text('.bk-pet-box li'), ['Manta térmica y control con cable']);
        assert.deepEqual(await text('.bk-pet-faq summary'), ['¿Se enchufa?', '¿Puedo dejarla encendida sin mirar?', '¿Tiene garantía?']);
        assert.deepEqual(await text('.bk-pet-faq details p'),
            ['Sí, a una conexión eléctrica compatible.', 'No. Úsala solo mientras estés presente.', 'Sí, 30 días.']);
        assert.deepEqual(await text('.bk-pet-shipping'), ['Incluido, de 3 a 5 días hábiles.']);
        const landing = (await text('.bk-pet-intro, .bk-pet-gallery, .bk-pet-facts, .bk-pet-details')).join(' ');
        assert.doesNotMatch(landing, /\d\s*(cm|V|W|°)|voltaje|temperatura|material|apagado automático/i);
        assert.doesNotMatch(await page.locator('main').innerText(), /asiento de su automóvil|Resumen anterior/);

        // Price and purchase stay native WooCommerce.
        assert.equal(await page.locator('.summary .price .woocommerce-Price-amount').count(), 1);
        assert.match(await page.locator('.summary .price').innerText(), /89[.,]900/);
        assert.equal(await page.locator('form.cart button[name=bakata_buy_now]:visible').count(), 1);
        assert.equal(await page.locator('form.cart button[name=add-to-cart]:visible').count(), 1);

        const radios = page.locator('.bk-pet-gallery input[type=radio]');
        assert.equal(await radios.count(), 6);
        const sources = await page.locator('.bk-pet-photo img').evaluateAll(all => all.map(img => img.getAttribute('src')));
        sources.forEach((src, i) => assert.match(src, new RegExp(`/uploads/2027/01/Imagen-de-ChatGPT-2-ene-2027-${shots[i]}(-\\d+x\\d+)?\\.png`)));
        assert.doesNotMatch(await page.locator('.bk-pet-gallery').innerHTML(), /Foto-proveedor|10_48_57-1(?!\d*x)/);
        const captions = await page.locator('.bk-pet-photo').evaluateAll(all => all.map(f => f.querySelector('figcaption')?.textContent.trim() ?? ''));
        assert.deepEqual(captions, ['', presentation, '', presentation, presentation, '']);
        await radios.nth(0).focus();
        for (let i = 0; i < 6; i++) {
            if (i) await page.keyboard.press('ArrowRight');
            assert(await radios.nth(i).isChecked());
            const img = page.locator('.bk-pet-photo:visible img');
            assert.equal(await img.count(), 1);
            // Lazy pictures start loading only once shown; decode() before that rejects.
            await page.waitForFunction(el => el.complete && el.naturalWidth > 0, await img.elementHandle());
            assert.equal(await img.getAttribute('src'), sources[i]);
        }
        const thumbs = page.locator('.bk-pet-thumb');
        await thumbs.nth(0).click();
        assert(await radios.nth(0).isChecked());
        for (const box of await thumbs.evaluateAll(all => all.map(el => el.getBoundingClientRect().toJSON()))) {
            assert(box.width >= 44 && box.height >= 44);
        }
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        if (width < 768) {
            assert(await page.locator('h1').evaluate(el => el.getBoundingClientRect().top <
                document.querySelector('.bk-pet-gallery').getBoundingClientRect().top));
        }
        if (process.env.BAKATA_SCREENSHOT_DIR) {
            await page.screenshot({ path: `${process.env.BAKATA_SCREENSHOT_DIR}/manta-${width}.png`, fullPage: true });
        }
        const large = await page.addStyleTag({ content: 'html{font-size:200%}' });
        assert(await page.locator('.bk-pet-gallery').evaluate(el => [el, ...el.querySelectorAll('*:not(.bk-pet-crop img)')]
            .every(node => node.getBoundingClientRect().right <= innerWidth + 1)), 'gallery overflows with 200% text');
        await large.evaluate(el => el.remove());
        console.log(`PASS: manta ${width}px copy, approved gallery, native price and buy buttons`);
    }
    assert.deepEqual(unexpected, []);
} finally {
    await browser.close();
}
