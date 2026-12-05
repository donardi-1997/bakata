import assert from 'node:assert/strict';

export function loopbackBase(value) {
  const url = new URL(value);
  assert.equal(url.protocol, 'http:');
  assert.equal(url.hostname, '127.0.0.1');
  assert(['18081', '18082'].includes(url.port));
  assert.equal(url.pathname, '/');
  assert(!url.username && !url.password && !url.search && !url.hash);
  return url;
}

export async function isolatedCase(browser, base, width, test) {
  const context = await browser.newContext({
    viewport: { width, height: 900 }, locale: 'es-CO',
    reducedMotion: 'reduce', serviceWorkers: 'block',
  });
  try {
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      return url.origin === base.origin ? route.continue() : route.abort();
    });
    const page = await context.newPage();
    return await test(page, context);
  } finally {
    await context.close();
  }
}

export async function runCases(browser, base, cases) {
  // Two isolated contexts per worker, read-only scenarios only.
  assert(cases.length > 0 && cases.length <= 8);
  const results = [];
  for (let i = 0; i < cases.length; i += 2) {
    const batch = cases.slice(i, i + 2);
    const settled = await Promise.allSettled(batch.map(c =>
      isolatedCase(browser, base, c.width, c.test)));
    for (let j = 0; j < settled.length; j++) {
      const outcome = settled[j];
      results.push({name: batch[j].name, status: outcome.status === 'fulfilled' ? 'success' : 'failure'});
    }
  }
  return results;
}
