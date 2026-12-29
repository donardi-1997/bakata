import assert from 'node:assert/strict';
import { batchOperationIndex, batchOperationStatus, inspectCartBatch, isAllowedCartBatch, isAllowedCartWrite, isReadOnlyRequest, isSafeBatchRemoveFullSuiteOptIn, isSafeBatchRemoveOptIn, SYNTHETIC_DECREASE_QUANTITY_NAME } from './cart-write-guard.mjs';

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
const batch = (requests, extra = {}) => json({ requests, ...extra });
// Mirrors wc-blocks-data.js: each original request's data is copied to body,
// while the other enumerable fields (including cache) are retained.
const nativeBatch = (requests) => requests.map(request => ({ ...request, body: request?.data }));
const nativeRemoveRequest = {
  method: 'POST',
  path: '/wc/store/v1/cart/remove-item',
  data: { key: 'synthetic-cart-key' },
  cache: 'no-store',
  headers: { Nonce: 'synthetic-nonce' },
};
const removeBatch = nativeBatch([nativeRemoveRequest])[0];

// The product form names the product twice (hidden field and add button). Only that
// identical repeat is accepted; Comprar (checkout) is never an allowed synthetic write.
const repeated = (values, extra = {}) => {
  const base = multipart({ bakata_product_redirect: '1', quantity: '1', ...extra });
  const boundary = /boundary=(.+)$/.exec(base.contentType)[1];
  const parts = values.map(value => `--${boundary}\r\nContent-Disposition: form-data; name="add-to-cart"\r\n\r\n${value}\r\n`).join('');
  return { contentType: base.contentType, postData: parts + base.postData };
};
const productUrl = `${origin}/product/qa-organizador-sintetico/`;
assert.equal(Boolean(isAllowedCartWrite({ method: 'POST', url: productUrl, ...repeated(['10', '10']) })), true);
assert.equal(Boolean(isAllowedCartWrite({ method: 'POST', url: productUrl, ...repeated(['11', '10']) })), false);
assert.equal(Boolean(isAllowedCartWrite({ method: 'POST', url: productUrl, ...repeated(['10', '11']) })), false);
assert.equal(Boolean(isAllowedCartWrite({ method: 'POST', url: productUrl, ...repeated(['10', '10'], { bakata_buy_now: '1' }) })), false);
for (const ids of [['10', '10', '10'], ['10', '10', '10', '10']]) {
  assert.equal(Boolean(isAllowedCartWrite({ method: 'POST', url: productUrl, ...repeated(ids) })), false,
    'Native submit has at most two product ID fields');
}
assert.equal(Boolean(isAllowedCartWrite({ method: 'POST', url: `${productUrl}?unexpected=1`, ...repeated(['10', '10']) })), false,
  'Duplicate ID is only allowed on the query-free product form');

