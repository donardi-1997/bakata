// No form values are returned or logged by this module.
export function validBqa08LoginForm(request, origin) {
  try {
    if (!request.isNavigationRequest() || request.method() !== 'POST') return false;
    const url = new URL(request.url());
    if (url.origin !== origin || url.username || url.password || url.pathname !== '/wp-login.php') return false;
    const type = request.headers()['content-type'] ?? '';
    if (!/^application\/x-www-form-urlencoded(?:\s*;\s*charset=utf-8)?$/i.test(type)) return false;
    const body = request.postData();
    if (typeof body !== 'string' || Buffer.byteLength(body) > 8192 || /%(?![0-9a-f]{2})/i.test(body)) return false;
    const form = new URLSearchParams(body);
    const allowed = new Set(['log', 'pwd', 'wp-submit', 'redirect_to', 'testcookie', 'rememberme', 'wp_lang']);
    for (const [key] of form) if (!allowed.has(key) || form.getAll(key).length !== 1) return false;
    for (const key of ['log', 'pwd', 'wp-submit', 'testcookie']) if (!form.get(key)) return false;
    if (form.get('testcookie') !== '1') return false;
    if (form.has('rememberme') && form.get('rememberme') !== 'forever') return false;
    if (form.has('redirect_to')) {
      const target = new URL(form.get('redirect_to'), origin);
      if (target.origin !== origin || target.username || target.password || target.hash) return false;
      if (!['/wp-admin/', '/wp-admin/index.php', '/wp-admin/admin.php?page=bakata-intelligence']
        .includes(target.pathname + target.search)) return false;
    }
    return true;
  } catch {
    return false;
  }
}

export function createBqa08Session({ origin, classifyBase }) {
  let phase = 'authenticate';
  let active = 0;
  return Object.freeze({
    get phase() { return phase; },
    classify(request) {
      const decision = classifyBase({ method: request.method(), rawUrl: request.url(), phase });
      if (decision.allowed && request.method() === 'POST' && !validBqa08LoginForm(request, origin)) {
        return { allowed: false, route: 'login', reason: 'login-form-blocked' };
      }
      return decision;
    },
    begin() { active++; },
    end() { if (active <= 0) throw new Error('Unbalanced request tracking'); active--; },
    transitionToInspect() {
      if (phase !== 'authenticate') throw new Error('Phase transition is irreversible');
      if (active !== 0) throw new Error('Requests are still in flight');
      phase = 'inspect';
    },
  });
}
