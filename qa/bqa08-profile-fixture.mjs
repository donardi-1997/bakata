import assert from 'node:assert/strict';
import { access } from 'node:fs/promises';
import { basename, isAbsolute, join } from 'node:path';
import { chromium } from 'playwright';

const profile = process.argv[2];
assert(profile && isAbsolute(profile) && basename(profile) === 'profile', 'A local fixture profile is required.');
const context = await chromium.launchPersistentContext(profile, {
  headless: true,
  serviceWorkers: 'block',
  args: ['--disable-background-networking', '--disable-component-update', '--disable-sync', '--no-first-run'],
});
try {
  await context.route('**/*', route => route.abort('blockedbyclient'));
  await context.addCookies([{
    name: 'bqa08_synthetic',
    value: 'fixture-only',
    domain: '127.0.0.1',
    path: '/',
    expires: Math.floor(Date.now() / 1000) + 3600,
  }]);
  const page = context.pages()[0] ?? await context.newPage();
  await page.setContent('<!doctype html><title>Offline fixture</title>');
} finally {
  await context.close();
}
await access(join(profile, 'Default', 'Network', 'Cookies'));
console.log('Chromium persistent fixture created and closed without navigating to a site.');
