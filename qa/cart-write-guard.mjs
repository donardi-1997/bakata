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

// The real WooCommerce payload has not yet been captured by this harness.
// This deliberately accepts only a single operation; broaden only after a
// sanitized runtime capture confirms the exact Blocks request shape.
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
      || Object.keys(data).some(key => !['requests', 'validation'].includes(key))
      || (data.validation !== undefined && data.validation !== 'normal')
      || !Array.isArray(data.requests) || data.requests.length !== 1) return false;

  const [operation] = data.requests;
  if (!operation || typeof operation !== 'object' || Array.isArray(operation)
      || Object.keys(operation).some(key => !['method', 'path', 'body', 'headers'].includes(key))
      || operation.method !== 'POST'
      || !['/wc/store/v1/cart/update-item', '/wc/store/v1/cart/remove-item'].includes(operation.path)
      || (operation.headers !== undefined
        && (!operation.headers || typeof operation.headers !== 'object' || Array.isArray(operation.headers)
          || Object.keys(operation.headers).length > 1
          || Object.keys(operation.headers).some(key => key.toLowerCase() !== 'nonce')
          || (operation.headers.Nonce !== undefined && typeof operation.headers.Nonce !== 'string')
          || (operation.headers.nonce !== undefined && typeof operation.headers.nonce !== 'string')))) return false;

  const remove = operation.path.endsWith('/remove-item');
  const body = operation.body;
  if (!onlyKeys(body, remove ? ['key'] : ['key', 'quantity'])
      || typeof body.key !== 'string' || !allowedCartKeys.has(body.key)) return false;
  return remove || (Number.isInteger(body.quantity) && body.quantity >= 1 && body.quantity <= 3);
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
