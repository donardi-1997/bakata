import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';
import { chromium } from 'playwright';
import { installBqa08Transport } from './bqa08-transport.mjs';

const hits = [];
const upgrades = [];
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
        && (request.method() === 'GET' && ['/safe', '/external', '/internal'].includes(url.pathname)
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
  await page.evaluate(() => new Promise(resolve => {
    const ws = new WebSocket(`ws://${location.host}/socket`);
    ws.addEventListener('close', () => resolve());
    ws.addEventListener('error', () => resolve());
  }));
  assert.deepEqual(upgrades, []);
  assert.equal(hits.some(hit => hit.startsWith('destination:')), false);
  assert.equal(hits.includes('source:GET:/forbidden'), false);
  assert.equal(blocked.filter(reason => reason === 'redirect-blocked').length, 3);
  assert(blocked.includes('websocket-blocked'));
  assert(blocked.includes('not-allowlisted'));
  await context.close();
  console.log('Local transport integration: 200 allowed; 301, 302 and 307 stopped before destination; WebSocket handshake never reached server.');
} finally {
  if (browser) await browser.close();
  await Promise.all([
    new Promise(resolve => source.close(resolve)),
    new Promise(resolve => destination.close(resolve)),
  ]);
}
