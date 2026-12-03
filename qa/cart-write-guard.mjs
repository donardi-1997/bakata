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

const batchFields = ['requests'];
const batchOperationFields = ['method', 'path', 'data', 'cache', 'body', 'headers'];
function safeFieldNames(value, allowed) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
  return Object.keys(value).slice(0,16).map(key=>allowed.includes(key)?key:'[unexpected]');
}
function valueType(value) {
  if(value===null)return 'null';
  if(Array.isArray(value))return 'array';
  return typeof value;
}

// Candidate exception is limited to the one sanitized runtime-observed
// Checkout Blocks removal request, including confirmed data/cache properties.
export function inspectCartBatch({ method, url, contentType = '', postData = '', allowedCartKeys = new Set() }) {
  const metadata={
    rootFieldNames:[],
    operationFieldNames:[],
    dataFieldNames:[],
    bodyFieldNames:[],
    headerNames:[],
    operationMethodType:'missing',
    operationPathType:'missing',
    dataType:'missing',
    bodyType:'missing',
    dataKeyType:'missing',
    bodyKeyType:'missing',
    dataBodyKeyMatch:false,
    cacheType:'missing',
    cacheNoStore:false,
    nonceType:'missing',
  };
  const deny=(reason)=>({allowed:false,reason,metadata});
  let target;
  try {
    target = new URL(url);
  } catch {
    return deny('invalid-url');
  }
  if (target.origin !== 'https://qa.bakata.store') return deny('wrong-origin');
  if (method !== 'POST') return deny('wrong-method');
  if (!['/wp-json/wc/store/v1/batch', '/wc/store/v1/batch'].includes(target.pathname)) return deny('wrong-route');
  if (target.search) return deny('query-not-allowed');
  if (!/^application\/json(?:;|$)/i.test(contentType)) return deny('content-type');

  let data;
  try {
    data = JSON.parse(postData);
  } catch {
    return deny('malformed-json');
  }
  metadata.rootFieldNames=safeFieldNames(data,batchFields);
  if (!data || typeof data !== 'object' || Array.isArray(data)
      || !onlyKeys(data, batchFields)) return deny('root-fields');
  if (!Array.isArray(data.requests) || data.requests.length !== 1) return deny('request-count');

  const [operation] = data.requests;
  metadata.operationFieldNames=safeFieldNames(operation,batchOperationFields);
  metadata.operationMethodType=operation&&typeof operation==='object'?valueType(operation.method):'missing';
  metadata.operationPathType=operation&&typeof operation==='object'?valueType(operation.path):'missing';
  metadata.dataType=operation&&typeof operation==='object'?valueType(operation.data):'missing';
  metadata.bodyType=operation&&typeof operation==='object'?valueType(operation.body):'missing';
  metadata.cacheType=operation&&typeof operation==='object'&&Object.hasOwn(operation,'cache')?valueType(operation.cache):'missing';
  metadata.cacheNoStore=metadata.cacheType==='missing'||operation.cache==='no-store';
  metadata.headerNames=safeFieldNames(operation?.headers,['nonce']);
  metadata.nonceType=operation?.headers&&typeof operation.headers==='object'?valueType(operation.headers.nonce):'missing';
  if (!operation || typeof operation !== 'object' || Array.isArray(operation)
      || Object.keys(operation).some(key=>!batchOperationFields.includes(key))
      || !['method','path','data','body','headers'].every(key=>Object.hasOwn(operation,key))) return deny('operation-fields');
  if(operation.method!=='POST')return deny('operation-method');
  if(operation.path!=='/wc/store/v1/cart/remove-item')return deny('operation-path');
  if(Object.hasOwn(operation,'cache')&&operation.cache!=='no-store')return deny('cache-policy');

  const innerData=operation.data;
  const body = operation.body;
  metadata.dataFieldNames=safeFieldNames(innerData,['key']);
  metadata.bodyFieldNames=safeFieldNames(body,['key']);
  metadata.dataKeyType=innerData&&typeof innerData==='object'?valueType(innerData.key):'missing';
  metadata.bodyKeyType=body&&typeof body==='object'?valueType(body.key):'missing';
  metadata.dataBodyKeyMatch=typeof innerData?.key==='string'&&innerData.key===body?.key;
  if(!onlyKeys(innerData,['key'])||!onlyKeys(body,['key']))return deny('data-or-body-fields');
  if(typeof innerData.key!=='string'||typeof body.key!=='string')return deny('cart-key-type');
  if(innerData.key!==body.key)return deny('data-body-key-mismatch');
  if(!allowedCartKeys.has(body.key))return deny('cart-key-not-allowlisted');
  const headers=operation.headers;
  if(!headers||typeof headers!=='object'||Array.isArray(headers)||!onlyKeys(headers,['nonce']))return deny('header-fields');
  if(typeof headers.nonce!=='string'||!headers.nonce.length)return deny('nonce-type');
  return {allowed:true,reason:null,metadata};
}

export function isAllowedCartBatch(input) {
  return inspectCartBatch(input).allowed;
}

export function batchOperationIndex(postData, expectedPath, expectedKey) {
  try {
    const payload = JSON.parse(postData);
    if (!Array.isArray(payload?.requests)) return -1;
    const matches = payload.requests.flatMap((operation, index) =>
      operation?.method === 'POST'
        && operation.path === expectedPath
        && operation.body?.key === expectedKey
        && (operation.data === undefined || operation.data?.key === operation.body.key)
        ? [index] : []);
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
