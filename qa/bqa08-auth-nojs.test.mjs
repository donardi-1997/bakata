import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';
import { chromium } from 'playwright';

const hits = [];
const server = http.createServer((req, res) => {
  hits.push(`${req.method} ${req.url}`);
  if (req.url === '/start') {
    res.writeHead(200, { 'content-type': 'text/html' }).end(
      '<!doctype html><meta http-equiv="refresh" content="0;url=/wp-login.php">');
  } else if (req.url === '/wp-login.php' && req.method === 'GET') {
    res.writeHead(200, { 'content-type': 'text/html' }).end(`<!doctype html>
      <form method="post" action="/wp-login.php">
        <input name="log" value="fixture"><input name="pwd" value="fixture">
        <button onclick="this.form.action='/unsafe'">Login</button>
      </form><script>
        fetch('/unsafe').catch(()=>{});
        document.querySelector('form').requestSubmit();
      </script>`);
  } else if (req.url === '/wp-login.php' && req.method === 'POST') {
    req.resume();
    res.writeHead(200, { 'content-type': 'text/html' }).end('<!doctype html><title>Authenticated fixture</title>');
  } else {
    res.writeHead(404).end();
  }
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const origin = `http://127.0.0.1:${server.address().port}`;
let browser;
try {
  browser = await chromium.launch({ headless: true, args: ['--disable-background-networking'] });
  const context = await browser.newContext({ javaScriptEnabled: false, serviceWorkers: 'block' });
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    return url.origin === origin ? route.continue() : route.abort('blockedbyclient');
  });
  const page = await context.newPage();
  const login = page.waitForURL(`${origin}/wp-login.php`, { waitUntil: 'load' });
  await page.goto(`${origin}/start`).catch(() => {});
  await login;
  assert.equal(hits.includes('GET /unsafe'), false);
  assert.equal(hits.includes('POST /wp-login.php'), false);
  await page.addScriptTag({ content: 'window.bqa08Injected = true;' });
  assert.equal(await page.evaluate(() => window.bqa08Injected === true), false);
  assert.equal(await page.evaluate(() => 2 + 2), 4);
  const response = page.waitForResponse(response =>
    response.url() === `${origin}/wp-login.php` && response.request().method() === 'POST');
  await page.locator('button').click();
  assert.equal((await response).status(), 200);
  assert.equal(hits.filter(item => item === 'POST /wp-login.php').length, 1);
  assert.equal(hits.some(item => item.includes('/unsafe')), false);
  await context.close();
  console.log('No-JavaScript auth fixture: meta navigation and native form click work; page scripts and injected script do not execute.');
} finally {
  if (browser) await browser.close();
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
}
