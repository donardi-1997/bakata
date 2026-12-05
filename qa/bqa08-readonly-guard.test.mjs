import assert from 'node:assert/strict';
import { bqa08RouteLabel, classifyBqa08Request } from './bqa08-readonly-guard.mjs';

const origin = 'https://qa.bakata.store';
const check = (method, path, phase = 'inspect') => classifyBqa08Request({
  method,
  rawUrl: `${origin}${path}`,
  phase,
});

for (const [method, path, phase] of [
  ['GET', '/wp-admin/', 'authenticate'],
  ['GET', '/wp-admin/index.php', 'inspect'],
  ['GET', '/wp-admin/admin.php?page=bakata-intelligence', 'inspect'],
  ['GET', '/wp-login.php?redirect_to=https%3A%2F%2Fqa.bakata.store%2Fwp-admin%2F&reauth=1', 'authenticate'],
  ['GET', '/wp-admin/load-scripts.php?c=1&load%5B%5D=common&load%5B%5D=wp-a11y&ver=6.9&dir=ltr', 'inspect'],
  ['GET', '/wp-admin/load-scripts.php?c=1&load%5Bchunk_0%5D=common,wp-a11y,wp-hooks&ver=6.9', 'inspect'],
  ['GET', '/wp-content/plugins/bakata-core/assets/intelligence-admin.css?ver=1', 'inspect'],
  ['GET', '/wp-includes/js/wp-emoji-release.min.js?ver=6.9', 'inspect'],
  ['POST', '/wp-login.php', 'authenticate'],
  ['POST', '/wp-login.php?redirect_to=https%3A%2F%2Fqa.bakata.store%2Fwp-admin%2F&reauth=1', 'authenticate'],
]) {
  assert.equal(check(method, path, phase).allowed, true, `Expected safe request allowed: ${phase} ${method} ${path}`);
}

for (const [method, path, phase] of [
  ['POST', '/wp-login.php', 'inspect'],
  ['POST', '/wp-login.php?action=logout', 'authenticate'],
  ['POST', '/wp-admin/', 'authenticate'],
  ['POST', '/wp-admin/admin-post.php', 'authenticate'],
  ['PUT', '/wp-admin/admin.php?page=bakata-intelligence', 'inspect'],
  ['DELETE', '/wp-admin/options.php', 'inspect'],
  ['GET', '/wp-admin/admin-ajax.php?action=heartbeat', 'inspect'],
  ['GET', '/wp-admin/admin-post.php?action=logout', 'inspect'],
  ['GET', '/wp-admin/options.php', 'inspect'],
  ['GET', '/wp-admin/plugins.php?action=activate&plugin=x', 'inspect'],
  ['GET', '/wp-admin/admin.php?page=bakata-intelligence&action=clear', 'inspect'],
  ['GET', '/wp-admin/admin.php?page=bakata-intelligence&page=bakata-intelligence', 'inspect'],
  ['GET', '/wp-admin/admin.php?page=other-page', 'inspect'],
  ['GET', '/wp-login.php?action=logout', 'inspect'],
  ['GET', '/wp-admin/load-scripts.php?load%5B%5D=common&action=delete', 'inspect'],
  ['GET', '/wp-admin/load-scripts.php?load%5Bchunk_0%5D=common%2F..%2Fadmin.php', 'inspect'],
  ['GET', '/wp-admin/load-styles.php?ver=1&ver=2', 'inspect'],
  ['GET', '/wp-json/wp/v2/users', 'inspect'],
  ['GET', '/shop/', 'inspect'],
  ['HEAD', '/wp-admin/', 'inspect'],
]) {
  const decision = check(method, path, phase);
  assert.equal(decision.allowed, false, `Unexpected request allowed: ${phase} ${method} ${path}`);
  assert(decision.reason, 'Rejected request must have a sanitized reason');
}

for (const url of [
  'https://attacker.example/wp-admin/',
  'http://qa.bakata.store/wp-admin/',
  'https://qa.bakata.store.evil.invalid/wp-admin/',
  'https://user:secret@qa.bakata.store/wp-admin/',
]) {
  assert.notEqual(classifyBqa08Request({ method: 'GET', rawUrl: url, phase: 'inspect' }).allowed, true);
}
assert.equal(classifyBqa08Request({ method: 'GET', rawUrl: 'not-a-url', phase: 'inspect' }).reason, 'invalid-url');
assert.equal(bqa08RouteLabel(`${origin}/wp-admin/admin.php?page=bakata-intelligence&token=sensitive`), 'intelligence');
assert.equal(JSON.stringify(check('GET', '/wp-admin/admin.php?page=private-customer-data')).includes('private-customer-data'), false);

console.log('BQA-08 request guard passed: explicit admin reads and login phase only; writes, external traffic, action GETs, and unreviewed routes denied.');