const nativeAdd = multipart({
  'bakata_product_redirect': '1',
  quantity: '1',
  'add-to-cart': '10',
});
assert.equal(isAllowedCartWrite({
  method: 'POST', url: `${origin}/product/qa-organizador-sintetico/`, ...nativeAdd,
}), true);
assert.equal(isAllowedCartBatch({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/batch`,
  ...batch(nativeBatch([nativeRemoveRequest])), allowedCartKeys: allowedKeys,
}), true);
assert.equal(isAllowedCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch?_locale=site`,
  ...batch([{...removeBatch,headers:{nOnCe:'synthetic-nonce'}}]),allowedCartKeys:allowedKeys,
}),true);
assert.equal(isAllowedCartBatch({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/batch?_locale=site`,
  ...batch([removeBatch]), allowedCartKeys: allowedKeys,
}), true);
assert.equal(isAllowedCartBatch({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/batch`,
  ...batch(nativeBatch([((({cache,...withoutCache})=>withoutCache)(removeBatch))])), allowedCartKeys: allowedKeys,
}), true);
assert.deepEqual(nativeBatch([nativeRemoveRequest]), [{
  method:'POST',path:'/wc/store/v1/cart/remove-item',
  data:{key:'synthetic-cart-key'},cache:'no-store',
  body:{key:'synthetic-cart-key'},headers:{Nonce:'synthetic-nonce'},
}]);
assert.equal(SYNTHETIC_DECREASE_QUANTITY_NAME, 'Reduce quantity of [QA] Organizador sintético');
assert.equal(isSafeBatchRemoveOptIn({enabled:true,focused:true,diagnostic:true}),true);
assert.equal(isSafeBatchRemoveOptIn({enabled:false,focused:true,diagnostic:true}),false);
assert.equal(isSafeBatchRemoveOptIn({enabled:true,focused:false,diagnostic:true}),false);
assert.equal(isSafeBatchRemoveOptIn({enabled:true,focused:true,diagnostic:false}),false);
assert.equal(isSafeBatchRemoveFullSuiteOptIn({enabled:true,focused:false,diagnostic:true}),true);
assert.equal(isSafeBatchRemoveFullSuiteOptIn({enabled:true,focused:true,diagnostic:true}),false);
assert.equal(isSafeBatchRemoveFullSuiteOptIn({enabled:true,focused:false,diagnostic:false}),false);
const matchingBatch = batch([removeBatch, {
  method: 'POST', path: '/wc/store/v1/cart/update-item',
  body: { key: 'synthetic-cart-key', quantity: 2 },
}]).postData;
assert.equal(batchOperationIndex(matchingBatch, '/wc/store/v1/cart/remove-item', 'synthetic-cart-key'), 0);
assert.equal(batchOperationIndex(matchingBatch, '/wc/store/v1/cart/update-item', 'synthetic-cart-key'), 1);
assert.equal(batchOperationIndex(matchingBatch, '/wc/store/v1/cart/remove-item', 'other-key'), -1);
assert.equal(batchOperationStatus([{ status: 207 }, { status: 403 }], 1), 403);
assert.equal(batchOperationStatus({ responses: [{ status: 201 }] }, 0), 201);
assert.equal(batchOperationStatus([{ body: {} }], 0), null);
assert.equal(isAllowedCartBatch({
  method: 'POST', url: `${origin}/wp-json/wc/store/v1/batch`,
  ...batch([{ method: 'POST', path: '/wc/store/v1/cart/update-item', body: { key: 'synthetic-cart-key', quantity: 2 }, headers: { nonce: 'synthetic-nonce' } }]),
  allowedCartKeys: allowedKeys,
}), false);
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
  { ...batch([removeBatch, removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch` }, // no multi-op batches
  { ...batch([{ ...removeBatch, path: '/wc/store/v1/checkout' }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, path: '/wc/store/v1/batch' }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, path: '/wc/store/v1/cart/remove-item?key=x' }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, method: 'DELETE' }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, body: { key: 'other-session-key' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, body: { key: 'synthetic-cart-key', order_id: 7 } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: { Authorization: 'secret' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: { Nonce: 'n', nonce: 'n' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: { Nonce: 'n', 'X-Extra': 'n' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: { NONCE: '' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: { Nonce: ['n'] } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([removeBatch], { validation: 'require-all-validate' }), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([removeBatch], { unexpected: true }), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, body: { key: 'synthetic-cart-key', quantity: 2 } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, data: undefined }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, data: { key: 'different-private-key' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, data: { key: 'synthetic-cart-key', extra: 'private-value' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, cache: 'default' }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, cache: 0 }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, internalExtra: 'private-value' }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: undefined }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([{ ...removeBatch, headers: { Nonce: 'n', nonce: 'n' } }]), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([removeBatch], { validation: 'normal' }), url: `${origin}/wp-json/wc/store/v1/batch` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?_locale=user` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?_locale=site&_locale=site` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?_locale%5B%5D=site` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?_locale=site&extra=x` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?%5Flocale=site` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?_locale=site&` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?_locale=site;extra=x` },
  { ...batch([removeBatch]), url: `${origin}/wp-json/wc/store/v1/batch?foo=bar` },
]) {
  assert.equal(isAllowedCartBatch({
    method: 'POST', contentType: attempt.contentType, postData: attempt.postData,
    url: attempt.url, allowedCartKeys: allowedKeys,
  }), false, `Unexpected batch allowed: ${attempt.url}`);
}
const mismatchShape={...removeBatch,data:{key:'another-sensitive-cart-key'}};
const mismatchInspection=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch`,...batch([mismatchShape]),allowedCartKeys:allowedKeys,
});
assert.equal(mismatchInspection.reason,'data-body-key-mismatch');
assert.equal(mismatchInspection.metadata.dataKeyType,'string');
assert.equal(mismatchInspection.metadata.bodyKeyType,'string');
assert.equal(mismatchInspection.metadata.dataBodyKeyMatch,false);
assert.equal(JSON.stringify(mismatchInspection.metadata).includes('another-sensitive-cart-key'),false);
const cacheInspection=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch`,...batch([{...removeBatch,cache:'default'}]),allowedCartKeys:allowedKeys,
});
assert.equal(cacheInspection.reason,'cache-policy');
assert.equal(cacheInspection.metadata.cacheType,'string');
const extraFieldInspection=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch`,
  ...batch([{...removeBatch,privateValue:'must-not-leak'}]),allowedCartKeys:allowedKeys,
});
assert.equal(extraFieldInspection.reason,'operation-fields');
assert(extraFieldInspection.metadata.operationFieldNames.includes('[unexpected]'));
assert.equal(JSON.stringify(extraFieldInspection.metadata).includes('must-not-leak'),false);
const combinedInspection=inspectCartBatch({
  method:'POST',
  url:`${origin}/wp-json/wc/store/v1/batch?_locale=user&private_query=sensitive`,
  ...batch([{...removeBatch,data:{key:'private-cart-key'},path:'/wc/store/v1/cart/update-item'}]),
  allowedCartKeys:allowedKeys,
});
assert(combinedInspection.reasons.includes('query-parameter-value'));
assert(combinedInspection.reasons.includes('query-parameter-name'));
assert(combinedInspection.reasons.includes('operation-path'));
assert(combinedInspection.reasons.includes('data-body-key-mismatch'));
assert.deepEqual(combinedInspection.metadata.queryParameterNames,['_locale','[unexpected]']);
assert.deepEqual(combinedInspection.metadata.queryParameterTypes,['string','string']);
assert(combinedInspection.metadata.operationFieldNames.includes('data'));
assert.equal(JSON.stringify(combinedInspection).includes('private-cart-key'),false);
assert.equal(JSON.stringify(combinedInspection).includes('sensitive'),false);
const duplicateNonceInspection=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch`,
  ...batch([{...removeBatch,headers:{Nonce:'one',nonce:'two'}}]),allowedCartKeys:allowedKeys,
});
assert(duplicateNonceInspection.reasons.includes('nonce-header-duplicate'));
assert(duplicateNonceInspection.reasons.includes('nonce-header-count'));
assert.deepEqual(duplicateNonceInspection.metadata.headerNames,['nonce','nonce']);
const effectiveMismatch=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch?_locale=site`,
  ...batch([removeBatch]),allowedCartKeys:allowedKeys,
  effectiveParams:{requests:[],_locale:'site'},
});
assert(effectiveMismatch.reasons.includes('effective-parameters'));
assert.deepEqual(effectiveMismatch.metadata.effectiveParameterTypes,['requests:array','_locale:string']);
const missingEffectiveLocale=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch?_locale=site`,
  ...batch([removeBatch]),allowedCartKeys:allowedKeys,
  effectiveParams:{requests:[removeBatch]},
});
assert(missingEffectiveLocale.reasons.includes('effective-locale-presence'));
const effectiveValidation=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch`,
  ...batch([removeBatch]),allowedCartKeys:allowedKeys,
  effectiveParams:{requests:[removeBatch],validation:'normal'},
});
assert.equal(effectiveValidation.allowed,true);
const duplicateJsonInspection=inspectCartBatch({
  method:'POST',url:`${origin}/wp-json/wc/store/v1/batch`,
  contentType:'application/json',
  postData:'{"requests":[],"requests":[{"method":"POST","path":"/wc/store/v1/cart/update-item","data":{"key":"private-a"},"body":{"key":"private-b"},"headers":{"nonce":"private"}}]}',
  allowedCartKeys:allowedKeys,
});
assert(duplicateJsonInspection.reasons.includes('duplicate-json-key'));
assert(duplicateJsonInspection.reasons.includes('operation-path'));
assert(duplicateJsonInspection.reasons.includes('data-body-key-mismatch'));
assert.equal(JSON.stringify(duplicateJsonInspection).includes('private'),false);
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
