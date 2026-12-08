import assert from 'node:assert/strict';
import { test } from 'node:test';
import { runCartViewports } from './cart-viewports.mjs';

test('bounded parallel cart contexts join and preserve every outcome', async()=>{
  let active=0, peak=0;
  const called=[];
  const result=await runCartViewports(async width=>{
    called.push(width);active++;peak=Math.max(peak,active);
    try {
      await new Promise(resolve=>setImmediate(resolve));
      if(width===320)throw new Error('synthetic context failure');
      return width;
    } finally {active--;}
  },2);
  assert.deepEqual(called,[320,768,1440]);
  assert.equal(peak,2);
  assert.equal(active,0);
  assert.deepEqual(result.map(x=>x.status),['rejected','fulfilled','fulfilled']);
  assert.deepEqual(result.slice(1).map(x=>x.value),[768,1440]);
});

test('sequential default and invalid concurrency',async()=>{
  const called=[];
  await runCartViewports(width=>called.push(width));
  assert.deepEqual(called,[320,768,1440]);
  await assert.rejects(runCartViewports(()=>{},3),TypeError);
});
