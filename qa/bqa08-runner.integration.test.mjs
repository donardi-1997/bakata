import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';
import { mkdtemp, mkdir, readFile, rename, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawn } from 'node:child_process';

const here = dirname(fileURLToPath(import.meta.url));
const marker = 'synthetic-private-marker';
for (const scenario of ['expired', 'unexpected']) {
  let signedIn = false;
  let dashboardReads = 0;
  const received = [];
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    received.push(`${req.method} ${url.pathname}`);
    if (url.pathname === '/wp-login.php' && req.method === 'GET') {
      const autoLogin = signedIn ? '' : "<script>document.querySelector('form').requestSubmit(document.querySelector('button'))</script>";
      res.writeHead(200, { 'content-type': 'text/html' }).end(`<!doctype html>
        <form method="post" action="/wp-login.php">
          <input name="log" value="fixture"><input name="pwd" value="${marker}">
          <input name="testcookie" value="1"><input name="redirect_to" value="/wp-admin/">
          <button name="wp-submit" value="Login">Login</button>
        </form>${autoLogin}`);
    } else if (url.pathname === '/wp-login.php' && req.method === 'POST') {
      req.resume();
      signedIn = true;
      res.writeHead(302, { location: '/wp-admin/', 'set-cookie': 'fixture_auth=synthetic; Path=/' }).end();
    } else if (url.pathname === '/wp-admin/' && req.method === 'GET') {
      if (!signedIn || !req.headers.cookie?.includes('fixture_auth=synthetic')) {
        res.writeHead(302, { location: '/wp-login.php' }).end();
      } else if (++dashboardReads > 1 && scenario === 'expired') {
        res.writeHead(302, { location: '/wp-login.php' }).end();
      } else {
        const unexpected = dashboardReads > 1 && scenario === 'unexpected'
          ? `<script>fetch('/forbidden?token=${marker}').catch(()=>{})</script>` : '';
        res.writeHead(200, { 'content-type': 'text/html' }).end(`<!doctype html>
          <div id="wpadminbar"></div><div id="adminmenu">
          <a href="/wp-admin/admin.php?page=bakata-intelligence">Intelligence</a></div>
          <div id="wpbody-content"><h1>Dashboard</h1></div>${unexpected}`);
      }
    } else {
      res.writeHead(404).end();
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const root = await mkdtemp(join(tmpdir(), 'bqa08-runner-'));
  const profile = join(root, 'profile');
  const reportDir = join(root, 'report');
  await Promise.all([mkdir(profile), mkdir(reportDir)]);
  let child;
  try {
    child = spawn(process.execPath, [
      '--no-warnings', '--experimental-loader', pathToFileURL(join(here, 'bqa08-runner-fixture-loader.mjs')).href,
      join(here, 'bqa08-admin-inspect.mjs'), `--profile-dir=${profile}`, `--report-dir=${reportDir}`,
    ], {
      cwd: here,
      env: { ...process.env, BQA08_FIXTURE_PORT: String(server.address().port),
        BAKATA_QA_HTTP_USER: 'qa-review', BAKATA_QA_HTTP_PASSWORD: 'synthetic-fixture-password' },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let output = '';
    child.stdout.on('data', chunk => {
      output += chunk;
      if (output.includes('FIXTURE_READY') && !child.stdin.destroyed) child.stdin.end('\n');
    });
    child.stderr.on('data', chunk => { output += chunk; });
    const timer = setTimeout(() => child.kill(), 45000);
    const [code, signal] = await once(child, 'exit');
    clearTimeout(timer);
    assert.equal(signal, null, `Fixture did not finish (${scenario}).`);
    assert.equal(code, 2, `Blocked fixture did not return the BLOCKED exit code (${scenario}).`);
    const text = await readFile(join(reportDir, 'report.json'), 'utf8')
      .catch(() => { throw new Error(`No report (${scenario}); child output: ${output}`); });
    const report = JSON.parse(text);
    assert(report.status === 'BLOCKED' || report.summary.blocked > 0, `Missing BLOCKED outcome (${scenario}).`);
    if (scenario === 'expired') {
      assert(report.cases.some(item => item.status === 'BLOCKED' && item.redirect === 'login-required'));
    } else {
      assert.equal(report.reason, 'unexpected-traffic');
    }
    assert.equal(received.includes('GET /forbidden'), false);
    assert.equal(received.includes('GET /wp-admin/admin.php'), false);
    assert.equal(text.includes(marker), false);
    assert.equal(output.includes(marker), false);
    assert.equal(text.includes('fixture_auth'), false);
    await rename(profile, join(root, 'closed-profile'));
    console.log(`Full runner loopback fixture ${scenario}: nonzero exit, BLOCKED report, no forbidden or Intelligence request, synthetic values absent.`);
  } finally {
    if (child && child.exitCode === null && child.signalCode === null) child.kill();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    await rm(root, { recursive: true, force: true });
  }
}
