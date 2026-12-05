import assert from 'node:assert/strict';
import dgram from 'node:dgram';
import { once } from 'node:events';
import { chromium } from 'playwright';
import { BQA08_CHROMIUM_ARGS } from './bqa08-browser-network.mjs';

const socket = dgram.createSocket('udp4');
let datagrams = 0;
socket.on('message', () => { datagrams++; });
socket.bind(0, '127.0.0.1');
await once(socket, 'listening');
const port = socket.address().port;

async function gather(args) {
  const before = datagrams;
  const browser = await chromium.launch({ headless: true, args });
  try {
    const page = await browser.newPage();
    await page.evaluate(async port => {
      const pc = new RTCPeerConnection({ iceServers: [{ urls: `stun:127.0.0.1:${port}` }] });
      pc.createDataChannel('fixture');
      await pc.setLocalDescription(await pc.createOffer());
      await new Promise(resolve => {
        const timer = setTimeout(resolve, 2500);
        pc.addEventListener('icegatheringstatechange', () => {
          if (pc.iceGatheringState === 'complete') { clearTimeout(timer); resolve(); }
        });
      });
      pc.close();
    }, port);
  } finally {
    await browser.close();
  }
  return datagrams - before;
}

try {
  const baseline = await gather(['--disable-background-networking']);
  const restricted = await gather([...BQA08_CHROMIUM_ARGS]);
  assert(baseline > 0, 'Fixture did not observe the baseline local STUN datagram.');
  assert.equal(restricted, 0, 'Restricted browser sent a local STUN datagram.');
  console.log('WebRTC loopback fixture: baseline STUN observed; restricted Chromium emitted no local STUN datagram.');
} finally {
  socket.close();
}
