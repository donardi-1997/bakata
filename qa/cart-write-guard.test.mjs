import assert from 'node:assert/strict';
import { isAllowedCartWrite, isReadOnlyRequest } from './cart-write-guard.mjs';

const origin = 'https://qa.bakata.store';
const allowedKeys = new Set(['synthetic-cart-key']);
const multipart = (fields) => {
  const boundary = 'qa-boundary';
  const body = Object.entries(fields).map(([name, value]) =>
    `--${boundary}\r\nContent-Disposition: form-data; name="${name}"\r\n\r\n${value}\r\n`,
  ).join('') + `--${boundary}--\r\n`;
  return { contentType: `multipart/form-data; boundary=${boundary}`, postData: body };
};
const json = (postData) => ({ contentType: 'application/json', postData: JSON.stringify(postData) });

const nativeAdd = multipart({
  'bakata_product_redirect': '1',
  quantity: '1',
  'add-to-cart': '10',
});
assert.equal(isAllowedCartWrite({
  method: 'POST', url: `${origin}/product/qa-organizador-sintetico/`, ...nativeAdd,
}), true);
assert.equal(isAllowedCartWrite({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/add-item`, ...json({ id: 10, quantity: 1 }),
}), true);
assert.equal(isAllowedCartWrite({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/update-item`, ...json({ key: 'synthetic-cart-key', quantity: 3 }), allowedCartKeys: allowedKeys,
}), true);
assert.equal(isAllowedCartWrite({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/remove-item`, ...json({ key: 'synthetic-cart-key' }), allowedCartKeys: allowedKeys,
}), true);

for (const attempt of [
  { method: 'POST', url: `${origin}/checkout/`, ...json({ place_order: true }) },
  { method: 'POST', url: `${origin}/wp-json/wp/v2/posts`, ...json({ title: 'x' }) },
  { method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/add-item`, ...json({ id: 99, quantity: 1 }) },
  { method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/add-item`, ...json({ id: 10, quantity: 2 }) },
  { method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/update-item`, ...json({ key: 'other-session-key', quantity: 2 }), allowedCartKeys: allowedKeys },
  { method: 'POST', url: `${origin}/wp-json/wc/store/v1/cart/update-item`, ...json({ key: 'synthetic-cart-key', quantity: 99 }), allowedCartKeys: allowedKeys },
  { method: 'POST', url: `${origin}/product/unrelated-product/`, ...nativeAdd },
  { method: 'POST', url: 'https://www.bakata.store/wp-json/wc/store/v1/cart/add-item', ...json({ id: 10, quantity: 1 }) },
]) {
  assert.equal(isAllowedCartWrite(attempt), false, `Unexpected write allowed: ${attempt.url}`);
}
for (const attempt of [
  { method: 'GET', url: `${origin}/` },
  { method: 'GET', url: `${origin}/wp-json/wc/store/v1/cart` },
  { method: 'HEAD', url: `${origin}/shop/` },
  { method: 'OPTIONS', url: `${origin}/wp-json/wc/store/v1/cart` },
]) assert.equal(isReadOnlyRequest(attempt), true);
for (const attempt of [
  { method: 'GET', url: `${origin}/?add-to-cart=10` },
  { method: 'GET', url: `${origin}/?wc-ajax=add_to_cart&product_id=10` },
  { method: 'GET', url: `${origin}/wp-admin/admin-ajax.php?action=some_write` },
  { method: 'GET', url: `${origin}/wp-cron.php?doing_wp_cron=1` },
  { method: 'GET', url: `${origin}/xmlrpc.php` },
  { method: 'POST', url: `${origin}/cart/` },
  { method: 'GET', url: 'https://production.example/' },
]) assert.equal(isReadOnlyRequest(attempt), false);

console.log('Cart write guard passed: only exact QA synthetic cart actions allowed; checkout, admin, foreign origin, other products, and cart-changing GET queries denied.');
