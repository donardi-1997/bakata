import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';
import { chromium } from 'playwright';
import { installBqa08Transport } from './bqa08-transport.mjs';

const hits = [];
const upgrades = [];
let intermediateCookieObserved = false;
const destination = http.createServer((req, res) => {
  hits.push(`destination:${req.method}:${req.url}`);
  res.end('unexpected');
});
destination.on('upgrade', (req, socket) => { upgrades.push('destination'); socket.destroy(); });
destination.listen(0, '127.0.0.1');
await once(destination, 'listening');
const destinationOrigin = `http://127.0.0.1:${destination.address().port}`;

const source = http.createServer((req, res) => {
  hits.push(`source:${req.method}:${req.url}`);
  if (req.url === '/external') {
    res.writeHead(302, { location: `${destinationOrigin}/forbidden` }).end();
  } else if (req.url === '/internal') {
    res.writeHead(301, { location: '/forbidden' }).end();
  } else if (req.url === '/preserve-post') {
    res.writeHead(307, { location: `${destinationOrigin}/write` }).end();
  } else if (req.url === '/chain-start') {
    res.writeHead(302, { location: '/chain-middle', 'set-cookie': 'fixture_session=synthetic; Path=/' }).end();
  } else if (req.url === '/chain-middle') {
    intermediateCookieObserved = req.headers.cookie?.includes('fixture_session=synthetic') === true;
    res.writeHead(307, { location: '/chain-end' }).end();
  } else if (req.url === '/chain-end') {
    res.writeHead(200, { 'content-type': 'text/plain' }).end('safe chain');
  } else if (req.url === '/chain-escape') {
    res.writeHead(302, { location: '/external' }).end();
  } else if (req.url === '/loop') {
    res.writeHead(302, { location: '/loop' }).end();
  } else {
    res.writeHead(200, { 'content-type': 'text/html' }).end('<!doctype html><title>safe fixture</title>');
  }
});
source.on('upgrade', (req, socket) => { upgrades.push('source'); socket.destroy(); });
source.listen(0, '127.0.0.1');
await once(source, 'listening');
const origin = `http://127.0.0.1:${source.address().port}`;
let browser;
try {
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const blocked = [];
  await installBqa08Transport(context, {
    classify: request => {
      const url = new URL(request.url());
      const allowed = url.origin === origin
        && (request.method() === 'GET' && ['/safe', '/external', '/internal', '/chain-start',
          '/chain-middle', '/chain-end', '/chain-escape', '/loop'].includes(url.pathname)
          || request.method() === 'POST' && url.pathname === '/preserve-post');
      return { allowed, route: 'fixture', reason: allowed ? null : 'not-allowlisted' };
    },
    onBlocked: (_request, decision) => blocked.push(decision.reason),
    onAllowed: () => {},
  });
  const page = await context.newPage();
  assert.equal((await page.goto(`${origin}/safe`)).status(), 200);
  for (const path of ['/external', '/internal']) {
    const redirectPage = await context.newPage();
    await assert.rejects(redirectPage.goto(`${origin}${path}`));
    await redirectPage.close();
  }
  assert.equal(await page.evaluate(async () => {
    try { await fetch('/preserve-post', { method: 'POST', body: 'synthetic' }); return 'unexpected'; }
    catch { return 'blocked'; }
  }), 'blocked');
  assert.equal(await page.evaluate(async target => {
    try { await fetch(target); return 'unexpected'; } catch { return 'blocked'; }
  }, `${destinationOrigin}/direct`), 'blocked');
  assert.equal(await page.evaluate(async () => (await fetch('/chain-start')).text()), 'safe chain');
  assert.deepEqual(hits.filter(hit => hit.includes('/chain-') && !hit.includes('/chain-escape')), [
    'source:GET:/chain-start', 'source:GET:/chain-middle', 'source:GET:/chain-end',
  ]);
  assert.equal(intermediateCookieObserved, true);
  for (const path of ['/external', '/internal', '/chain-escape', '/loop']) {
    assert.equal(await page.evaluate(async path => {
      try { await fetch(path); return 'unexpected'; } catch { return 'blocked'; }
    }, path), 'blocked');
  }
  await page.evaluate(() => new Promise(resolve => {
    const ws = new WebSocket(`ws://${location.host}/socket`);
    ws.addEventListener('close', () => resolve());
    ws.addEventListener('error', () => resolve());
  }));
  assert.deepEqual(upgrades, []);
  assert.equal(hits.some(hit => hit.startsWith('destination:')), false);
  assert.equal(hits.includes('source:GET:/forbidden'), false);
  assert.equal(blocked.filter(reason => reason === 'redirect-blocked').length, 3);
  assert.equal(blocked.filter(reason => reason === 'redirect-origin-blocked').length, 2);
  assert(blocked.includes('redirect-destination-blocked'));
  assert(blocked.includes('redirect-limit'));
  assert.equal(hits.filter(hit => hit === 'source:GET:/loop').length, 6);
  assert(blocked.includes('websocket-blocked'));
  assert(blocked.includes('not-allowlisted'));
  await context.close();
  console.log('Local transport integration: allowed GET chain followed; forbidden hops, loops, navigation and POST redirects blocked; WebSocket handshake never reached server.');
} finally {
  if (browser) await browser.close();
  await Promise.all([
    new Promise(resolve => source.close(resolve)),
    new Promise(resolve => destination.close(resolve)),
  ]);
}
