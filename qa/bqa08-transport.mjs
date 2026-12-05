// Never fulfill a 3xx into Chromium: Playwright may not route its next hop.
// Navigations use a synthetic document to initiate a fresh, intercepted GET.
// POST may only become GET on 301/302/303; preserving a write is forbidden.
const REDIRECTS = new Set([301, 302, 303, 307, 308]);
const MAX_REDIRECTS = 5;

export async function installBqa08Transport(context, { classify, onBlocked, onAllowed, onStart = () => {}, onEnd = () => {}, haltOnBlocked = true }) {
  const pendingNavigations = new WeakMap();
  let stopped = false;
  const block = (request, decision) => {
    if (stopped) return;
    if (haltOnBlocked) stopped = true;
    onBlocked(request, decision);
  };
  await context.routeWebSocket('**/*', socket => {
    block({ method: () => 'WEBSOCKET' }, {
      allowed: false, route: 'websocket', reason: 'websocket-blocked',
    });
    socket.close({ code: 1008, reason: 'Blocked' });
  });
  await context.route('**/*', async route => {
    const request = route.request();
    let decision;
    let started = false;
    try {
      if (stopped) {
        await route.abort('blockedbyclient');
        return;
      }
      const frame = request.isNavigationRequest() ? request.frame() : null;
      const pending = frame ? pendingNavigations.get(frame) : null;
      if (pending && (request.method() !== 'GET' || request.url() !== pending.url)) {
        pendingNavigations.delete(frame);
        block(request, { allowed: false, route: 'redirect', reason: 'redirect-navigation-mismatch' });
        await route.abort('blockedbyclient');
        return;
      }
      decision = classify(request);
      if (!decision.allowed) {
        block(request, decision);
        await route.abort('blockedbyclient');
        return;
      }
      onStart();
      started = true;
      // maxRedirects: 0 is essential: checking a response after an automatic
      // redirect would already have transmitted the forbidden request.
      let response = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 30000 });
      if (stopped) {
        await response.dispose();
        await route.abort('blockedbyclient');
        return;
      }
      let current = new URL(request.url());
      let hops = pending?.hops ?? 0;
      while (response.status() >= 300 && response.status() < 400) {
        const reject = async reason => {
          block(request, { allowed: false, route: 'redirect', reason });
          await response.dispose();
          await route.abort('blockedbyclient');
        };
        const allowedMethod = request.method() === 'GET'
          || (frame && request.method() === 'POST' && [301, 302, 303].includes(response.status()));
        if (!REDIRECTS.has(response.status()) || !allowedMethod) {
          await reject('redirect-blocked');
          return;
        }
        if (++hops > MAX_REDIRECTS) {
          await reject('redirect-limit');
          return;
        }
        const location = response.headers().location;
        let next;
        try {
          if (!location) throw new Error('missing location');
          next = new URL(location, current);
        } catch {
          await reject('redirect-invalid');
          return;
        }
        if (next.origin !== current.origin || next.username || next.password) {
          await reject('redirect-origin-blocked');
          return;
        }
        next.hash = '';
        const nextRequest = { method: () => 'GET', url: () => next.href };
        if (!classify(nextRequest).allowed) {
          await reject('redirect-destination-blocked');
          return;
        }
        if (frame) {
          pendingNavigations.set(frame, { url: next.href, hops });
          await response.dispose();
          if (stopped) {
            await route.abort('blockedbyclient');
            return;
          }
          const encoded = Buffer.from(next.href, 'utf8').toString('base64');
          // The target is validated above and is encoded as data, never markup.
          // The CSP prevents the synthetic document loading other resources.
          const body = `<!doctype html><meta charset="utf-8"><meta name="bqa08-redirect-transition"><script>location.replace(atob('${encoded}'))</script>`;
          await route.fulfill({
            status: 200,
            headers: {
              'content-type': 'text/html; charset=utf-8',
              'content-security-policy': "default-src 'none'; script-src 'unsafe-inline'",
              'cache-control': 'no-store',
            },
            body,
          });
          return;
        }
        await response.dispose();
        if (stopped) {
          await route.abort('blockedbyclient');
          return;
        }
        current = next;
        // The browser context's request client shares its cookie jar, but no
        // original headers, body, authorization or query values are logged.
        response = await context.request.get(current.href, {
          maxRedirects: 0, maxRetries: 0, timeout: 30000,
        });
        if (stopped) {
          await response.dispose();
          await route.abort('blockedbyclient');
          return;
        }
      }
      if (stopped) {
        await response.dispose();
        await route.abort('blockedbyclient');
        return;
      }
      if (frame) pendingNavigations.delete(frame);
      onAllowed();
      await route.fulfill({ response });
    } catch {
      block(request, { allowed: false, route: 'transport', reason: 'transport-error' });
      try { await route.abort('blockedbyclient'); } catch { /* context already closed */ }
    } finally {
      if (started) onEnd();
    }
  });
  return Object.freeze({ get stopped() { return stopped; } });
}
