import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

// Synthetic WooCommerce list: reproduce two extension headers with zero width.
const css = await readFile(new URL('../wp-content/plugins/bakata-core/assets/product-list-admin.css', import.meta.url), 'utf8');
const columns = ['thumb', 'name', 'sku', 'is_in_stock', 'price', 'product_cat', 'product_tag', 'product_brand', 'featured', 'dropi_product', 'dropi_sync', 'date'];
const labels = ['Image', 'Name', 'SKU', 'Stock', 'Price', 'Categories', 'Tags', 'Product brands', '★', 'Dropi Product', 'Dropi Sync', 'Date'];
const values = ['', 'Mini Licuadora Portatil Batidora Recarga', 'HM-03', 'Out of stock (0)', '$ 1.000', 'Uncategorized', '—', '—', '★', '99', 'No sync', 'Last Modified 2026/12/11'];
const headers = columns.map((c, i) => '<th class="column-' + c + '" style="width:' + (c.startsWith('dropi_') ? 0 : 8) + '%">' + labels[i] + '</th>').join('');
const cells = columns.map((c, i) => '<td class="column-' + c + '">' + values[i] + '</td>').join('');
const html = '<style>table{table-layout:fixed;width:100%;border-collapse:collapse}th,td{padding:6px;overflow-wrap:anywhere;text-align:left}.check-column{width:25px}.hidden{display:none}.subsubsub{float:left;margin:8px 0 0;padding:0;list-style:none}</style>' +
  '<body class="edit-php post-type-product"><ul class="subsubsub"><li>Todo (3) | Borradores (3) | Papelera (5)</li></ul><form id="posts-filter"><table class="wp-list-table posts"><thead><tr><th class="check-column"><input type="checkbox"></th>' + headers +
  '</tr></thead><tbody><tr><th class="check-column"><input type="checkbox"></th>' + cells + '</tr></tbody></table></form></body>';

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.setContent(html);
  const header = page.locator('thead .column-dropi_product');
  const before = await header.boundingBox();
  assert.ok(before.width < 40 && before.height > 100, 'fixture must reproduce the collapse');
  await page.addStyleTag({ content: css });

  for (const width of [1440, 1024, 783]) {
    await page.setViewportSize({ width, height: 900 });
    for (const column of ['dropi_product', 'dropi_sync']) {
      const box = await page.locator('thead .column-' + column).boundingBox();
      assert.ok(box.width >= 76, column + ' must retain readable width');
      assert.ok(box.height < before.height, 'header must not collapse vertically');
    }
  }
  for (const width of [1440, 1024, 783]) {
    await page.setViewportSize({ width, height: 900 });
    const form = await page.locator('#posts-filter').boundingBox();
    const filter = await page.locator('.subsubsub').boundingBox();
    assert.ok(form.x <= filter.x + 1 && form.y >= filter.y + filter.height - 1, 'the list must sit below the status filter, not beside it');
    assert.ok((await page.locator('thead .column-name').boundingBox()).width >= 220, 'product names need their own width');
    assert.ok((await page.locator('thead .column-date').boundingBox()).width >= 132, 'dates need their own width');
  }
  assert.ok(await page.locator('#posts-filter').evaluate(el => el.scrollWidth > el.clientWidth), 'narrow desktop should scroll');
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('thead .column-product_tag').evaluate(el => el.classList.add('hidden'));
  assert.equal(await page.locator('thead .column-product_tag').isVisible(), false);
  await page.locator('tbody input').check();
  assert.equal(await page.locator('tbody input').isChecked(), true);

  await page.setViewportSize({ width: 782, height: 900 });
  assert.equal(await page.locator('table').evaluate(el => getComputedStyle(el).tableLayout), 'fixed');
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('body').evaluate(el => { el.className = 'edit-php post-type-post'; });
  assert.equal(await page.locator('table').evaluate(el => getComputedStyle(el).tableLayout), 'fixed');
  console.log('PRODUCT_LIST_LAYOUT_FIXTURE_PASS');
} finally {
  await browser.close();
}
