import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
import {chromium,request} from 'playwright';

const require=createRequire(import.meta.url);
const origin='https://qa.bakata.store';
assert.equal(process.env.BAKATA_QA_LIVE,'YES_QA_ONLY','Explicit QA-only opt-in required');
const username=process.env.BAKATA_QA_HTTP_USER;
const password=process.env.BAKATA_QA_HTTP_PASSWORD;
assert.equal(username,'qa-review','Expected QA reviewer account');
assert(password && password.length>=16,'Supply QA HTTP password locally');
const reportDir=join(tmpdir(),'bakata-qa-'+randomUUID());
await mkdir(reportDir,{mode:0o700});
const report={origin,startedAt:new Date().toISOString(),cases:[],blockedExternal:0,blockedWrites:0,guardResponses:[],axe:[]};
const tags=['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa'];
const api=await request.newContext();
const browser=await chromium.launch({headless:true});
function safeError(error) {
  return String(error?.message??error).split(password).join('[REDACTED]').slice(0,500);
}
async function runCase(name,fn) {
  const start=Date.now();
  try {await fn();report.cases.push({name,status:'PASS',ms:Date.now()-start});}
  catch(error){report.cases.push({name,status:'FAIL',ms:Date.now()-start,error:safeError(error)});}
}
async function contextFor(width) {
  const context=await browser.newContext({
    viewport:{width,height:900},locale:'es-CO',reducedMotion:'reduce',
    serviceWorkers:'block',acceptDownloads:false,
    httpCredentials:{username,password,origin},
  });
  await context.route('**/*',route=>{
    const req=route.request(),u=new URL(req.url()),method=req.method();
    if(u.origin!==origin){report.blockedExternal++;return route.abort();}
    if(['GET','HEAD','OPTIONS'].includes(method))return route.continue();
    const rest=u.searchParams.get('rest_route')??u.pathname;
    const ajax=u.searchParams.get('wc-ajax');
    const cartApi=/^\/(?:wp-json\/)?wc\/store\/v1\/cart\/(?:add-item|update-item|remove-item)\/?$/.test(rest);
    const nativeCart=!u.searchParams.has('rest_route')&&!ajax&&(
      u.pathname==='/cart/'||/^\/product\/[^/]+\/$/.test(u.pathname));
    if(method==='POST'&&(cartApi||nativeCart))return route.continue();
    report.blockedWrites++;return route.abort();
  });
  return context;
}
async function open(page,path) {
  const target=new URL(path,origin);
  assert.equal(target.origin,origin);
  const res=await page.goto(target.href,{waitUntil:'domcontentloaded',timeout:20000});
  assert.equal(res?.status(),200,'Expected HTTP 200 for '+target.pathname);
  assert.equal(new URL(page.url()).origin,origin);
}
async function audit(page,label) {
  await page.evaluate(()=>document.fonts.ready);
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
  await page.screenshot({path:join(reportDir,label+'.png'),fullPage:true});
  await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
  const axe=await page.evaluate(tags=>window.axe.run(document,{runOnly:{type:'tag',values:tags}}),tags);
  const violations=axe.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.map(n=>n.target)}));
  report.axe.push({label,overflow,violations});
  assert(overflow<=1,'Horizontal overflow at '+label+': '+overflow);
  assert.equal(violations.length,0,'Accessibility violations at '+label);
}
async function readCart(page){
  return page.evaluate(async()=>{
    const response=await fetch('/wp-json/wc/store/v1/cart',{credentials:'same-origin',cache:'no-store'});
    if(!response.ok)throw Error('Store cart GET '+response.status);
    const cart=await response.json();
    return {items:cart.items.map(x=>({id:x.id,quantity:x.quantity})),currency:cart.totals?.currency_code};
  });
}
try {
  for(const path of ['/','/shop/','/cart/','/wp-admin/','/wp-login.php','/wp-json/']){
    await runCase('anonymous '+path,async()=>{
      const res=await api.get(origin+path,{maxRedirects:0});
      assert.equal(res.status(),401);
    });
  }
  for(const width of [375,1440]){
    const context=await contextFor(width);
    const page=await context.newPage();
    page.setDefaultTimeout(12000);
    page.on('response',res=>{
      const u=new URL(res.url());
      if(u.origin===origin&&res.status()===403){
        const rest=u.searchParams.get('rest_route')??u.pathname;
        report.guardResponses.push({width,method:res.request().method(),path:rest,status:403});
      }
    });
    try{
      await runCase(width+' homepage',async()=>{
        await open(page,'/');
        assert(await page.getByText('QA — datos sintéticos',{exact:false}).first().isVisible());
        await audit(page,'home-'+width);
      });
      await runCase(width+' catalog',async()=>{
        await open(page,'/shop/');
        for(const name of ['[QA] Organizador sintético','[QA] Botella sintética','[QA] Lámpara sintética']){
          assert(await page.getByText(name,{exact:true}).first().isVisible(),'Missing '+name);
        }
        await audit(page,'shop-'+width);
      });
      await runCase(width+' product',async()=>{
        await open(page,'/shop/');
        const link=page.getByRole('link',{name:'[QA] Organizador sintético',exact:true}).first();
        const href=await link.getAttribute('href');
        assert(href&&new URL(href,origin).pathname.startsWith('/product/'));
        await open(page,href);
        assert(await page.locator('.single_add_to_cart_button').first().isVisible());
        await audit(page,'product-'+width);
      });
      await runCase(width+' empty cart',async()=>{
        await open(page,'/cart/');
        const state=await readCart(page);
        assert.equal(state.items.length,0,'Fresh browser context must start empty');
        await audit(page,'cart-empty-'+width);
      });
      await runCase(width+' cart interaction',async()=>{
        await open(page,'/shop/');
        const href=await page.getByRole('link',{name:'[QA] Organizador sintético',exact:true}).first().getAttribute('href');
        assert(href&&new URL(href,origin).pathname.startsWith('/product/'));
        await open(page,href);
        await page.locator('.single_add_to_cart_button').first().click();
        await open(page,'/cart/');
        const initial=await readCart(page);
        assert.equal(initial.items.length,1,'Native add-to-cart must create one session item');
        assert.equal(initial.items[0].quantity,1);
        assert.equal(initial.currency,'COP');
        await audit(page,'cart-filled-'+width);
        // No checkout submission, no payment request, no admin write.
        await open(page,'/checkout/');
        assert.equal(new URL(page.url()).pathname,'/checkout/');
        await audit(page,'checkout-'+width);
      });
    } finally {await context.close();}
  }
} finally {
  await api.dispose();
  await browser.close();
  report.finishedAt=new Date().toISOString();
  report.summary={passed:report.cases.filter(c=>c.status==='PASS').length,failed:report.cases.filter(c=>c.status==='FAIL').length};
  await writeFile(join(reportDir,'report.json'),JSON.stringify(report,null,2),{mode:0o600});
  console.log(JSON.stringify({reportDir,summary:report.summary,blockedExternal:report.blockedExternal,blockedWrites:report.blockedWrites}));
}
process.exitCode=report.summary.failed?1:0;
