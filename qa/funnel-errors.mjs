import assert from 'node:assert/strict';

// Read diagnostics only after an actual error has been observed. Passing
// innerText() directly as the assert message waits even on the success path.
export async function assertNoCheckoutErrors(errors) {
  const count = await errors.count();
  if (count !== 0) {
    const message = await errors.first().innerText({ timeout: 2000 })
      .catch(() => 'checkout error');
    assert.equal(count, 0, message);
  }
}
