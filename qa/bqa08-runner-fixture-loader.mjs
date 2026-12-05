// Offline test loader. It only accepts an explicit loopback TCP port and changes
// source in this child process; the published live entry point remains disabled.
import { basename } from 'node:path';
import { fileURLToPath } from 'node:url';

function replaceOnce(source, oldText, newText) {
  if (source.split(oldText).length !== 2) throw new Error('Fixture source did not match expected runner.');
  return source.replace(oldText, newText);
}

export async function load(url, context, nextLoad) {
  const result = await nextLoad(url, context);
  if (!url.startsWith('file:')) return result;
  const name = basename(fileURLToPath(url));
  if (!['bqa08-admin-inspect.mjs', 'bqa08-readonly-guard.mjs'].includes(name)) return result;
  const port = process.env.BQA08_FIXTURE_PORT;
  if (!/^\d{1,5}$/.test(port ?? '') || Number(port) < 1 || Number(port) > 65535) {
    throw new Error('Fixture must use a loopback TCP port.');
  }
  let source = String(result.source);
  source = replaceOnce(source, "const ORIGIN = 'https://qa.bakata.store';", `const ORIGIN = 'http://127.0.0.1:${port}';`);
  if (name === 'bqa08-admin-inspect.mjs') {
    source = replaceOnce(source, "throw new Error('BQA-08 live execution disabled pending network hardening.');", '// Offline loopback fixture only.');
    source = replaceOnce(source, 'headless: false,', "headless: true,\n    args: ['--disable-background-networking', '--disable-component-update', '--disable-sync'],");
    source = replaceOnce(source, "const readline = createInterface({ input: process.stdin, output: process.stdout });",
      "await page.waitForSelector('#adminmenu'); const readline = createInterface({ input: process.stdin, output: process.stdout }); console.log('FIXTURE_READY'); if (process.env.BQA08_FIXTURE_CRASH === 'yes') { const cdp = await page.context().newCDPSession(page); setTimeout(() => { void cdp.send('Browser.crash').catch(() => {}); }, 250); }");
  }
  return { ...result, source };
}
