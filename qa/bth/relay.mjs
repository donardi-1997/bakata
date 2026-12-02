import net from 'node:net';
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

export function makeRelay(open) {
  const sockets = new Set();
  const server = net.createServer({allowHalfOpen:true}, socket => {
    if (sockets.size >= 32) {
      socket.destroy();
      return;
    }
    sockets.add(socket);
    const child = open();
    const close = () => {
      sockets.delete(socket);
      socket.destroy();
      if (child.exitCode === null && child.signalCode === null) child.kill();
    };
    socket.setTimeout(30000, close);
    socket.on('error', close);
    socket.on('close', close);
    child.on('error', close);
    child.stdin.on('error', close);
    child.stdout.on('error', close);
    child.on('close', code => {
      if (code !== 0) close();
      else socket.end();
    });
    socket.pipe(child.stdin);
    child.stdout.pipe(socket);
  });
  return {server, shutdown() {
    for (const socket of sockets) socket.destroy();
    server.close();
  }};
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  assert.equal(process.env.BTH_FIXTURE, '1');
  assert.equal(process.env.RUNNER_ENVIRONMENT, 'github-hosted');
  const [port, cid] = process.argv.slice(2);
  assert(['18081','18082'].includes(port));
  assert(/^[a-f0-9]{64}$/.test(cid));
  const php = readFileSync(new URL('./relay.php', import.meta.url), 'utf8').replace(/^<\?php\s*/, '');
  const relay = makeRelay(() => spawn('docker', ['exec','-i','--user','33:33',cid,'php','-r',php],
    {stdio:['pipe','pipe','ignore']}));
  relay.server.on('error', () => { console.error('BTH relay bind failed'); process.exitCode=1; });
  relay.server.listen(Number(port), '127.0.0.1', () => console.log('BTH relay ready ' + port));
  for (const signal of ['SIGTERM','SIGINT']) process.once(signal, () => relay.shutdown());
}
