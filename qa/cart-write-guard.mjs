const productSlugs = new Map([
  ['qa-organizador-sintetico', 10],
  ['qa-botella-sintetica', 11],
  ['qa-lampara-sintetica', 12],
]);
const addKeys = ['add-to-cart', 'bakata_product_redirect', 'quantity'];

function parseMultipart(contentType, body) {
  const match = /boundary=(?:"([^"]+)"|([^;]+))/i.exec(contentType);
  if (!match || typeof body !== 'string') return null;
  const boundary = match[1] || match[2].trim();
  const fields = {};
  for (const part of body.split(`--${boundary}`).slice(1)) {
    if (part.startsWith('--')) break;
    const headerEnd = part.indexOf('\r\n\r\n');
    if (headerEnd < 0) continue;
    const headers = part.slice(0, headerEnd);
    const disposition = /content-disposition:\s*form-data;\s*name="([^"]+)"(?:;\s*filename="[^"]*")?/i.exec(headers);
    if (!disposition || /filename=/i.test(headers)) return null;
    const value = part.slice(headerEnd + 4).replace(/\r\n$/, '');
    if (Object.hasOwn(fields, disposition[1])) return null;
    fields[disposition[1]] = value;
  }
  return fields;
}

function onlyKeys(value, keys) {
  return value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).sort().join('\0') === [...keys].sort().join('\0');
}

export function isAllowedCartWrite({ method, url, contentType = '', postData = '', allowedCartKeys = new Set() }) {
  let target;
  try {
    target = new URL(url);
  } catch {
    return false;
  }
  if (target.origin !== 'https://qa.bakata.store' || method !== 'POST') return false;

  const apiMatch = /^\/(?:wp-json\/)?wc\/store\/v1\/cart\/(add-item|update-item|remove-item)\/?$/.exec(target.pathname);
  if (apiMatch) {
    if (!/^application\/json(?:;|$)/i.test(contentType)) return false;
    let data;
    try {
      data = JSON.parse(postData);
    } catch {
      return false;
    }
    if (apiMatch[1] === 'add-item') {
      return onlyKeys(data, ['id', 'quantity'])
        && [10, 11, 12].includes(data.id)
        && data.quantity === 1;
    }
    if (!onlyKeys(data, apiMatch[1] === 'update-item' ? ['key', 'quantity'] : ['key'])) return false;
    if (typeof data.key !== 'string' || !allowedCartKeys.has(data.key)) return false;
    return apiMatch[1] === 'remove-item'
      || (Number.isInteger(data.quantity) && data.quantity >= 1 && data.quantity <= 3);
  }

  // Permit only the exact native WooCommerce form submit for the three
  // synthetic product pages. Never permit an arbitrary POST to /product/*.
  const slug = /^\/product\/([^/]+)\/?$/.exec(target.pathname)?.[1];
  const productId = productSlugs.get(slug);
  if (!productId || !/^multipart\/form-data(?:;|$)/i.test(contentType)) return false;
  const fields = parseMultipart(contentType, postData);
  return onlyKeys(fields, addKeys)
    && fields['add-to-cart'] === String(productId)
    && fields.bakata_product_redirect === '1'
    && fields.quantity === '1';
}

export const SYNTHETIC_DECREASE_QUANTITY_NAME = 'Reduce quantity of [QA] Organizador sintético';

export function isSafeBatchRemoveOptIn({ enabled = false, focused = false, diagnostic = false }) {
  return enabled === true && focused === true && diagnostic === true;
}

// Candidate exception is limited to the one sanitized runtime-observed
// Checkout Blocks removal request. The runner keeps the feature gate off.
export function isAllowedCartBatch({ method, url, contentType = '', postData = '', allowedCartKeys = new Set() }) {
  let target;
  try {
    target = new URL(url);
  } catch {
    return false;
  }
  if (target.origin !== 'https://qa.bakata.store'
      || method !== 'POST'
      || !['/wp-json/wc/store/v1/batch', '/wc/store/v1/batch'].includes(target.pathname)
      || target.search
      || !/^application\/json(?:;|$)/i.test(contentType)) return false;

  let data;
  try {
    data = JSON.parse(postData);
  } catch {
    return false;
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)
      || !onlyKeys(data, ['requests'])
      || !Array.isArray(data.requests) || data.requests.length !== 1) return false;

  const [operation] = data.requests;
  if (!operation || typeof operation !== 'object' || Array.isArray(operation)
      || !onlyKeys(operation, ['method', 'path', 'body', 'headers'])
      || operation.method !== 'POST'
      || operation.path !== '/wc/store/v1/cart/remove-item'
      || !operation.headers || typeof operation.headers !== 'object' || Array.isArray(operation.headers)
      || !onlyKeys(operation.headers, ['nonce'])
      || typeof operation.headers.nonce !== 'string'
      || !operation.headers.nonce.length) return false;

  const body = operation.body;
  if (!onlyKeys(body, ['key'])
      || typeof body.key !== 'string' || !allowedCartKeys.has(body.key)) return false;
  return true;
}

export function batchOperationIndex(postData, expectedPath, expectedKey) {
  try {
    const payload = JSON.parse(postData);
    if (!Array.isArray(payload?.requests)) return -1;
    const matches = payload.requests.flatMap((operation, index) =>
      operation?.method === 'POST'
        && operation.path === expectedPath
        && operation.body?.key === expectedKey ? [index] : []);
    return matches.length === 1 ? matches[0] : -1;
  } catch {
    return -1;
  }
}

export function batchOperationStatus(responseData, operationIndex) {
  const responses = Array.isArray(responseData) ? responseData : responseData?.responses;
  if (!Array.isArray(responses) || !Number.isInteger(operationIndex) || operationIndex < 0) return null;
  const status = responses[operationIndex]?.status;
  return Number.isInteger(status) && status >= 100 && status <= 599 ? status : null;
}

export function isReadOnlyRequest({ method, url }) {
  let target;
  try {
    target = new URL(url);
  } catch {
    return false;
  }
  if (target.origin !== 'https://qa.bakata.store') return false;
  // WordPress/WooCommerce support state-changing GET query actions; block all
  // wc-ajax and add/remove/undo cart query operations, even if method is GET.
  if (target.searchParams.has('wc-ajax')
      || target.searchParams.has('add-to-cart')
      || target.searchParams.has('remove_item')
      || target.searchParams.has('undo_item')) return false;
  if (/^\/wp-admin\/(?:admin-ajax|admin-post)\.php$/.test(target.pathname)
      || target.pathname === '/wp-cron.php'
      || target.pathname === '/xmlrpc.php') return false;
  return ['GET', 'HEAD', 'OPTIONS'].includes(method);
}
