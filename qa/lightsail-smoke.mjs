import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
import {chromium,request} from 'playwright';
import {batchOperationIndex,batchOperationStatus,inspectCartBatch,isAllowedCartBatch,isAllowedCartWrite,isReadOnlyRequest,isSafeBatchRemoveFullSuiteOptIn,isSafeBatchRemoveOptIn,SYNTHETIC_DECREASE_QUANTITY_NAME} from './cart-write-guard.mjs';
import {syntheticProductLinkSelector} from './synthetic-product-link.mjs';

const require=createRequire(import.meta.url);
const origin='https://qa.bakata.store';
assert.equal(process.env.BAKATA_QA_LIVE,'YES_QA_ONLY','Explicit QA-only opt-in required');
const focused=process.argv.includes('--focus=cart-checkout');
const diagnostic=process.argv.includes('--diagnostic');
const allowFocusedBatchRemove=process.argv.includes('--allow-validated-batch-remove');
const allowFullSuiteBatchRemove=process.argv.includes('--allow-validated-batch-remove-full-suite');
assert(!(allowFocusedBatchRemove&&allowFullSuiteBatchRemove),'Choose only one batch remove opt-in.');
assert(!focused||diagnostic,'Focused cart/checkout mode requires --diagnostic; it will block batch writes.');
assert(!allowFocusedBatchRemove||isSafeBatchRemoveOptIn({
  enabled:allowFocusedBatchRemove,focused,diagnostic,
}),'Focused batch removal opt-in requires --focus=cart-checkout --diagnostic.');
assert(!allowFullSuiteBatchRemove||isSafeBatchRemoveFullSuiteOptIn({
  enabled:allowFullSuiteBatchRemove,focused,diagnostic,
}),'Full-suite batch removal opt-in requires --diagnostic and the complete non-focused suite.');
const allowValidatedBatchRemove=allowFocusedBatchRemove||allowFullSuiteBatchRemove;
const BATCH_REMOVE_CANDIDATE_ENABLED=allowValidatedBatchRemove;
const username=process.env.BAKATA_QA_HTTP_USER;
const password=process.env.BAKATA_QA_HTTP_PASSWORD;
assert.equal(username,'qa-review','Expected QA reviewer account');
assert(password && password.length>=16,'Supply QA HTTP password locally');
const reportDir=join(tmpdir(),'bakata-qa-'+randomUUID());
await mkdir(reportDir,{mode:0o700});
const batchAuthorization=allowFocusedBatchRemove?'observed-remove-only-focused-enabled'
  :allowFullSuiteBatchRemove?'observed-remove-only-full-suite-enabled':'deny-only';
