import test from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { makeRelay } from './relay.mjs';

test('relay transfers bytes both ways and closes', {timeout:5000}, async () => {
  const relay = makeRelay(() => spawn(process.execPath, ['-e','process.stdin.pipe(process.stdout)'],
    {stdio:['pipe','pipe','ignore']}));
  try {
    relay.server.listen(0,'127.0.0.1');
    await once(relay.server,'listening');
    const client = net.createConnection({host:'127.0.0.1',port:relay.server.address().port});
    const chunks = [];
    client.on('data', chunk => chunks.push(chunk));
    await once(client,'connect');
    client.end('synthetic relay fixture');
    await once(client,'end');
    assert.equal(Buffer.concat(chunks).toString(),'synthetic relay fixture');
  } finally {
    relay.shutdown();
  }
});
