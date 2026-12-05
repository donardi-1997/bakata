// Do not inspect the temporary document used to implement a guarded redirect.
export async function waitForBqa08FinalDocument(page) {
  const handle = await page.waitForFunction(() =>
    document.readyState !== 'loading' && !document.querySelector('meta[name="bqa08-redirect-transition"]'),
  null, { timeout: 30000 });
  await handle.dispose();
}
