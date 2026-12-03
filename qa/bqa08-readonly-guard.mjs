const ORIGIN = 'https://qa.bakata.store';
const SAFE_ASSET_EXTENSIONS = /\.(?:css|js|mjs|png|jpe?g|gif|svg|webp|ico|woff2?|ttf)$/i;
const SAFE_ADMIN_ASSET_PREFIXES = ['/wp-admin/', '/wp-includes/', '/wp-content/plugins/bakata-core/'];
const ADMIN_EFFECT_GET_PATHS = new Set([
  '/wp-admin/admin-ajax.php',
  '/wp-admin/admin-post.php',
  '/wp-admin/edit.php',
  '/wp-admin/post.php',
  '/wp-admin/users.php',
  '/wp-admin/user-edit.php',
  '/wp-admin/options.php',
  '/wp-admin/options-general.php',
  '/wp-admin/plugins.php',
  '/wp-admin/plugin-install.php',
  '/wp-admin/themes.php',
  '/wp-admin/theme-install.php',
  '/wp-admin/update-core.php',
  '/wp-admin/import.php',
  '/wp-admin/export.php',
]);
const LOGIN_REDIRECTS = new Set([
  '/wp-admin/',
  '/wp-admin/index.php',
  '/wp-admin/admin.php?page=bakata-intelligence',
]);

function queryEntries(url) {
  return [...url.searchParams.entries()];
}

function validLoginGet(url) {
  if (url.pathname !== '/wp-login.php') return false;
  const entries = queryEntries(url);
  const allowed = new Set(['redirect_to', 'reauth', 'loggedout', 'interim-login', 'checkemail', 'wp_lang']);
  if (entries.some(([key]) => !allowed.has(key))) return false;
  for (const key of new Set(entries.map(([name]) => name))) {
    if (entries.filter(([name]) => name === key).length !== 1) return false;
  }
  const redirect = url.searchParams.get('redirect_to');
  if (!redirect) return true;
  try {
    const target = new URL(redirect, ORIGIN);
    return target.origin === ORIGIN && LOGIN_REDIRECTS.has(target.pathname + target.search);
  } catch {
    return false;
  }
}

function validCombinedAssetQuery(url) {
  const pairs = queryEntries(url);
  const allowed = new Set(['c', 'ver', 'dir']);
  const isLoadKey = key => /^load(?:\[\]|\[chunk_\d+\])$/.test(key);
  if (!pairs.length || pairs.some(([key]) => !allowed.has(key) && !isLoadKey(key))) return false;
  for (const key of new Set(pairs.map(([name]) => name))) {
    if (!isLoadKey(key) && pairs.filter(([name]) => name === key).length !== 1) return false;
  }
  if (url.searchParams.has('c') && !['0', '1'].includes(url.searchParams.get('c'))) return false;
  if (url.searchParams.has('dir') && !['ltr', 'rtl'].includes(url.searchParams.get('dir'))) return false;
  return pairs.filter(([key]) => isLoadKey(key)).every(([, value]) =>
    value.split(',').every(handle => /^[a-z0-9_-]+$/i.test(handle)));
}

function classifySafeGet(url) {
  if (url.pathname === '/wp-admin/' || url.pathname === '/wp-admin/index.php') {
    return url.search === '' ? { allowed: true, route: 'dashboard', reason: null } : null;
  }
  if (url.pathname === '/wp-admin/admin.php') {
    return url.search === '?page=bakata-intelligence'
      ? { allowed: true, route: 'intelligence', reason: null }
      : null;
  }
  if (url.pathname === '/wp-login.php' && validLoginGet(url)) {
    return { allowed: true, route: 'login', reason: null };
  }
  if (ADMIN_EFFECT_GET_PATHS.has(url.pathname)) return { allowed: false, route: 'admin-action', reason: 'admin-effect-get' };
  if (url.pathname === '/wp-admin/load-scripts.php' || url.pathname === '/wp-admin/load-styles.php') {
    return validCombinedAssetQuery(url)
      ? { allowed: true, route: 'admin-asset', reason: null }
      : { allowed: false, route: 'admin-asset', reason: 'asset-query-not-allowlisted' };
  }
  if (url.pathname.startsWith('/wp-admin/') && /\.php$/i.test(url.pathname)) {
    return { allowed: false, route: 'admin-page', reason: 'admin-get-not-allowlisted' };
  }
  if (SAFE_ADMIN_ASSET_PREFIXES.some(prefix => url.pathname.startsWith(prefix))
      && SAFE_ASSET_EXTENSIONS.test(url.pathname)) {
    const pairs = queryEntries(url);
    const validVersionOnly = pairs.every(([key]) => key === 'ver')
      && pairs.filter(([key]) => key === 'ver').length <= 1;
    return validVersionOnly
      ? { allowed: true, route: 'admin-asset', reason: null }
      : { allowed: false, route: 'admin-asset', reason: 'asset-query-not-allowlisted' };
  }
  if (url.pathname.startsWith('/wp-admin/')) {
    return { allowed: false, route: 'admin-page', reason: 'admin-get-not-allowlisted' };
  }
  return { allowed: false, route: 'other-internal', reason: 'get-route-not-allowlisted' };
}

export function classifyBqa08Request({ method, rawUrl, phase }) {
  let url;
  try {
    url = new URL(rawUrl);
  } catch {
    return { allowed: false, route: 'invalid', reason: 'invalid-url' };
  }
  if (url.username || url.password) return { allowed: false, route: 'invalid', reason: 'url-credentials-blocked' };
  if (url.origin !== ORIGIN) return { allowed: false, route: 'external', reason: 'external-origin' };

  if (method === 'POST' && phase === 'authenticate' && url.pathname === '/wp-login.php'
      && (url.search === '' || url.search === '?action=login' || validLoginGet(url))) {
    return { allowed: true, route: 'login-submit', reason: null };
  }
  if (method !== 'GET') {
    return { allowed: false, route: routeLabel(url), reason: 'write-method-blocked' };
  }
  const decision = classifySafeGet(url);
  return decision ?? { allowed: false, route: routeLabel(url), reason: 'query-not-allowlisted' };
}

export function bqa08RouteLabel(rawUrl) {
  try {
    return routeLabel(new URL(rawUrl));
  } catch {
    return 'invalid';
  }
}

function routeLabel(url) {
  if (url.origin !== ORIGIN) return 'external';
  if (url.pathname === '/wp-admin/' || url.pathname === '/wp-admin/index.php') return 'dashboard';
  if (url.pathname === '/wp-admin/admin.php') {
    return url.searchParams.get('page') === 'bakata-intelligence' ? 'intelligence' : 'admin-page';
  }
  if (url.pathname === '/wp-login.php') return 'login';
  if (SAFE_ADMIN_ASSET_PREFIXES.some(prefix => url.pathname.startsWith(prefix))
      || url.pathname === '/wp-admin/load-scripts.php'
      || url.pathname === '/wp-admin/load-styles.php') return 'admin-asset';
  if (url.pathname.startsWith('/wp-admin/')) return 'admin-page';
  return 'other-internal';
}
