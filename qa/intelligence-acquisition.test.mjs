/**
 * Offline deterministic acquisition spike. Synthetic fixtures only.
 * No live browser navigation, credentials, publication, or Bedrock calls.
 * Run from repository root: node --test qa/intelligence-acquisition.test.mjs
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import { chromium } from 'playwright';

const schema = 'bakata-acquisition-fixture-v1';
const fixture = '<article data-product="p1"><h2>Producto A</h2><span class="price">129900</span></article>'
  + '<article data-product="p2"><h2>Producto B</h2></article>';

function digest(value) {
  return createHash('sha256').update(value, 'utf8').digest('hex');
}

async function extractSynthetic(html) {
  if (typeof html !== 'string' || Buffer.byteLength(html) > 65536) {
    throw new Error('Invalid fixture size');
  }
  // Deliberately accept only the tiny synthetic fixture grammar.
  // This is not a general HTML sanitization boundary or a live adapter.
  if (!/^(?:<article data-product="[a-z0-9-]{1,40}"><h2>[^<>&]{0,300}<\/h2>(?:<span class="price">[^<>&]{0,30}<\/span>)?<\/article>)+$/u.test(html)) {
    throw new Error('Unsupported synthetic fixture');
  }
  const browser = await chromium.launch({ headless: true, timeout: 15000 });
  try {
    const context = await browser.newContext({ javaScriptEnabled: false, serviceWorkers: 'block' });
    try {
      let requests = 0;
      await context.route('**/*', async route => {
        requests++;
        await route.abort();
      });
      const page = await context.newPage();
      await page.setContent(html, { waitUntil: 'domcontentloaded', timeout: 5000 });
      const cards = page.locator('article[data-product]');
      const count = await cards.count();
      if (count < 1 || count > 100) throw new Error('Unexpected fixture cardinality');
      const rows = [];
      const seen = new Set();
      for (let i = 0; i < count; i++) {
        const card = cards.nth(i);
        const id = await card.getAttribute('data-product', { timeout: 1000 });
        const title = (await card.locator('h2').textContent({ timeout: 1000 })).trim();
        if (!id || seen.has(id) || !title || /[\x00-\x1f\x7f]/u.test(title)) {
          throw new Error('Missing or duplicate identity');
        }
        const prices = card.locator('.price');
        const price = await prices.count() ? (await prices.textContent({ timeout: 1000 })).trim() : null;
        if (price !== null && !/^(0|[1-9][0-9]{0,9})$/u.test(price)) {
          throw new Error('Invalid displayed price');
        }
        seen.add(id);
        rows.push({ external_id: id, title, display_price: price, display_stock: null });
      }
      if (requests !== 0) throw new Error('Unexpected browser page request');
      return { schema, source: 'synthetic', fixture_sha256: digest(html), rows,
        page_requests: requests, model_calls: 0, coverage_verified: false };
    } finally {
      await context.close();
    }
  } finally {
    await browser.close();
  }
}

test('same synthetic input produces identical observations without a model', async () => {
  const first = await extractSynthetic(fixture);
  const second = await extractSynthetic(fixture);
  assert.deepEqual(first, second);
  assert.equal(first.fixture_sha256, digest(fixture));
  assert.equal(first.page_requests, 0);
  assert.equal(first.model_calls, 0);
  assert.equal(first.coverage_verified, false);
  assert.deepEqual(first.rows, [
    { external_id: 'p1', title: 'Producto A', display_price: '129900', display_stock: null },
    { external_id: 'p2', title: 'Producto B', display_price: null, display_stock: null }
  ]);
});

test('fail closed on duplicate identity, missing title, invalid price and unexpected markup', async () => {
  await assert.rejects(extractSynthetic(fixture + fixture), /duplicate identity/);
  await assert.rejects(extractSynthetic('<article data-product="p1"><h2> </h2></article>'), /Missing/);
  await assert.rejects(extractSynthetic('<article data-product="p1"><h2>A</h2><span class="price">free</span></article>'), /Invalid displayed price/);
  await assert.rejects(extractSynthetic('<img src="https://example.invalid/track">'), /Unsupported/);
  await assert.rejects(extractSynthetic('x'.repeat(65537)), /Invalid fixture size/);
});
