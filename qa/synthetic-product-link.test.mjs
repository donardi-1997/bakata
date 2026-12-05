import assert from 'node:assert/strict';
import { syntheticProductLinkSelector } from './synthetic-product-link.mjs';

const selector=syntheticProductLinkSelector('qa-organizador-sintetico');
assert.equal(selector,'a[href*="/product/qa-organizador-sintetico/"]');
assert.match(selector,/href/);
assert.doesNotMatch(selector,/name|Placeholder|\[QA\]/);
assert.throws(()=>syntheticProductLinkSelector('unrelated-product'),/Unknown synthetic product slug/);

console.log('Synthetic product link selector regression passed: stable allowlisted URL selector, independent of composed accessible names.');
