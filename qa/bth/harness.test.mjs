import test from 'node:test';
import assert from 'node:assert/strict';
import {loopbackBase, runCases} from './harness.mjs';

test('only fixed loopback targets', () => {
  assert.equal(loopbackBase('http://127.0.0.1:18081/').port, '18081');
  for (const url of ['https://bakata.store/', 'http://localhost:18081/',
    'http://127.0.0.1:8080/', 'http://127.0.0.1:18081/?x=1',
    'http://user@127.0.0.1:18081/', 'http://127.0.0.1:18081/path']) {
    assert.throws(() => loopbackBase(url));
  }
});

test('parallel contexts are distinct and closed even on failure', async () => {
  const made = [], closed = [];
  const browser = {newContext: async () => {
    const id = made.length;
    made.push(id);
    return {route:async()=>{}, newPage:async()=>({id}), close:async()=>closed.push(id)};
  }};
  const results = await runCases(browser, loopbackBase('http://127.0.0.1:18081/'), [
    {name:'one',width:320,test:async page=>assert.equal(page.id,0)},
    {name:'two',width:1440,test:async()=>{throw Error('fixture failure')}},
  ]);
  assert.deepEqual(results,[{name:'one',status:'success'},{name:'two',status:'failure'}]);
  assert.deepEqual(closed.sort(),[0,1]);
});
