const productSlugs = new Map([
  ['qa-organizador-sintetico', 10],
  ['qa-botella-sintetica', 11],
  ['qa-lampara-sintetica', 12],
]);
const addKeys = ['add-to-cart', 'bakata_product_redirect', 'quantity'];

function parseMultipart(contentType, body, allowProductIdRepeat) {
  const match = /boundary=(?:"([^"]+)"|([^;]+))/i.exec(contentType);
  if (!match || typeof body !== 'string') return null;
  const boundary = match[1] || match[2].trim();
  const fields = {};
  let repeatedProductId = false;
  for (const part of body.split(`--${boundary}`).slice(1)) {
    if (part.startsWith('--')) break;
    const headerEnd = part.indexOf('\r\n\r\n');
    if (headerEnd < 0) continue;
    const headers = part.slice(0, headerEnd);
    const disposition = /content-disposition:\s*form-data;\s*name="([^"]+)"(?:;\s*filename="[^"]*")?/i.exec(headers);
    if (!disposition || /filename=/i.test(headers)) return null;
    const value = part.slice(headerEnd + 4).replace(/\r\n$/, '');
    if (Object.hasOwn(fields, disposition[1])) {
      // The query-free native form sends the same product ID from its hidden field and add button.
      if (!allowProductIdRepeat || repeatedProductId || disposition[1] !== 'add-to-cart'
        || fields['add-to-cart'] !== value) return null;
      repeatedProductId = true;
    }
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
  const fields = parseMultipart(contentType, postData, target.search === '');
  return onlyKeys(fields, addKeys)
    && fields['add-to-cart'] === String(productId)
    && fields.bakata_product_redirect === '1'
    && fields.quantity === '1';
}

export const SYNTHETIC_DECREASE_QUANTITY_NAME = 'Reduce quantity of [QA] Organizador sintético';

