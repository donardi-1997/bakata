// Never fulfill a 3xx into Chromium: Playwright may not route its next hop.
// Only same-origin GET subresource redirects are followed here. Navigation and
// write redirects remain denied until their browser semantics can be preserved.
const REDIRECTS = new Set([301, 302, 303, 307, 308]);
const MAX_REDIRECTS = 5;

export async function installBqa08Transport(context, { classify, onBlocked, onAllowed }) {
  await context.routeWebSocket('**/*', socket => {
    onBlocked({ method: () => 'WEBSOCKET' }, {
      allowed: false, route: 'websocket', reason: 'websocket-blocked',
    });
    socket.close({ code: 1008, reason: 'Blocked' });
  });
  await context.route('**/*', async route => {
    const request = route.request();
    let decision;
    try {
      decision = classify(request);
      if (!decision.allowed) {
        onBlocked(request, decision);
        await route.abort('blockedbyclient');
        return;
      }
      // maxRedirects: 0 is essential: checking a response after an automatic
      // redirect would already have transmitted the forbidden request.
      let response = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 30000 });
      let current = new URL(request.url());
      let hops = 0;
      while (response.status() >= 300 && response.status() < 400) {
        const reject = async reason => {
          onBlocked(request, { allowed: false, route: 'redirect', reason });
          await response.dispose();
          await route.abort('blockedbyclient');
        };
        if (!REDIRECTS.has(response.status()) || request.method() !== 'GET'
            || request.isNavigationRequest()) {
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
        await response.dispose();
        current = next;
        // The browser context's request client shares its cookie jar, but no
        // original headers, body, authorization or query values are logged.
        response = await context.request.get(current.href, {
          maxRedirects: 0, maxRetries: 0, timeout: 30000,
        });
      }
      onAllowed();
      await route.fulfill({ response });
    } catch {
      onBlocked(request, { allowed: false, route: 'transport', reason: 'transport-error' });
      try { await route.abort('blockedbyclient'); } catch { /* context already closed */ }
    }
  });
}
