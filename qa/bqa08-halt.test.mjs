import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';
import { mkdtemp, readFile, unlink, rmdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';
import { installBqa08Transport } from './bqa08-transport.mjs';
import { writeBqa08BlockedReport } from './bqa08-block-report.mjs';
import { bqa08ExitCode } from './bqa08-outcome.mjs';

const hits = [];
let slowResponse;
let markSlow;
const slowStarted = new Promise(resolve => { markSlow = resolve; });
const server = http.createServer((req, res) => {
  hits.push(req.url);
  if (req.url === '/slow') {
    slowResponse = res;
    markSlow();
  } else {
    res.writeHead(200, { 'content-type': 'text/html' }).end('<!doctype html><title>fixture</title>');
  }
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const origin = `http://127.0.0.1:${server.address().port}`;
const dir = await mkdtemp(join(tmpdir(), 'bqa08-halt-'));
let browser;
try {
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ serviceWorkers: 'block' });
  let blocked = 0;
  const transport = await installBqa08Transport(context, {
    classify: request => {
      const url = new URL(request.url());
      const allowed = url.origin === origin && request.method() === 'GET'
        && ['/safe', '/slow', '/later'].includes(url.pathname);
      return { allowed, route: 'fixture', reason: allowed ? null : 'not-allowlisted' };
    },
    onBlocked: () => { blocked++; },
    onAllowed: () => {},
  });
  const page = await context.newPage();
  await page.goto(`${origin}/safe`);
  await page.evaluate(() => {
    window.slowFixture = fetch('/slow').then(() => 'sent', () => 'blocked');
  });
  await slowStarted;
  assert.equal(await page.evaluate(async () => {
    try { await fetch('/forbidden?token=synthetic-secret'); return 'sent'; }
    catch { return 'blocked'; }
  }), 'blocked');
  assert.equal(transport.stopped, true);
  assert.equal(blocked, 1);
  slowResponse.writeHead(302, { location: '/later' }).end();
  assert.equal(await page.evaluate(() => window.slowFixture), 'blocked');
  assert.equal(await page.evaluate(async () => {
    try { await fetch('/later'); return 'sent'; } catch { return 'blocked'; }
  }), 'blocked');
  assert.deepEqual(hits, ['/safe', '/slow']);

  await writeBqa08BlockedReport(dir);
  const text = await readFile(join(dir, 'report.json'), 'utf8');
  const report = JSON.parse(text);
  assert.equal(report.status, 'BLOCKED');
  assert.equal(bqa08ExitCode(report.summary), 2);
  for (const value of ['synthetic-secret', 'token=', origin, '/forbidden', '/later']) {
    assert.equal(text.includes(value), false);
  }
  await context.close();
  console.log('Fail-closed integration: first forbidden request latched stop; in-flight redirect and subsequent allowed URL never reached server; BLOCKED report contains no request data.');
} finally {
  if (browser) await browser.close();
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
  await unlink(join(dir, 'report.json')).catch(() => {});
  await rmdir(dir);
}
