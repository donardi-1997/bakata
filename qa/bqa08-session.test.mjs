import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';
import { chromium } from 'playwright';
import { createBqa08Session, validBqa08LoginForm } from './bqa08-session.mjs';
import { installBqa08Transport } from './bqa08-transport.mjs';
import { waitForBqa08FinalDocument } from './bqa08-final-document.mjs';

const secret = 'synthetic-fixture-only';
const fakeRequest = body => ({
  method: () => 'POST', isNavigationRequest: () => true,
  url: () => 'http://127.0.0.1:1234/wp-login.php',
  headers: () => ({ 'content-type': 'application/x-www-form-urlencoded' }),
  postData: () => body,
});
const valid = `log=fixture&pwd=${secret}&wp-submit=Login&testcookie=1&redirect_to=%2Fwp-admin%2F`;
assert.equal(validBqa08LoginForm(fakeRequest(valid), 'http://127.0.0.1:1234'), true);
for (const body of [
  `${valid}&pwd=duplicate`, `${valid}&action=delete`, valid.replace('testcookie=1', 'testcookie=0'),
  valid.replace('%2Fwp-admin%2F', 'https%3A%2F%2Fevil.invalid%2F'),
  valid.replace('%2Fwp-admin%2F', '%2Fwp-admin%2Fplugins.php%3Faction%3Dactivate'),
  `${valid}&broken=%ZZ`, 'log=x&pwd=x',
]) assert.equal(validBqa08LoginForm(fakeRequest(body), 'http://127.0.0.1:1234'), false);

let posts = 0;
let authenticatedReads = 0;
let expired = false;
let expiryRedirects = 0;
const server = http.createServer((req, res) => {
  if (req.url === '/wp-login.php' && req.method === 'GET') {
    res.writeHead(200, { 'content-type': 'text/html' }).end(
      `<form method="post"><input name="log" value="fixture"><input name="pwd" value="${secret}"><input name="testcookie" value="1"><input name="redirect_to" value="/wp-admin/"><button name="wp-submit" value="Login">Login</button></form>`);
  } else if (req.url === '/wp-login.php' && req.method === 'POST') {
    posts++;
    req.resume();
    res.writeHead(302, { location: '/wp-admin/', 'set-cookie': 'fixture_auth=synthetic; Path=/' }).end();
  } else if (req.url === '/wp-admin/' && req.method === 'GET') {
    if (expired) {
      expiryRedirects++;
      res.writeHead(302, { location: '/wp-login.php' }).end();
      return;
    }
    if (req.headers.cookie?.includes('fixture_auth=synthetic')) authenticatedReads++;
    res.writeHead(200, { 'content-type': 'text/html' }).end('<div id="dashboard">fixture dashboard</div>');
  } else {
    res.writeHead(404).end();
  }
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const origin = `http://127.0.0.1:${server.address().port}`;
const session = createBqa08Session({
  origin,
  classifyBase: ({ method, rawUrl, phase }) => {
    const url = new URL(rawUrl);
    const allowed = url.origin === origin && (
      method === 'GET' && ['/wp-login.php', '/wp-admin/'].includes(url.pathname)
      || phase === 'authenticate' && method === 'POST' && url.pathname === '/wp-login.php');
    return { allowed, route: 'fixture', reason: allowed ? null : 'not-allowlisted' };
  },
});
let browser;
try {
  session.begin();
  assert.throws(() => session.transitionToInspect(), /in flight/);
  session.end();
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const blocked = [];
  let onBlock = () => {};
  await installBqa08Transport(context, {
    haltOnBlocked: false, // Exercise malformed and valid forms in this fixture; halt has a separate test.
    classify: request => session.classify(request),
    onStart: () => session.begin(),
    onEnd: () => session.end(),
    onBlocked: (_req, decision) => { blocked.push(decision.reason); onBlock(decision.reason); },
    onAllowed: () => {},
  });
  let page = await context.newPage();
  await page.goto(`${origin}/wp-login.php`);
  await page.evaluate(() => {
    const field = document.createElement('input');
    field.name = 'action';
    field.value = 'delete';
    document.querySelector('form').append(field);
  });
  const badForm = new Promise(resolve => { onBlock = reason => { if (reason === 'login-form-blocked') resolve(); }; });
  await page.locator('button').click({ noWaitAfter: true });
  await badForm;
  onBlock = () => {};
  assert.equal(posts, 0);
  await page.close();
  page = await context.newPage();
  await page.goto(`${origin}/wp-login.php`);
  const reached = page.waitForURL(`${origin}/wp-admin/`);
  await page.locator('button').click();
  await reached;
  assert.equal(posts, 1);
  assert.equal(authenticatedReads, 1);
  session.transitionToInspect();
  assert.equal(session.phase, 'inspect');
  assert.throws(() => session.transitionToInspect(), /irreversible/);
  await page.goto(`${origin}/wp-admin/`);
  assert.equal(authenticatedReads, 2);
  expired = true;
  await page.goto(`${origin}/wp-admin/`);
  await waitForBqa08FinalDocument(page);
  assert.equal(page.url(), `${origin}/wp-login.php`);
  assert.equal(expiryRedirects, 1);
  const result = await page.evaluate(async () => {
    try { await fetch('/wp-login.php', { method: 'POST', body: 'synthetic' }); return 'sent'; }
    catch { return 'blocked'; }
  });
  assert.equal(result, 'blocked');
  assert.equal(posts, 1);
  assert(blocked.includes('not-allowlisted'));
  assert.equal(JSON.stringify(blocked).includes(secret), false);
  await context.close();
  console.log('Local session integration: synthetic login, authenticated read, expired-session redirect, irreversible read-only phase and denied POST.');
} finally {
  if (browser) await browser.close();
  await new Promise(resolve => server.close(resolve));
}