const report={origin,startedAt:new Date().toISOString(),diagnosticMode:diagnostic,focus:focused?'cart-checkout':'full',batchAuthorization,batchRemovalOptIn:allowValidatedBatchRemove,cases:[],blockedExternal:0,blockedWrites:0,blockedWriteEvents:[],storeApiEvents:[],batchShapes:[],cartSubphases:[],quantityControlDom:[],guardResponses:[],axe:[],browserErrors:[],httpErrors:[],failedRequests:[],cancelledRequests:[],performance:[]};
const safeStoreRoute=pathname=>{
  const routes=[
    '/wp-json/wc/store/v1/cart','/wp-json/wc/store/v1/cart/add-item',
    '/wp-json/wc/store/v1/cart/update-item','/wp-json/wc/store/v1/cart/remove-item',
    '/wp-json/wc/store/v1/cart/update-customer','/wp-json/wc/store/v1/checkout',
    '/wp-json/wc/store/v1/batch',
  ];
  return routes.includes(pathname)?pathname:'/wp-json/wc/store/v1/[other]';
};
const tags=['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa'];
const api=await request.newContext();
const browser=await chromium.launch({headless:true});
function safeError(error) {
  return String(error?.message??error).split(password).join('[REDACTED]')
    .replace(/https?:\/\/[^\s"'<>]+/gi,value=>{try{const u=new URL(value);return u.origin+u.pathname}catch{return '[URL]'}})
    .replace(/((?:nonce|token|password|authorization|cookie|key)=)[^&\s]+/gi,'$1[REDACTED]')
    .slice(0,500);
}
async function runCase(name,fn) {
  const start=Date.now();
  try {
    const details=await fn();
    report.cases.push({name,status:details?.status??'PASS',ms:Date.now()-start,...(details??{})});
  }
  catch(error){report.cases.push({name,status:'FAIL',ms:Date.now()-start,error:safeError(error)});}
}
async function contextFor(width) {
  const allowedCartKeys=new Set();
  const context=await browser.newContext({
    viewport:{width,height:900},locale:'es-CO',reducedMotion:'reduce',
    serviceWorkers:'block',acceptDownloads:false,
    httpCredentials:{username,password,origin},
  });
  await context.route('**/*',route=>{
    const req=route.request(),u=new URL(req.url()),method=req.method();
    if(u.origin!==origin){report.blockedExternal++;return route.abort();}
    if(isReadOnlyRequest({method,url:u.href}))return route.continue();
    const requestShape={
      method,url:u.href,contentType:req.headers()['content-type']??'',
      postData:req.postData()??'',allowedCartKeys,
    };
    if(u.pathname==='/wp-json/wc/store/v1/batch'||u.pathname==='/wc/store/v1/batch') {
      // Keep only schema metadata. Never persist body values, keys, headers'
      // values, or request URLs with query strings.
      try {
        const payload=JSON.parse(requestShape.postData);
        const batchInspection=inspectCartBatch(requestShape);
        const knownPaths=[
          '/wc/store/v1/cart/add-item','/wc/store/v1/cart/update-item',
          '/wc/store/v1/cart/remove-item','/wc/store/v1/cart/update-customer',
          '/wc/store/v1/checkout','/wc/store/v1/batch',
        ];
        report.batchShapes.push({
          rootKeys:payload&&typeof payload==='object'&&!Array.isArray(payload)
            ?Object.keys(payload).map(k=>['requests','validation'].includes(k)?k:'[unexpected]').sort():[],
          requestCount:Array.isArray(payload?.requests)?payload.requests.length:null,
          operations:Array.isArray(payload?.requests)?payload.requests.map(op=>({
            method:['GET','POST','PUT','PATCH','DELETE'].includes(op?.method)?op.method:'[other]',
            path:typeof op?.path==='string'&&knownPaths.includes(op.path.split('?')[0])?op.path.split('?')[0]:'[unknown]',
            operationFieldNames:batchInspection.metadata.operationFieldNames,
            dataFieldNames:batchInspection.metadata.dataFieldNames,
            dataType:batchInspection.metadata.dataType,
            dataKeyType:batchInspection.metadata.dataKeyType,
            bodyKeyType:batchInspection.metadata.bodyKeyType,
            dataBodyKeyMatch:batchInspection.metadata.dataBodyKeyMatch,
            cacheType:batchInspection.metadata.cacheType,
            cacheNoStore:batchInspection.metadata.cacheNoStore,
            headerCount:batchInspection.metadata.headerCount,
            allowedQueryParameterNames:batchInspection.metadata.allowedQueryParameterNames,
            queryParameterNames:batchInspection.metadata.queryParameterNames,
            queryParameterTypes:batchInspection.metadata.queryParameterTypes,
            effectiveParameterNames:batchInspection.metadata.effectiveParameterNames,
            effectiveParameterTypes:batchInspection.metadata.effectiveParameterTypes,
            bodyKeys:op?.body&&typeof op.body==='object'&&!Array.isArray(op.body)
              ?Object.keys(op.body).map(k=>['key','quantity','id'].includes(k)?k:'[unexpected]').sort():[],
            headerNames:op?.headers&&typeof op.headers==='object'&&!Array.isArray(op.headers)
              ?Object.keys(op.headers).map(k=>k.toLowerCase()==='nonce'?'nonce':'[unexpected]').sort():[],
            nestedBatch:typeof op?.path==='string'&&/\/batch(?:\/|$)/.test(op.path),
          })):[],
          rejectionReasons:batchInspection.allowed
            ?(BATCH_REMOVE_CANDIDATE_ENABLED?[]:['feature-disabled'])
            :batchInspection.reasons,
        });
      } catch { report.batchShapes.push({parseable:false,rejectionReasons:['malformed-json']}); }
    }
    // Batch is deny-only unless the explicit focused acceptance opt-in has
    // validated the exact removal request shape.
    if(isAllowedCartWrite(requestShape)
        ||(BATCH_REMOVE_CANDIDATE_ENABLED&&isAllowedCartBatch(requestShape)))return route.continue();
    report.blockedWrites++;
    // Deliberately record only method, path and resource type, never body,
    // headers, query strings, cookies, nonces, tokens or cart keys.
    const storeApiPath=safeStoreRoute(u.pathname);
    const path=storeApiPath!=='/wp-json/wc/store/v1/[other]'?storeApiPath
      :u.pathname==='/checkout/'?'/checkout/'
      :u.pathname==='/cart/'?'/cart/'
      :u.pathname.startsWith('/wp-json/wc/store/v1/')?storeApiPath:'[other]';
    report.blockedWriteEvents.push({method,path,resourceType:req.resourceType()});
    return route.abort();
  });
  context.on('page',page=>{
    page.on('request',req=>{
      const u=new URL(req.url());
      if(u.origin===origin&&u.pathname.startsWith('/wp-json/wc/store/v1/')) {
        const route=safeStoreRoute(u.pathname);
        const kind=route.endsWith('/batch')?'batch'
          :route.endsWith('/update-customer')?'client-customer-update'
          :route.endsWith('/checkout')?'checkout-api'
          :route.endsWith('/cart')&&req.method()==='GET'?'cart-hydration'
          :'store-api';
        report.storeApiEvents.push({event:'request',method:req.method(),path:route,kind});
      }
    });
    page.on('response',response=>{
      const u=new URL(response.url());
      if(u.origin===origin&&u.pathname.startsWith('/wp-json/wc/store/v1/')) {
        report.storeApiEvents.push({event:'response',method:response.request().method(),path:safeStoreRoute(u.pathname),status:response.status()});
      }
    });
  });
  return {context,allowedCartKeys};
}
async function open(page,path) {
  const target=new URL(path,origin);
  assert.equal(target.origin,origin);
  const res=await page.goto(target.href,{waitUntil:'domcontentloaded',timeout:20000});
  assert.equal(res?.status(),200,'Expected HTTP 200 for '+target.pathname);
  assert.equal(new URL(page.url()).origin,origin);
  const robots=await page.locator('meta[name="robots"]').getAttribute('content').catch(()=>null);
  assert(robots?.includes('noindex'),'QA page must be noindex: '+target.pathname);
  return {statusCode:res.status(),path:target.pathname};
}
async function audit(page,label) {
  await page.evaluate(()=>document.fonts.ready);
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
  const navigation=await page.evaluate(()=>{
    const n=performance.getEntriesByType('navigation')[0];
    return n?{duration:Math.round(n.duration),domContentLoaded:Math.round(n.domContentLoadedEventEnd),transferSize:n.transferSize}:null;
  });
  report.performance.push({label,navigation});
  if(label.endsWith('-320')||label.endsWith('-1440')||label.includes('filled-320')||label.includes('filled-1440'))
    await page.screenshot({path:join(reportDir,label+'.png'),fullPage:true});
  await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
  const axe=await page.evaluate(tags=>window.axe.run(document,{runOnly:{type:'tag',values:tags}}),tags);
  const violations=axe.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.map(n=>n.target)}));
  report.axe.push({label,overflow,violations});
  assert(overflow<=1,'Horizontal overflow at '+label+': '+overflow);
  assert.equal(violations.length,0,'Accessibility violations at '+label);
  return {overflow,axeViolations:violations.length};
}
async function readCart(page){
  return page.evaluate(async()=>{
    const response=await fetch('/wp-json/wc/store/v1/cart',{credentials:'same-origin',cache:'no-store'});
    if(!response.ok)throw Error('Store cart GET '+response.status);
    const cart=await response.json();
    return {items:cart.items.map(x=>({id:x.id,key:x.key,quantity:x.quantity})),currency:cart.totals?.currency_code,nonce:response.headers.get('Nonce')};
  });
}
async function waitCartControl(locator,label){
  await locator.waitFor({state:'visible',timeout:15000}).catch(()=>{throw new Error(`Cart ${label} control did not become visible after hydration`);});
}
async function quantityControlsSnapshot(page){
  return page.evaluate(()=>{
    const visible=el=>{
      const style=getComputedStyle(el),rect=el.getBoundingClientRect();
      return style.visibility!=='hidden'&&style.display!=='none'&&rect.width>0&&rect.height>0;
    };
    const safeClass=el=>[...el.classList].map(name=>/^[a-zA-Z0-9_-]{1,80}$/.test(name)?name:'[redacted]');
    const buttons=[...document.querySelectorAll(
      '.wc-block-components-quantity-selector button, .wc-block-cart-item__quantity button, button[aria-label*="quantity" i]'
    )];
    const inputs=[...document.querySelectorAll(
      '.wc-block-components-quantity-selector input, .wc-block-cart-item__quantity input'
    )];
    return {
      buttons:buttons.map(el=>({
        accessibleName:(el.getAttribute('aria-label')||el.getAttribute('title')||'').slice(0,100),
        text:(el.innerText||el.textContent||'').trim().replace(/\s+/g,' ').slice(0,80),
        class:safeClass(el),visible:visible(el),disabled:Boolean(el.disabled)||el.getAttribute('aria-disabled')==='true',
      })),
      inputs:inputs.map(el=>({
        accessibleName:(el.getAttribute('aria-label')||el.getAttribute('name')||'').slice(0,100),
        text:(el.getAttribute('value')||'').slice(0,40),
        class:safeClass(el),visible:visible(el),disabled:Boolean(el.disabled)||el.getAttribute('aria-disabled')==='true',
        value:/^\d{1,3}$/.test(el.value)?el.value:'[non-numeric]',
      })),
    };
  });
}
async function clickCartMutation(page,locator,action,expectedCartKey){
  const path=`/wc/store/v1/cart/${action}`;
  let match={kind:null,index:-1};
  const operationMatches=req=>{
    const u=new URL(req.url());
    if(u.origin!==origin)return false;
    if(u.pathname==='/wp-json'+path||u.pathname===path) {
      try {
        const body=JSON.parse(req.postData()||'{}');
        if(req.method()==='POST'&&body.key===expectedCartKey){match={kind:'direct',index:-1};return true;}
      } catch {}
    }
    if(u.pathname==='/wp-json/wc/store/v1/batch'||u.pathname==='/wc/store/v1/batch') {
      const index=batchOperationIndex(req.postData()||'',path,expectedCartKey);
      if(index>=0){match={kind:'batch',index};return true;}
    }
    return false;
  };
  const operationRequestPromise=page.waitForRequest(operationMatches,{timeout:10000}).catch(()=>null);
  const responsePromise=page.waitForResponse(response=>{
    return operationMatches(response.request());
  },{timeout:10000}).catch(()=>null);
  await locator.click();
  const operationRequest=await operationRequestPromise;
  const response=await responsePromise;
  if(!response&&match.kind==='batch'&&operationRequest)
    return {transport:'batch',blocked:true,operationIndex:match.index};
  if(!response)throw new Error(`No Store API ${action} response; request may have been locally blocked.`);
  if(match.kind==='direct') {
    if(response.status()===403)throw new Error(`QA REST guard returned 403 for cart ${action}.`);
    assert(response.ok(),`Store API cart ${action} returned ${response.status()}`);
    return {transport:'direct',httpStatus:response.status(),operationStatus:response.status()};
  }
  assert.equal(match.kind,'batch','Could not correlate cart response to request operation');
  assert(response.ok(),`Outer Store API batch returned ${response.status()}`);
  const data=await response.json();
  const operationStatus=batchOperationStatus(data,match.index);
  assert.notEqual(operationStatus,null,`Batch response is missing an integer HTTP status for cart ${action}`);
  assert(Number.isInteger(operationStatus),`Batch response status is not an integer for cart ${action}`);
  if(operationStatus===403)throw new Error(`Store API batch operation returned 403 for cart ${action}.`);
  assert(operationStatus>=200&&operationStatus<300,`Store API batch cart ${action} operation returned ${operationStatus}`);
  return {transport:'batch',httpStatus:response.status(),operationStatus};
}
async function syntheticProductHref(page,slug){
  // Avoid exact accessible-name matching: theme image alt text may be included
  // before the product title in the link's computed accessible name.
  const link=page.locator(syntheticProductLinkSelector(slug)).first();
  const href=await link.getAttribute('href');
  assert(href,'Synthetic product link missing for '+slug);
  const target=new URL(href,origin);
  assert.equal(target.origin,origin,'Synthetic product link must remain same-origin');
  assert.equal(target.pathname,`/product/${slug}/`,'Synthetic product link path mismatch');
  return href;
}
try {
  if(!focused) {
  for(const path of ['/','/shop/','/cart/','/checkout/','/my-account/','/wp-admin/','/wp-json/','/wp-json/wc/store/v1/cart']){
    await runCase('anonymous '+path,async()=>{
      const res=await api.get(origin+path,{maxRedirects:0});
      assert.equal(res.status(),401);
      return {statusCode:res.status()};
    });
  }
  const redirect=await api.get('http://qa.bakata.store/',{maxRedirects:0});
  report.cases.push({name:'HTTP redirects to HTTPS',status:redirect.status()===301||redirect.status()===308?'PASS':'FAIL',statusCode:redirect.status(),location:'https://qa.bakata.store/'});
  assert(['https://qa.bakata.store/','https://qa.bakata.store'].includes(redirect.headers().location),'HTTP must redirect to the QA HTTPS origin');
  }
  let checkoutPaymentUnavailable=false;
  for(const width of (focused?[1024]:[320,375,768,1024,1440])){
    const {context,allowedCartKeys}=await contextFor(width);
    const page=await context.newPage();
    page.setDefaultTimeout(12000);
    page.on('pageerror',error=>report.browserErrors.push({width,type:'pageerror',message:safeError(error)}));
    page.on('console',message=>{
      if(message.type()==='error')report.browserErrors.push({width,type:'console',message:safeError(message.text())});
    });
    page.on('requestfailed',req=>{
      const u=new URL(req.url());
      if(u.origin===origin) {
        const entry={width,method:req.method(),path:u.pathname,resourceType:req.resourceType(),error:safeError(req.failure()?.errorText??'request failed')};
        if(req.failure()?.errorText==='net::ERR_ABORTED')report.cancelledRequests.push(entry);
        else report.failedRequests.push(entry);
      }
    });
    page.on('response',res=>{
      const u=new URL(res.url());
      if(u.origin===origin&&res.status()>=400)report.httpErrors.push({width,method:res.request().method(),path:u.pathname,status:res.status()});
      if(u.origin===origin&&res.status()===403){
        report.guardResponses.push({width,method:res.request().method(),path:u.pathname,status:403});
      }
    });
    try{
      if(!focused) {
      await runCase(width+' homepage',async()=>{
        await open(page,'/');
        assert(await page.getByText('QA — datos sintéticos',{exact:false}).first().isVisible());
        const menu=page.locator('summary[aria-label="Menú de navegación"]');
        if(width<=768) {
          await menu.focus();
          await page.keyboard.press('Enter');
          assert(await menu.evaluate(el=>el.parentElement.open),'Mobile navigation did not open by keyboard');
          await page.keyboard.press('Enter');
          assert(!(await menu.evaluate(el=>el.parentElement.open)),'Mobile navigation did not close by keyboard');
        }
        const result=await audit(page,'home-'+width);
        return {...result,viewport:width};
      });
      await runCase(width+' catalog',async()=>{
        await open(page,'/shop/');
        const products=await page.evaluate(async()=>{
          const r=await fetch('/wp-json/wc/store/v1/products?search=QA-SYN-',{credentials:'same-origin',cache:'no-store'});
          if(!r.ok)throw Error('Store products GET '+r.status);
          return (await r.json()).map(p=>({sku:p.sku,name:p.name,id:p.id,currency:p.prices?.currency_code,imageCount:p.images?.length}));
        });
        assert.deepEqual(new Set(products.map(x=>x.sku)),new Set(['QA-SYN-001','QA-SYN-002','QA-SYN-003']));
        for(const product of products)assert(await page.getByText(product.name,{exact:true}).first().isVisible(),'Missing '+product.name);
        const categoryLinks=await page.locator('a[href*="/product-category/"]').count();
        const initialCatalogAudit=await audit(page,'shop-'+width);
        await page.getByLabel('Precio mínimo (COP)').fill('70000');
        await page.getByLabel('Precio máximo (COP)').fill('80000');
        await page.getByRole('button',{name:'Filtrar por precio'}).click();
        await page.waitForURL('**min_price=70000**');
        assert.equal(await page.locator('.products .product').count(),1,'Price filter should return one synthetic product');
        assert(await page.getByText('[QA] Botella sintética',{exact:true}).isVisible(),'Price filter returned wrong product');
        await page.getByLabel('Precio mínimo (COP)').fill('500000');
        await page.getByLabel('Precio máximo (COP)').fill('600000');
        await page.getByRole('button',{name:'Filtrar por precio'}).click();
        await page.getByText(/No products were found/i).waitFor({state:'visible'});
        await page.goto(origin+'/shop/',{waitUntil:'domcontentloaded'});
        const search=page.getByRole('searchbox').first();
        await search.fill('[QA]');
        await search.press('Enter');
        await page.waitForURL('**/?s=%5BQA%5D&post_type=product');
        assert.equal(await page.locator('.products .product').count(),3,'Search should find all three QA products');
        await page.getByRole('searchbox').first().fill('qa-no-result-synthetic-xyz');
        await page.getByRole('searchbox').first().press('Enter');
        await page.getByText(/No products were found/i).waitFor({state:'visible'});
        return {...initialCatalogAudit,viewport:width,skus:products.map(p=>p.sku),productsHaveImages:products.every(p=>p.imageCount>0),categoryLinks,priceFilterMatches:1,emptyPriceFilter:true,searchMatches:3,emptySearch:true};
      });
      await runCase(width+' product',async()=>{
        await open(page,'/shop/');
        const href=await syntheticProductHref(page,'qa-organizador-sintetico');
        await open(page,href);
        assert(await page.locator('.single_add_to_cart_button:not(.bk-buy-now,[hidden])').first().isVisible());
        const product=await page.evaluate(async()=>{
          const r=await fetch('/wp-json/wc/store/v1/products?search=QA-SYN-001',{credentials:'same-origin',cache:'no-store'});
          if(!r.ok)throw Error('Store product GET '+r.status);
          const p=(await r.json())[0];
          return {sku:p?.sku,currency:p?.prices?.currency_code,price:p?.prices?.price,stock:p?.is_in_stock,imageCount:p?.images?.length};
        });
        assert.equal(product.sku,'QA-SYN-001');
        assert.equal(product.currency,'COP');
        assert.equal(product.stock,true);
        const result=await audit(page,'product-'+width);
        return {...result,viewport:width,sku:product.sku,currency:product.currency,priceMinor:product.price,stock:product.stock,imageCount:product.imageCount};
      });
      await runCase(width+' empty cart',async()=>{
        await open(page,'/cart/');
        const state=await readCart(page);
        assert.equal(state.items.length,0,'Fresh browser context must start empty');
        const result=await audit(page,'cart-empty-'+width);
        return {...result,viewport:width,cartItems:state.items.length,currency:state.currency};
      });
      }
      const prepareCartScenario=async(context,page,quantity)=>{
        await open(page,'/shop/');
        const href=await syntheticProductHref(page,'qa-organizador-sintetico');
        await open(page,href);
        for(let n=0;n<quantity;n++)await page.locator('.single_add_to_cart_button:not(.bk-buy-now,[hidden])').first().click();
        await open(page,'/cart/');
        const cart=await readCart(page);
        assert.equal(cart.items.length,1,'Scenario must contain exactly one synthetic cart line');
        assert.equal(cart.items[0].id,10,'Scenario may use only QA-SYN-001');
        assert.equal(cart.items[0].quantity,quantity,'Scenario initial quantity mismatch');
        assert.equal(cart.currency,'COP');
        assert(cart.items[0].key,'Store API cart item key missing');
        // Keys are retained only for the request allowlist, never serialized.
        context.allowedCartKeys.add(cart.items[0].key);
        return cart;
      };
      const runCartScenario=async(name,initialQuantity,fn)=>{
        await runCase(`${width} cart ${name}`,async()=>{
          const scenario=await contextFor(width);
          const scenarioPage=await scenario.context.newPage();
          scenarioPage.setDefaultTimeout(12000);
          const started=Date.now();
          try {
            const initial=await prepareCartScenario(scenario,scenarioPage,initialQuantity);
            const details=await fn(scenarioPage,initial);
            report.cartSubphases.push({width,name,status:details?.blocked?'BLOCKED':'PASS',ms:Date.now()-started,...(details??{})});
            return {status:details?.blocked?'BLOCKED':'PASS',viewport:width,initialQuantity,...details};
          } catch(error) {
            report.cartSubphases.push({width,name,status:'FAIL',ms:Date.now()-started,error:safeError(error)});
            throw error;
          } finally {
            await scenario.context.close();
          }
        });
      };
      await runCartScenario('increment + reload',2,async(scenarioPage,initial)=>{
        const before=await quantityControlsSnapshot(scenarioPage);
        const plus=scenarioPage.getByRole('button',{name:/increase quantity/i}).first();
        await waitCartControl(plus,'increase quantity');
        await clickCartMutation(scenarioPage,plus,'update-item',initial.items[0].key);
        assert.equal((await readCart(scenarioPage)).items[0].quantity,3,'Increment should produce quantity 3');
        await scenarioPage.reload({waitUntil:'domcontentloaded'});
        const persisted=await readCart(scenarioPage);
        assert.equal(persisted.items[0].quantity,3,'Increment must persist after reload');
        await waitCartControl(scenarioPage.getByRole('button',{name:/increase quantity/i}).first(),'increase quantity');
        const afterReload=await quantityControlsSnapshot(scenarioPage);
        report.quantityControlDom.push({width,scenario:'increment',beforeReload:before,afterReload});
        return {persistedQuantity:persisted.items[0].quantity};
      });
      await runCartScenario('decrement + reload',2,async(scenarioPage,initial)=>{
        const before=await quantityControlsSnapshot(scenarioPage);
        await scenarioPage.reload({waitUntil:'domcontentloaded'});
        const cartAfterReload=await readCart(scenarioPage);
        assert.equal(cartAfterReload.items[0].quantity,2,'Decrement scenario must retain initial quantity 2 after reload');
        await waitCartControl(scenarioPage.getByRole('button',{name:/increase quantity/i}).first(),'increase quantity (hydration proxy)');
        const afterReload=await quantityControlsSnapshot(scenarioPage);
        report.quantityControlDom.push({width,scenario:'decrement',beforeReload:before,afterReload});
        const minus=scenarioPage.getByRole('button',{name:SYNTHETIC_DECREASE_QUANTITY_NAME}).first();
        await waitCartControl(minus,'decrease quantity');
        await clickCartMutation(scenarioPage,minus,'update-item',initial.items[0].key);
        const afterMutation=await readCart(scenarioPage);
        assert.equal(afterMutation.items[0].quantity,1,'Decrement should produce quantity 1');
        await scenarioPage.reload({waitUntil:'domcontentloaded'});
        const persistedAfterDecrement=await readCart(scenarioPage);
        assert.equal(persistedAfterDecrement.items[0].quantity,1,'Decremented quantity must persist after reload');
        return {persistedInitialQuantity:cartAfterReload.items[0].quantity,decrementedQuantity:afterMutation.items[0].quantity,persistedAfterDecrement:persistedAfterDecrement.items[0].quantity};
      });
      await runCartScenario(`remove (${batchAuthorization})`,1,async(scenarioPage,initial)=>{
        const remove=scenarioPage.getByRole('button',{name:/remove/i}).first();
        await waitCartControl(remove,'remove');
        const result=await clickCartMutation(scenarioPage,remove,'remove-item',initial.items[0].key);
        if(allowValidatedBatchRemove) {
          assert(!result.blocked,`Opt-in batch remove was blocked locally; reasons: ${(report.batchShapes.at(-1)?.rejectionReasons??['no-sanitized-batch-shape']).join(',')}`);
          assert.equal(result.transport,'batch',`Opt-in acceptance expected batch transport, received ${result.transport}`);
          assert.equal(result.operationStatus,200,`Batch remove expected internal HTTP 200, received ${String(result.operationStatus)}`);
        }
        if(result.blocked) {
          assert(report.batchShapes.length>0,'Blocked batch removal did not produce a sanitized batch shape');
          return {batchRemovalBlocked:true,removed:false,batchAuthorization,transport:result.transport,operationIndex:result.operationIndex,blocked:true};
        }
        const cart=await readCart(scenarioPage);
        assert.equal(cart.items.length,0,'Direct remove must empty its isolated synthetic cart');
        await scenarioPage.reload({waitUntil:'domcontentloaded'});
        const persistedCart=await readCart(scenarioPage);
        assert.equal(persistedCart.items.length,0,'Removal must remain empty after reload');
        return {batchRemovalBlocked:false,removed:true,batchAuthorization,transport:result.transport,operationHttpStatus:result.operationStatus??result.httpStatus,persistedEmptyAfterReload:true};
      });
    } finally {await context.close();}
  }
  {
    // Keep this read-only gate independent of product/cart mutations so a
    // cart regression cannot hide the current payment-provider status.
    const {context}=await contextFor(1024);
    const page=await context.newPage();
    page.setDefaultTimeout(12000);
    try {
      await runCase('BQA-06 checkout diagnostic aggregate (component results below)',async()=>{
        // WooCommerce correctly redirects an empty-cart checkout to /cart/.
        // Verify that contract, then seed only the synthetic product using the
        // already-allowlisted native product form before inspecting checkout.
        await open(page,'/checkout/');
        assert.equal(new URL(page.url()).pathname,'/cart/','Empty cart should redirect checkout to cart');
        assert.equal((await readCart(page)).items.length,0,'Checkout diagnostic context should start empty');
        await open(page,'/shop/');
        const productHref=await syntheticProductHref(page,'qa-organizador-sintetico');
        await open(page,productHref);
        await page.locator('.single_add_to_cart_button:not(.bk-buy-now,[hidden])').first().click();
        await open(page,'/cart/');
        const seededCart=await readCart(page);
        assert.equal(seededCart.items.length,1,'Checkout diagnostic must have exactly one synthetic item');
        assert.equal(seededCart.items[0].id,10,'Checkout diagnostic may use only QA-SYN-001');
        assert.equal(seededCart.items[0].quantity,1,'Checkout diagnostic quantity must remain one');

        const checkoutWrites=[];
        page.on('request',req=>{
          const u=new URL(req.url());
          if(u.origin===origin&&u.pathname==='/wp-json/wc/store/v1/checkout'&&req.method()!=='GET') {
            checkoutWrites.push(req.method());
          }
        });
        const checkoutHydrationRequestPromise=page.waitForRequest(req=>{
          const u=new URL(req.url());
          return u.origin===origin&&u.pathname==='/wp-json/wc/store/v1/checkout'&&req.method()==='GET';
        },{timeout:5000}).catch(()=>null);
        await open(page,'/checkout/');
        assert.equal(new URL(page.url()).pathname,'/checkout/');
        const checkoutHydrationRequest=await checkoutHydrationRequestPromise;
        let checkoutHydrationStatus=null;
        if(checkoutHydrationRequest) {
          const hydrationResponse=await checkoutHydrationRequest.response().catch(()=>null);
          checkoutHydrationStatus=hydrationResponse?.status()??null;
        }
        // Independent, explicit Store API GET on this same seeded browser
        // session. It does not stand in for Checkout Block hydration.
        const checkoutApi=await page.evaluate(async(nonce)=>{
          if(!nonce) return {status:0,ok:false,data:null,nonceAvailable:false};
          const response=await fetch('/wp-json/wc/store/v1/checkout',{method:'GET',credentials:'same-origin',cache:'no-store',headers:{Nonce:nonce}});
          let data=null;
          try { data=await response.json(); } catch {}
          return {status:response.status,ok:response.ok,data,nonceAvailable:true};
        },seededCart.nonce);
        assert.equal(checkoutApi.status,200,'Explicit Store API checkout GET must succeed');
        const checkoutData=checkoutApi.data;
        assert.equal(checkoutData.order_id,0,'Fresh checkout GET must not materialize a draft order');
        assert.equal(checkoutData.status,'checkout-draft','Expected non-persisted checkout draft response');
        assert(checkoutWrites.every(method=>method==='POST'),'Unexpected non-GET checkout mutation observed');
        const blockedCheckoutPostCount=report.blockedWriteEvents.filter(event=>event.path==='/wp-json/wc/store/v1/checkout'&&event.method==='POST').length;
        assert.equal(blockedCheckoutPostCount,checkoutWrites.length,'Every automatic checkout POST must be blocked by the local guard');
        const payment=await page.locator('text=/no payment methods available/i').count();
        checkoutPaymentUnavailable=payment>0;
        const checkoutVisible=await page.locator('.wp-block-woocommerce-checkout, .wc-block-checkout').first().isVisible().catch(()=>false);
        const checkoutFields=await page.locator('input[required]').evaluateAll(fields=>fields.map(f=>({name:f.name,type:f.type,autocomplete:f.autocomplete})));
        const checkoutFieldsComplete=checkoutFields.some(f=>f.name==='contact_email'&&f.type==='email')
          &&checkoutFields.some(f=>f.name==='billing_first_name');
        const result=await audit(page,'checkout-1024');
        const blockedCheckoutPosts=checkoutWrites.filter(method=>method==='POST').length;
        report.cases.push({
          name:'Checkout visual presentation',
          status:checkoutVisible&&checkoutFieldsComplete?'PASS':'FAIL',
          blockVisible:checkoutVisible,
          requiredFieldCount:checkoutFields.length,
          requiredGuestFieldsPresent:checkoutFieldsComplete,
        });
        report.cases.push({
          name:'Explicit checkout API GET',
          status:checkoutApi.status===200&&checkoutData.order_id===0?'PASS':'FAIL',
          httpStatus:checkoutApi.status,
          nonceAvailable:checkoutApi.nonceAvailable,
          orderId:checkoutData.order_id,
          returnedStatus:checkoutData.status,
          persistedOrdersBeforeAfter:'not queried by browser harness',
        });
        report.cases.push({
          name:'Checkout Block hydration',
          status:checkoutHydrationStatus===200?'PASS':checkoutHydrationRequest?'BLOCKED':'NOT_OBSERVED',
          httpStatus:checkoutHydrationStatus,
          requestObserved:Boolean(checkoutHydrationRequest),
          blockedPostObserved:blockedCheckoutPosts>0,
          note:checkoutHydrationStatus===200?'Hydration GET succeeded.':'No successful Checkout Block hydration; explicit API GET is reported separately.',
        });
        report.cases.push({
          name:'Checkout order creation side effect',
          status:'NOT_OBSERVED',
          orderIdReturnedByExplicitGet:checkoutData.order_id,
          postAttempted:blockedCheckoutPosts>0,
          postAllowed:false,
          note:'Browser report cannot query persisted orders; automatic checkout POST was blocked before reaching WordPress.',
        });
        report.cases.push({
          name:'Automatic checkout POST safety',
          status:blockedCheckoutPosts>0?'BLOCKED':'NOT_OBSERVED',
          observedCount:blockedCheckoutPosts,
          blockedCount:blockedCheckoutPostCount,
          checkoutMutationPolicy:'blocked',
        });
        assert(checkoutVisible&&checkoutFieldsComplete,'Checkout visual presentation/required guest fields missing');
        return {status:'OBSERVATION_ONLY',...result,emptyCartRedirected:true,seededProduct:'QA-SYN-001',cartQuantity:seededCart.items[0].quantity,checkoutApiGetAccepted:checkoutApi.status===200,explicitCheckoutGetMethod:'GET',explicitCheckoutGetStatus:checkoutApi.status,returnedOrderId:checkoutData.order_id,returnedStatus:checkoutData.status,checkoutBlockVisible:checkoutVisible,checkoutHydrationRequestObserved:Boolean(checkoutHydrationRequest),checkoutHydrationHttpStatus:checkoutHydrationStatus,checkoutHydrationAccepted:checkoutHydrationStatus===200,checkoutHydrationStatus:checkoutHydrationStatus===200?'PASS':checkoutHydrationRequest?'BLOCKED':'NOT_OBSERVED',checkoutAutoPostObserved:blockedCheckoutPosts>0,checkoutAutoPostBlocked:blockedCheckoutPosts>0,checkoutWrites:checkoutWrites.length,paymentMethodsUnavailable:payment>0,requiredFieldCount:checkoutFields.length,submitted:false};
      });
    } finally {await context.close();}
  }
  report.cases.push({
    name:'BQA-06 payment sandbox acceptance',
    status:'BLOCKED',
    reason:checkoutPaymentUnavailable
      ? 'No payment methods are configured; checkout remains read-only and no payment was enabled.'
      : 'A read-only browser check cannot validate a payment integration; no sandbox credentials or payment submission were authorized.',
  });
  if(!focused) {
    const {context}=await contextFor(1024);
    const page=await context.newPage();
    page.setDefaultTimeout(12000);
    try {
      await runCase('BQA-07 account and password-reset read-only',async()=>{
        await open(page,'/my-account/');
        assert(await page.getByRole('textbox',{name:/username or email address/i}).count());
        assert(await page.getByRole('link',{name:/lost your password/i}).count());
        const register=await page.getByRole('heading',{name:/register/i}).count();
        await open(page,'/my-account/lost-password/');
        assert(await page.locator('input[name="user_login"]').isVisible());
        assert.equal(await page.locator('form').filter({has:page.locator('input[name="wc_reset_password"]')}).count(),1);
        return {loginVisible:true,registrationVisible:register>0,resetFormVisible:true,resetSubmitted:false,usersCreated:false};
      });
      await runCase('BQA-08 wp-admin and Intelligence require operator WP session',async()=>{
        const admin=await page.goto(origin+'/wp-admin/',{waitUntil:'domcontentloaded'});
        assert(new URL(page.url()).pathname.includes('wp-login.php'),'wp-admin should require WordPress login');
        const intelligence=await page.goto(origin+'/wp-admin/admin.php?page=bakata-intelligence',{waitUntil:'domcontentloaded'});
        assert(new URL(page.url()).pathname.includes('wp-login.php'),'Intelligence should require WordPress login');
        return {status:'BLOCKED',reason:'No operator-provided WordPress QA session in the isolated Playwright context; no login or admin mutation attempted.',adminStatus:admin?.status(),intelligenceStatus:intelligence?.status()};
      });
    } finally {await context.close();}
  }
} finally {
  await api.dispose();
  await browser.close();
  report.summary={
    total:report.cases.length,
    passed:report.cases.filter(c=>c.status==='PASS').length,
    failed:report.cases.filter(c=>c.status==='FAIL').length,
    blocked:report.cases.filter(c=>c.status==='BLOCKED').length,
    notObserved:report.cases.filter(c=>c.status==='NOT_OBSERVED').length,
    observationOnly:report.cases.filter(c=>c.status==='OBSERVATION_ONLY').length,
  };
  report.finishedAt=new Date().toISOString();
  await writeFile(join(reportDir,'report.json'),JSON.stringify(report,null,2),{mode:0o600});
  console.log(JSON.stringify({reportDir,summary:report.summary,blockedExternal:report.blockedExternal,blockedWrites:report.blockedWrites}));
}
process.exitCode=report.summary.failed?1:0;
