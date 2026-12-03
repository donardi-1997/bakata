// This deliberately denies every redirect. In particular, never fulfill a 3xx
// into Chromium: Playwright may not invoke a route handler on its next hop.
// A later implementation must validate each hop before permitting redirects.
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
      const response = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 30000 });
      if (response.status() >= 300 && response.status() < 400) {
        onBlocked(request, { allowed: false, route: 'redirect', reason: 'redirect-blocked' });
        await route.abort('blockedbyclient');
        return;
      }
      onAllowed();
      await route.fulfill({ response });
    } catch {
      onBlocked(request, { allowed: false, route: 'transport', reason: 'transport-error' });
      try { await route.abort('blockedbyclient'); } catch { /* context already closed */ }
    }
  });
}
