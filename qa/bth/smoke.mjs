import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { loopbackBase, runCases } from './harness.mjs';
import { checkoutAccessibility } from './checkout-accessibility-case.mjs';

assert.equal(process.env.BTH_FIXTURE, '1');
const base = loopbackBase(process.argv[2]);
const browser = await chromium.launch();
try {
  const cases = [320, 1440].map(width => ({
    name: 'storefront-' + width, width,
    test: async (page, context) => {
      assert.equal((await context.cookies()).length, 0, 'new context must not inherit cookies');
      const response = await page.goto(base.href, {waitUntil:'load'});
      assert(response?.ok());
      assert.equal(new URL(page.url()).origin, base.origin);
      await page.locator('.bk-store-header').waitFor({state:'visible'});
      await page.locator('.bk-hero').waitFor({state:'visible'});
      await context.addCookies([{name:'bth_canary', value:String(width), url:base.href}]);
      assert.equal((await context.cookies()).find(c => c.name === 'bth_canary')?.value, String(width));
    },
  }));
  cases.push({name:'checkout-accessibility',width:320,test:checkoutAccessibility});
  const results = await runCases(browser, base, cases);
  console.log(JSON.stringify({cases: results}));
  assert(results.every(r => r.status === 'success'), 'BTH isolated smoke failed');
} finally {
  await browser.close();
}
