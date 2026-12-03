import assert from 'node:assert/strict';
import { bqa08ExitCode } from './bqa08-outcome.mjs';

assert.equal(bqa08ExitCode({ total: 2, passed: 2, failed: 0, blocked: 0 }), 0);
assert.equal(bqa08ExitCode({ total: 2, passed: 1, failed: 0, blocked: 1 }), 2);
assert.equal(bqa08ExitCode({ total: 2, passed: 0, failed: 1, blocked: 1 }), 1);
assert.equal(bqa08ExitCode({ total: 0, passed: 0, failed: 0, blocked: 0 }), 2);
assert.equal(bqa08ExitCode({ total: 1, passed: 0, failed: 0, blocked: 0 }), 2);
console.log('BQA-08 outcome: only complete PASS exits successfully.');