export function isSafeBatchRemoveOptIn({ enabled = false, focused = false, diagnostic = false }) {
  return enabled === true && focused === true && diagnostic === true;
}
export function isSafeBatchRemoveFullSuiteOptIn({ enabled = false, focused = false, diagnostic = false }) {
  return enabled === true && focused === false && diagnostic === true;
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
function hasDuplicateJsonObjectKeys(json) {
  if(typeof json!=='string')return true;
  const objects=[];
  for(let i=0;i<json.length;i++) {
    if(json[i]==='{'){objects.push(new Set());continue;}
    if(json[i]==='}'){if(objects.length)objects.pop();continue;}
    if(json[i]!=='"')continue;
    const start=i++;
    while(i<json.length) {
      if(json[i]==='\\'){i+=2;continue;}
      if(json[i]==='"')break;
      i++;
    }
    if(i>=json.length)return true;
    const token=json.slice(start,i+1);
    let next=i+1;
    while(next<json.length&&/\s/.test(json[next]))next++;
    if(json[next]!==':')continue;
    if(!objects.length)return true;
    let key;
    try{key=JSON.parse(token);}catch{return true;}
    const current=objects[objects.length-1];
    if(current.has(key))return true;
    current.add(key);
  }
  return false;
}

// Candidate exception is limited to the one sanitized runtime-observed
// Checkout Blocks removal request, including confirmed data/cache properties.
export function inspectCartBatch({ method, url, contentType = '', postData = '', allowedCartKeys = new Set(), effectiveParams }) {
  const metadata={
    rootFieldNames:[],
    operationFieldNames:[],
    dataFieldNames:[],
    bodyFieldNames:[],
    headerNames:[],
    headerCount:0,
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
    allowedQueryParameterNames:['_locale'],
    queryParameterNames:[],
    queryParameterTypes:[],
    effectiveParameterNames:[],
    effectiveParameterTypes:[],
  };
  const reasons=[];
  const add=(condition,reason)=>{if(condition&&!reasons.includes(reason))reasons.push(reason);};
  let target=null;
  try {
    target = new URL(url);
  } catch {
    add(true,'invalid-url');
  }
  if(target) {
    add(target.origin !== 'https://qa.bakata.store','wrong-origin');
    add(!['/wp-json/wc/store/v1/batch', '/wc/store/v1/batch'].includes(target.pathname),'wrong-route');
  }
  add(method !== 'POST','wrong-method');
  add(!/^application\/json(?:;|$)/i.test(contentType),'content-type');

  const queryPairs=target?[...target.searchParams.entries()]:[];
  const rawQuery=target?(target.search.startsWith('?')?target.search.slice(1):target.search):'';
  add(!!target&&rawQuery!==''&&rawQuery!=='_locale=site','query-raw-representation');
  metadata.queryParameterNames=queryPairs.map(([name])=>name==='_locale'?'_locale':'[unexpected]').slice(0,16);
  metadata.queryParameterTypes=queryPairs.map(([,value])=>valueType(value)).slice(0,16);
  const localePairs=queryPairs.filter(([name])=>name==='_locale');
  const unexpectedQueryNames=queryPairs.some(([name])=>name!=='_locale');
  add(unexpectedQueryNames,'query-parameter-name');
  add(queryPairs.some(([name])=>name.endsWith('[]')),'query-parameter-array');
  add(localePairs.length>1,'query-parameter-duplicate');
  add(localePairs.some(([,value])=>value!=='site'),'query-parameter-value');

  let data=null;
  let parsedJson=true;
  try {
    data = JSON.parse(postData);
  } catch {
    parsedJson=false;
    add(true,'malformed-json');
  }
  if(parsedJson&&hasDuplicateJsonObjectKeys(postData))add(true,'duplicate-json-key');
  metadata.rootFieldNames=safeFieldNames(data,batchFields);
  add(!data || typeof data !== 'object' || Array.isArray(data)
    || (data && typeof data==='object' && Object.keys(data).some(key=>!batchFields.includes(key))),'root-fields');
  const requests=data&&typeof data==='object'&&!Array.isArray(data)?data.requests:undefined;
  add(!Array.isArray(requests)||requests.length!==1,'request-count');
  const operation=Array.isArray(requests)?requests[0]:undefined;
  metadata.operationFieldNames=safeFieldNames(operation,batchOperationFields);
  metadata.operationMethodType=operation&&typeof operation==='object'?valueType(operation.method):'missing';
  metadata.operationPathType=operation&&typeof operation==='object'?valueType(operation.path):'missing';
  metadata.dataType=operation&&typeof operation==='object'?valueType(operation.data):'missing';
  metadata.bodyType=operation&&typeof operation==='object'?valueType(operation.body):'missing';
  metadata.cacheType=operation&&typeof operation==='object'&&Object.hasOwn(operation,'cache')?valueType(operation.cache):'missing';
  metadata.cacheNoStore=metadata.cacheType==='missing'||operation?.cache==='no-store';
  const rawHeaders=operation?.headers;
  const headerEntries=rawHeaders&&typeof rawHeaders==='object'&&!Array.isArray(rawHeaders)
    ?Object.entries(rawHeaders):[];
  const nonceHeaders=headerEntries.filter(([name])=>name.toLowerCase()==='nonce');
  metadata.headerCount=headerEntries.length;
  metadata.headerNames=headerEntries.slice(0,16).map(([name])=>name.toLowerCase()==='nonce'?'nonce':'[unexpected]');
  const nonceValue=nonceHeaders.length===1?nonceHeaders[0][1]:undefined;
  metadata.nonceType=nonceHeaders.length===1?valueType(nonceValue):'missing';
  const operationIsObject=!!operation&&typeof operation==='object'&&!Array.isArray(operation);
  add(!operationIsObject
    || Object.keys(operation).some(key=>!batchOperationFields.includes(key))
    || !['method','path','data','body','headers'].every(key=>Object.hasOwn(operation,key)),'operation-fields');
  add(operationIsObject&&operation.method!=='POST','operation-method');
  add(operationIsObject&&operation.path!=='/wc/store/v1/cart/remove-item','operation-path');
  add(operationIsObject&&Object.hasOwn(operation,'cache')&&operation.cache!=='no-store','cache-policy');

  const innerData=operationIsObject?operation.data:undefined;
  const body=operationIsObject?operation.body:undefined;
  metadata.dataFieldNames=safeFieldNames(innerData,['key']);
  metadata.bodyFieldNames=safeFieldNames(body,['key']);
  metadata.dataKeyType=innerData&&typeof innerData==='object'?valueType(innerData.key):'missing';
  metadata.bodyKeyType=body&&typeof body==='object'?valueType(body.key):'missing';
  metadata.dataBodyKeyMatch=typeof innerData?.key==='string'&&innerData.key===body?.key;
  add(!onlyKeys(innerData,['key'])||!onlyKeys(body,['key']),'data-or-body-fields');
  add((onlyKeys(innerData,['key'])&&typeof innerData.key!=='string')
    ||(onlyKeys(body,['key'])&&typeof body.key!=='string'),'cart-key-type');
  add(typeof innerData?.key==='string'&&typeof body?.key==='string'&&innerData.key!==body.key,'data-body-key-mismatch');
  add(typeof body?.key==='string'&&!allowedCartKeys.has(body.key),'cart-key-not-allowlisted');
  const headers=operationIsObject?operation.headers:undefined;
  add(!headers||typeof headers!=='object'||Array.isArray(headers)
    ||headerEntries.some(([name])=>name.toLowerCase()!=='nonce'),'header-fields');
  add(nonceHeaders.length>1,'nonce-header-duplicate');
  add(nonceHeaders.length!==1,'nonce-header-count');
  add(nonceHeaders.length===1&&(typeof nonceValue!=='string'||!nonceValue.length),'nonce-type');

  const expectedEffective=data&&typeof data==='object'&&!Array.isArray(data)?{...data}:null;
  if(expectedEffective&&localePairs.length===1)expectedEffective._locale=localePairs[0][1];
  const actualEffective=effectiveParams===undefined?expectedEffective:effectiveParams;
  metadata.effectiveParameterNames=safeFieldNames(actualEffective,['requests','_locale','validation']);
  metadata.effectiveParameterTypes=actualEffective&&typeof actualEffective==='object'&&!Array.isArray(actualEffective)
    ?Object.entries(actualEffective).slice(0,16).map(([name,value])=>`${['requests','_locale','validation'].includes(name)?name:'[unexpected]'}:${valueType(value)}`):[];
  const effectiveKeys=actualEffective&&typeof actualEffective==='object'&&!Array.isArray(actualEffective)?Object.keys(actualEffective):[];
  add(!actualEffective||typeof actualEffective!=='object'||Array.isArray(actualEffective)
    ||effectiveKeys.some(key=>!['requests','_locale','validation'].includes(key))
    ||!Object.hasOwn(actualEffective,'requests')
    ||JSON.stringify(actualEffective.requests)!==JSON.stringify(data?.requests),'effective-parameters');
  add(!!actualEffective&&Object.hasOwn(actualEffective,'_locale')!==(localePairs.length===1),'effective-locale-presence');
  add(!!actualEffective&&Object.hasOwn(actualEffective,'_locale')&&actualEffective._locale!=='site','effective-locale');
  add(!!actualEffective&&Array.isArray(actualEffective._locale),'effective-locale-array');
  add(!!actualEffective&&Object.hasOwn(actualEffective,'validation')&&actualEffective.validation!=='normal','effective-validation');

  return {allowed:reasons.length===0,reason:reasons[0]??null,reasons,metadata};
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
