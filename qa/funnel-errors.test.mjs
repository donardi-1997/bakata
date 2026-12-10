import assert from 'node:assert/strict';
import test from 'node:test';
import { assertNoCheckoutErrors } from './funnel-errors.mjs';

test('no error never requests a nonexistent locator or waits for text', async () => {
  let reads = 0;
  await assertNoCheckoutErrors({
    count: async () => 0,
    first: () => { reads += 1; throw Error('unexpected locator read'); },
  });
  assert.equal(reads, 0);
});

test('a real error still fails with its diagnostic text', async () => {
  let reads = 0;
  await assert.rejects(assertNoCheckoutErrors({
    count: async () => 2,
    first: () => ({
      innerText: async options => {
        reads += 1;
        assert.deepEqual(options, { timeout: 2000 });
        return 'Synthetic checkout error';
      },
    }),
  }), error => error instanceof assert.AssertionError &&
    error.actual === 2 && error.expected === 0 &&
    error.message.includes('Synthetic checkout error'));
  assert.equal(reads, 1);
});

test('an error disappearing during diagnostic read still fails closed', async () => {
  await assert.rejects(assertNoCheckoutErrors({
    count: async () => 1,
    first: () => ({
      innerText: async () => { throw Error('locator detached'); },
    }),
  }), error => error instanceof assert.AssertionError &&
    error.actual === 1 && error.message.includes('checkout error'));
});

test('locator count failure is not treated as a passing checkout', async () => {
  await assert.rejects(assertNoCheckoutErrors({
    count: async () => { throw Error('browser disconnected'); },
  }), /browser disconnected/);
});
