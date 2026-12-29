import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
const require = createRequire(import.meta.url);
assert.equal(process.env.BAKATA_CI_FIXTURES,'1');
const base = new URL(process.env.BAKATA_QA_BASE_URL || process.env.BAKATA_QA_URL || 'http://localhost:8080/');
assert(base.protocol === 'http:' && ['localhost','127.0.0.1'].includes(base.hostname), 'Only local HTTP fixtures are allowed');
const expectCart = process.env.BAKATA_EXPECT_CART_REDIRECT === '1';
const cartPath = process.env.BAKATA_EXPECT_CART_PATH || '/cart/';
assert(cartPath.startsWith('/') && !cartPath.startsWith('//') && !cartPath.includes('?') && !cartPath.includes('#'), 'Cart path must be local');
// Resolved against the store URL: works under a path prefix and with plain permalinks ('?page_id=N').
const checkout = new URL(process.env.BAKATA_EXPECT_CHECKOUT_PATH || 'checkout/', base);
const reports = new URL('./reports/',import.meta.url);
await mkdir(reports,{recursive:true});
const out = name => fileURLToPath(new URL(name,reports));
const browser = await chromium.launch();
const results = [], failures = [];
// Both actions keep WooCommerce's button class; these tell them apart.
const ADD='.single_add_to_cart_button:not(.bk-buy-now,[hidden])', BUY='.single_add_to_cart_button.bk-buy-now';
const tags = ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa'];
async function contextFor(width) {
  const context = await browser.newContext({viewport:{width,height:900},reducedMotion:'reduce'});
  await context.route('**/*',route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
  return context;
}
async function open(page, slug, name) {
  const response=await page.goto(new URL('product/'+slug+'/',base).href,{waitUntil:'load'});
  assert(response?.ok(),'Product request failed');
  await page.locator('.bk-product-detail .product_title').waitFor({state:'visible'});
  assert.equal(await page.locator('.product_title').innerText(),name);
  assert.equal(await page.getByRole('main').count(),1,'One main landmark');
  assert.equal(await page.locator('main h1').count(),1,'One product H1');
  await page.evaluate(()=>document.fonts.ready);
}
async function layout(width, slug, name) {
  const context=await contextFor(width);
  const page=await context.newPage();
  try {
    await open(page,slug,name);
    const gallery=page.locator('.bk-product-detail .woocommerce-product-gallery');
    await gallery.waitFor({state:'visible'});
    await page.waitForFunction(()=>Array.from(document.querySelectorAll('.woocommerce-product-gallery__image img')).some(img=>img.complete&&img.naturalWidth>0));
    assert.equal(await page.locator('.summary form.cart').count(),1);
    const guide=page.locator('.bk-product-purchase-guide');
    assert.equal(await guide.count(),slug==='ci-pdp-variable'?1:0,'Purchase guidance matches product type');
    if(slug==='ci-pdp-variable') {
      assert(await guide.isVisible(),'Variation guidance visible');
      assert.match(await guide.innerText(),/Selecciona una opción/);
    }
    for(const href of await page.locator('.bk-product-category-context a').evaluateAll(links=>links.map(link=>link.href))) {
      assert.equal(new URL(href).origin,base.origin,'Product category link must be local');
    }
    await actions(page);
    await serviceBelowSummary(page);
    assert.equal(await page.locator('.bk-product-service a').count(),1,'Only published CI shipping policy');
    assert.equal(await page.locator('.bk-product-service a').first().innerText(),'Información de envíos');
    assert(await page.locator('.woocommerce-tabs').isVisible(),'Native details tabs');
    const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
    assert(overflow<=1,'Horizontal overflow: '+overflow);
    await page.screenshot({path:out('product-'+slug+'-'+width+'.png'),fullPage:true});
    await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
    const axe=await page.evaluate(tags=>window.axe.run(document,{runOnly:{type:'tag',values:tags}}),tags);
    await writeFile(out('axe-product-'+slug+'-'+width+'.json'),JSON.stringify(axe,null,2));
    assert.equal(axe.violations.length,0,JSON.stringify(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)}))));
    results.push({width,slug,layout:'passed'});
  } catch(error) {
    failures.push({width,slug,error:String(error),url:page.url()});
    await page.screenshot({path:out('failure-product-'+slug+'-'+width+'.png'),fullPage:true}).catch(()=>{});
  } finally { await context.close(); }
}
async function actions(page) {
  const form=page.locator('.summary form.cart');
  await form.locator(ADD).waitFor({state:'visible'});
  assert.equal(await form.locator('button[type=submit][hidden]').evaluate(el=>getComputedStyle(el).display),'none','Default Enter submitter stays out of the layout');
  assert.deepEqual((await form.locator('button.single_add_to_cart_button:not([hidden])').allInnerTexts()).map(t=>t.trim()),['Comprar','Agregar al carrito'],'Comprar first, then add');
  const [quantity,buy,add]=await Promise.all(['.qty:not([type="hidden"])',BUY,ADD].map(selector=>form.locator(selector).boundingBox()));
  assert([quantity,buy,add].every(box=>box&&box.width>=44&&box.height>=44),'All purchase targets at least 44 px');
  assert(quantity.x+quantity.width<buy.x&&Math.min(quantity.y+quantity.height,buy.y+buy.height)>Math.max(quantity.y,buy.y),'Quantity and Buy share one row');
  assert(Math.abs(quantity.x-add.x)<=1&&Math.abs(buy.x+buy.width-add.x-add.width)<=1,'Both purchase rows have the same edges');
  assert(add.y>=Math.max(quantity.y+quantity.height,buy.y+buy.height)-1,'Add to cart is below the quantity and Buy row');
}
// The three service links sit under the summary card and above the details, never inside the card.
async function serviceBelowSummary(page, details='.woocommerce-tabs') {
  assert.equal(await page.locator('.bk-product-service').count(),1);
  assert.equal(await page.locator('.summary .bk-product-service').count(),0,'Links left the buy panel');
  const top=async s=>page.locator(s).first().boundingBox();
  const [summary,nav,below]=[await top('.bk-product-detail .summary'),await top('.bk-product-service'),await top(details)];
  assert(nav.y>=summary.y+summary.height-1,'Links below the summary card');
  assert(below.y>=nav.y+nav.height-1,'Links above the details');
}
async function nativeOnlyAction(width, slug, name, label, method, target) {
  const context=await contextFor(width);
  try {
    const page=await context.newPage();
    await open(page,slug,name);
    const form=page.locator('.summary form.cart');
    assert.equal(await form.locator(BUY).count(),0,'Native-only products have no Comprar');
    const button=form.locator(ADD);
    assert.equal(await button.count(),1);
    assert.equal((await button.innerText()).trim(),label);
    assert.deepEqual(await button.evaluate(el=>({
      action:new URL(el.form.action).pathname, method:el.form.method,
      background:getComputedStyle(el).backgroundColor, basis:getComputedStyle(el).flexBasis,
    })), {action:target,method,background:'rgb(31, 58, 55)',basis:width===320?'100%':'192px'});
    results.push({width,slug,nativeAction:'passed'});
  } finally { await context.close(); }
}
async function readCart(page) {
  return page.evaluate(async()=>{
    const link=document.querySelector('link[rel="https://api.w.org/"]')?.href;
    const url=link?new URL(link):new URL('/wp-json/',location.origin);
    if(url.origin!==location.origin) throw Error('Unexpected API origin');
    if(url.searchParams.has('rest_route')) url.searchParams.set('rest_route','/wc/store/v1/cart');
    else url.pathname=url.pathname.replace(/\/?$/,'/')+'wc/store/v1/cart';
    const response=await fetch(url,{credentials:'same-origin'});
    if(!response.ok) throw Error('Store API: '+response.status);
    return response.json();
  });
}
async function buy(slug,name,variable=false) {
  const context=await contextFor(375);
  const page=await context.newPage();
  try {
    await open(page,slug,name);
    const form=page.locator('.summary form.cart');
    const button=form.locator(ADD);
    let expectedId;
    if(variable) {
      const select=form.locator('select[name=attribute_color]');
      await select.waitFor({state:'visible'});
      // WooCommerce initializes asynchronously after its gallery. Observe the
      // actual selection-needed state rather than inspecting the initial HTML.
      const waitUnselected = async () => {
        await page.waitForFunction(() => {
          const f=document.querySelector('.summary .variations_form');
          const buttons=[...f?.querySelectorAll('.single_add_to_cart_button:not([hidden])')||[]];
          const wrap=f?.querySelector('.woocommerce-variation-add-to-cart');
          return buttons.length===2 && buttons.every(b=>b.classList.contains('wc-variation-selection-needed')
            && b.classList.contains('disabled'))
            && wrap?.classList.contains('woocommerce-variation-add-to-cart-disabled')
            && Number(f.querySelector('input[name=variation_id]')?.value)===0;
        }, undefined, {timeout:10000});
        assert.equal(await select.inputValue(),'','No initial variation selection');
        assert.equal(Number(await form.locator('input[name=variation_id]').inputValue()),0);
      };
      const selectAvailable = async () => {
        await select.selectOption({label:'Verde'});
        await page.waitForFunction(() => {
          const f=document.querySelector('.summary .variations_form');
          const buttons=[...f?.querySelectorAll('.single_add_to_cart_button:not([hidden])')||[]];
          return buttons.length===2 && buttons.every(b=>!b.disabled && !b.classList.contains('disabled'))
            && f.querySelector('.woocommerce-variation-add-to-cart')?.classList.contains('woocommerce-variation-add-to-cart-enabled')
            && Number(f.querySelector('input[name=variation_id]')?.value)>0;
        }, undefined, {timeout:10000});
        return Number(await form.locator('input[name=variation_id]').inputValue());
      };
      await waitUnselected();
      const firstId=await selectAvailable();
      // Clearing the attribute must disable buying again, without stale IDs.
      await select.selectOption('');
      await waitUnselected();
      expectedId=await selectAvailable();
      assert.equal(expectedId,firstId,'Reselection resolves the same variation');
    } else {
      expectedId=Number(await form.locator('[name=add-to-cart]').first().getAttribute('value'));
      assert(await page.locator('.summary .price del').isVisible(),'Regular price shown with sale');
      assert(await page.locator('.summary .price ins').isVisible(),'Sale price shown');
    }
    assert(expectedId>0);
    await form.locator('input.qty').fill('2');
    const [response]=await Promise.all([
      page.waitForResponse(r=>r.request().method()==='POST'&&r.request().isNavigationRequest()&&new URL(r.url()).origin===base.origin),
      button.click()
    ]);
    assert(response.status()<400,'Native add-to-cart POST failed');
    await page.waitForLoadState('load');
    const expected = expectCart ? cartPath : new URL('product/'+slug+'/',base).pathname;
    assert.equal(new URL(page.url()).pathname.replace(/\/$/, ''), expected.replace(/\/$/, ''), 'Configured add-to-cart destination');
    const cart=await readCart(page);
    const item=cart.items.find(i=>i.id===expectedId);
    assert(item,'Expected product/variation missing from cart');
    assert.equal(item.quantity,2,'Cart quantity');
    if(variable) assert(item.variation.some(v=>String(v.value).toLowerCase()==='verde'),'Selected variation missing');
    results.push({slug,purchase:'passed',quantity:item.quantity,variation:variable});
  } catch(error) {
    failures.push({slug,purchase:String(error),url:page.url(),variationState:await page.evaluate(()=>{
      const f=document.querySelector('.summary .variations_form');
      if(!f)return null;
      const b=f.querySelector('.single_add_to_cart_button:not([hidden])');
      return {value:f.querySelector('select[name=attribute_color]')?.value,id:f.querySelector('input[name=variation_id]')?.value,buttonClass:b?.className,disabled:b?.disabled,wrapperClass:f.querySelector('.woocommerce-variation-add-to-cart')?.className};
    }).catch(()=>null)});
    await page.screenshot({path:out('failure-buy-'+slug+'.png'),fullPage:true}).catch(()=>{});
  } finally { await context.close(); }
}
// Prove the real native redirect and cart contents without loading checkout. Even a
// GET from the Checkout block can create an order draft.
async function buyNow(slug,name,{variable=false,javaScriptEnabled=true}={}) {
  const label='buy-now '+slug+(javaScriptEnabled?'':' without JavaScript');
  const context=await browser.newContext({viewport:{width:375,height:900},javaScriptEnabled,serviceWorkers:'block'});
  const product = new URL('product/'+slug+'/',base);
  const prior = new URL('product/ci-pdp-single-photo/',base);
  const cartEndpoint = new URL('wp-json/wc/store/v1/cart',base);
  let submission;
  await context.route('**/*',async route => {
    const request=route.request(), url=new URL(request.url());
    if (url.origin !== base.origin) return route.abort();
    const routes = [decodeURIComponent(url.pathname), ...url.searchParams.getAll('rest_route')];
    if (routes.some(path => /(?:^|\/)wc\/store\/v\d+\/(?:checkout|batch)(?:\/|$)/i.test(path))) return route.abort();
    if (request.method() === 'GET') {
      return request.isNavigationRequest() && ![product.href,prior.href,cartEndpoint.href].includes(url.href)
        ? route.abort() : route.continue();
    }
    if (request.method() !== 'POST' || !request.isNavigationRequest() || url.search
        || ![product.pathname,prior.pathname].includes(url.pathname)) return route.abort();
    const upstream = await route.fetch({maxRedirects:0});
    submission = {status:upstream.status(),location:upstream.headers().location};
    // Replace the redirect with an inert local document, not a checkout navigation.
    await route.fulfill({status:200,contentType:'text/html',body:'<!doctype html><title>Cart submission observed</title>'});
  });
  const page=await context.newPage();
  try {
    // Something already in the cart must survive.
    await page.goto(prior.href,{waitUntil:'load'});
    const submit = async button => {
      submission = undefined;
      await Promise.all([page.waitForResponse(r=>r.request().method()==='POST'&&r.request().isNavigationRequest()),button.click()]);
      assert(submission && submission.status<400,'Native cart POST accepted');
      return submission;
    };
    await submit(page.locator('.summary '+ADD));
    await page.goto(product.href,{waitUntil:'load'});
    const form=page.locator('.summary form.cart');
    if(variable) {
      await page.waitForFunction(()=>document.querySelector('.summary .bk-buy-now')?.classList.contains('wc-variation-selection-needed'));
      let posts=0;
      page.on('request',r=>{ if(r.method()==='POST'&&r.isNavigationRequest()) posts++; });
      page.on('dialog',d=>d.dismiss());
      await form.locator(BUY).click({force:true});
      await page.waitForTimeout(500);
      assert.equal(posts,0,'Comprar without a selection sends nothing');
      await form.locator('select[name=attribute_color]').selectOption({label:'Verde'});
      await page.waitForFunction(()=>Number(document.querySelector('.summary input[name=variation_id]')?.value)>0&&!document.querySelector('.summary .bk-buy-now').classList.contains('disabled'));
    }
    const id=variable?Number(await form.locator('input[name=variation_id]').inputValue())
      :Number(await form.locator('[name=add-to-cart]').first().getAttribute('value'));
    await form.locator('input.qty').fill('2');
    const {status,location} = await submit(form.locator(BUY));
    assert([302,303].includes(status) && location,'Comprar POST redirects');
    const destination = new URL(location, base);
    assert.equal(destination.href, checkout.href, 'Comprar redirects to the configured checkout');
    const response=await page.goto(cartEndpoint.href);
    assert(response?.ok(),'Store API cart request succeeded');
    const items=(await response.json()).items;
    assert.equal(items.length,2,'Earlier cart line kept');
    assert.equal(items.find(i=>i.id===id)?.quantity,2,'Bought quantity');
    results.push({buyNow:label,status:'passed'});
  } catch(error) { failures.push({buyNow:label,error:String(error).split('\n')[0],url:page.url()}); }
  finally { await context.close(); }
}
async function soldOut() {
  const context=await contextFor(375);
  const page=await context.newPage();
  try {
    await open(page,'ci-pdp-sold-out','CI PDP Sold Out');
    await page.locator('.summary .stock.out-of-stock').waitFor({state:'visible'});
    assert.equal(await page.locator('.summary .single_add_to_cart_button').count(),0,'Sold-out product cannot be bought');
    results.push({soldOut:'passed'});
  } catch(error) { failures.push({soldOut:String(error),url:page.url()}); }
  finally { await context.close(); }
}
const GALLERY='.bk-product-detail .woocommerce-product-gallery';
const SLIDE=GALLERY+' .woocommerce-product-gallery__image';
const visibleSlides=page=>page.locator(SLIDE+':visible');
const counter=page=>page.locator(GALLERY+' .bk-gallery__count');
async function currentThumb(page) {
  return page.locator(GALLERY+' .bk-gallery__thumbs button').evaluateAll(b=>b.findIndex(x=>x.getAttribute('aria-current')==='true'));
}
async function check(name,fn) {
  try { await fn(); results.push({viewer:name,status:'passed'}); }
  catch(error) { failures.push({viewer:name,error:String(error)}); }
}
// Image viewer: every behavior goes through the public page, as a visitor would.
async function viewer() {
  const context=await contextFor(390);
  const page=await context.newPage();
  try {
    await open(page,'ci-pdp-simple','CI PDP Simple');
    await page.locator(GALLERY+'[data-bk-ready]').waitFor({state:'attached',timeout:10000});
    await check('markup',async()=>{
      assert.equal(await page.locator(SLIDE).count(),2,'Two pictures keep the native class');
      assert.equal(await visibleSlides(page).count(),1,'One picture on the stage');
      const imgs=page.locator(SLIDE+' img');
      assert.equal(await imgs.nth(0).getAttribute('loading'),'eager');
      assert.equal(await imgs.nth(0).getAttribute('fetchpriority'),'high');
      assert.equal(await imgs.nth(1).getAttribute('loading'),'lazy');
      for(let i=0;i<2;i++) assert((await imgs.nth(i).getAttribute('srcset')||'').includes(' '),'Responsive srcset '+i);
      const box=await page.locator(GALLERY+' .bk-gallery__stage').boundingBox();
      assert(Math.abs(box.width-box.height)<=2,'Square stage '+JSON.stringify(box));
    });
    await check('controls',async()=>{
      assert.equal(await counter(page).innerText(),'1 de 2');
      assert.equal(await currentThumb(page),0);
      assert.equal(await page.locator(GALLERY+' .flex-viewport, '+GALLERY+' .woocommerce-product-gallery__trigger, .pswp').count(),0,'Native slider, zoom and lightbox are gone');
      const controls=page.locator(GALLERY+' .bk-gallery__stage button, '+GALLERY+' .bk-gallery__thumbs button');
      for(const box of await controls.evaluateAll(b=>b.map(x=>{const r=x.getBoundingClientRect();return {w:r.width,h:r.height,n:x.getAttribute('aria-label')||x.textContent};})))
        assert(box.w>=44&&box.h>=44,'Target under 44 px: '+JSON.stringify(box));
      await page.getByRole('button',{name:'Foto siguiente'}).first().click();
      assert.equal(await counter(page).innerText(),'2 de 2');
      assert.equal(await currentThumb(page),1);
      assert.equal(await visibleSlides(page).count(),1);
      assert(await page.locator(SLIDE).nth(1).isVisible(),'Second picture shown');
      const [slide,stage]=[await page.locator(SLIDE).nth(1).boundingBox(),await page.locator(GALLERY+' .bk-gallery__stage').boundingBox()];
      assert(Math.abs(slide.width-stage.width)<=2,'Second picture fills the stage: '+slide.width+' of '+stage.width);
      await page.locator(GALLERY+' .bk-gallery__thumbs button').first().click();
      assert.equal(await counter(page).innerText(),'1 de 2');
      assert.equal(await currentThumb(page),0);
    });
    await check('keyboard',async()=>{
      await page.getByRole('button',{name:'Foto siguiente'}).first().focus();
      await page.keyboard.press('ArrowRight');
      assert.equal(await counter(page).innerText(),'2 de 2');
      await page.keyboard.press('ArrowLeft');
      assert.equal(await counter(page).innerText(),'1 de 2');
    });
    await check('swipe',async()=>{
      const box=await page.locator(GALLERY+' .bk-gallery__stage').boundingBox();
      const y=box.y+box.height/2;
      await page.mouse.move(box.x+box.width*0.8,y);
      await page.mouse.down();
      await page.mouse.move(box.x+box.width*0.2,y,{steps:6});
      await page.mouse.up();
      assert.equal(await counter(page).innerText(),'2 de 2','Swipe left shows the next picture');
      assert.equal(await page.locator('dialog[open]').count(),0,'A swipe does not open the dialog');
      await page.mouse.move(box.x+box.width*0.2,y);
      await page.mouse.down();
      await page.mouse.move(box.x+box.width*0.8,y,{steps:6});
      await page.mouse.up();
      assert.equal(await counter(page).innerText(),'1 de 2','Swipe right goes back');
    });
    await check('dialog',async()=>{
      const dialog=page.locator('dialog.bk-viewer');
      assert.equal(await dialog.count(),1);
      await page.locator(SLIDE+':visible a').first().click();
      assert(await dialog.evaluate(d=>d.open),'Dialog opens');
      assert.equal(await dialog.getAttribute('aria-label'),'Fotos ampliadas');
      const zoom=dialog.getByRole('button',{name:'Acercar'});
      assert.equal(await zoom.getAttribute('aria-pressed'),'false');
      await zoom.click();
      assert.equal(await zoom.getAttribute('aria-pressed'),'true');
      assert(await dialog.locator('.bk-viewer__view').evaluate(v=>v.scrollWidth>v.clientWidth),'Zoomed picture scrolls');
      assert.match(await dialog.locator(".bk-viewer__view").evaluate(v=>getComputedStyle(v).touchAction),/pinch-zoom|manipulation/);
      await zoom.click();
      assert.equal(await zoom.getAttribute('aria-pressed'),'false');
      await dialog.getByRole('button',{name:'Foto siguiente'}).click();
      assert.equal(await dialog.locator('.bk-viewer__count').innerText(),'2 de 2');
      await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
      const axe=await page.evaluate(tags=>window.axe.run(document,{runOnly:{type:'tag',values:tags}}),tags);
      assert.equal(axe.violations.length,0,'Dialog axe '+JSON.stringify(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)}))));
      await page.screenshot({path:out('product-viewer-dialog-390.png')});
      await page.keyboard.press('Escape');
      assert.equal(await dialog.evaluate(d=>d.open),false,'Escape closes the dialog');
      assert.equal(await counter(page).innerText(),'2 de 2','Stage follows the dialog');
      await page.waitForFunction(()=>!!document.activeElement?.closest('.woocommerce-product-gallery__image'),undefined,{timeout:3000}).catch(()=>{}); assert(await page.evaluate(()=>!!document.activeElement?.closest('.woocommerce-product-gallery__image')),'Focus returns to the picture');
      assert(await page.locator(SLIDE).nth(1).isVisible());
    });
    await check('focus-visible',async()=>{
      await page.getByRole('button',{name:'Foto anterior'}).first().focus();
      await page.keyboard.press('Tab');
      const outline=await page.evaluate(()=>{const s=getComputedStyle(document.activeElement);return parseFloat(s.outlineWidth)>0&&s.outlineStyle!=='none';});
      assert(outline,'Visible focus ring');
    });
  } finally { await context.close(); }
}
async function singlePicture() {
  const context=await contextFor(390);
  const page=await context.newPage();
  try {
    await open(page,'ci-pdp-single-photo','CI PDP Single Photo');
    await page.locator(GALLERY+'[data-bk-ready]').waitFor({state:'attached',timeout:10000});
    await check('single-picture',async()=>{
      assert.equal(await page.locator(SLIDE).count(),1);
      assert.equal(await page.locator(GALLERY+' .bk-gallery__stage button, '+GALLERY+' .bk-gallery__thumbs').count(),0,'No arrows or thumbnails');
      assert.equal(await page.locator(GALLERY+' .bk-gallery__count').count(),0);
      await page.locator(SLIDE+' a').click();
      const dialog=page.locator('dialog.bk-viewer');
      assert(await dialog.evaluate(d=>d.open));
      assert.equal(await dialog.getByRole('button',{name:/Foto (siguiente|anterior)/}).count(),0,'No arrows in the dialog');
      assert.equal(await dialog.locator('.bk-viewer__count').count(),0,'No counter in the dialog');
      assert.equal(await dialog.getByRole('button',{name:'Acercar'}).count(),1,'Zoom still applies');
      await page.keyboard.press('Escape');
      await page.waitForFunction(()=>!!document.activeElement?.closest('.woocommerce-product-gallery__image'),undefined,{timeout:3000}).catch(()=>{}); assert(await page.evaluate(()=>!!document.activeElement?.closest('.woocommerce-product-gallery__image')),'Focus returns to the picture');
    });
  } finally { await context.close(); }
}
async function noScript() {
  const context=await browser.newContext({viewport:{width:390,height:900},javaScriptEnabled:false});
  await context.route('**/*',route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
  const page=await context.newPage();
  try {
    await page.goto(new URL('product/ci-pdp-simple/',base).href,{waitUntil:'load'});
    await check('no-javascript',async()=>{
      const imgs=page.locator(SLIDE+' img');
      assert.equal(await imgs.count(),2);
      for(let i=0;i<2;i++) {
        assert(await imgs.nth(i).isVisible(),'Picture '+i+' visible without JavaScript');
        assert(await imgs.nth(i).getAttribute('src'),'Picture '+i+' has a source');
      }
      assert.equal(await page.locator(GALLERY+' button, dialog').count(),0,'No inert controls');
      assert.equal(await page.evaluate(()=>getComputedStyle(document.querySelector('.woocommerce-product-gallery')).opacity),'1');
    });
  } finally { await context.close(); }
}
async function variationPicture() {
  const context=await contextFor(390);
  const page=await context.newPage();
  try {
    await open(page,'ci-pdp-variable','CI PDP Variable');
    await page.locator(GALLERY+'[data-bk-ready]').waitFor({state:'attached',timeout:10000});
    await check('variation-image',async()=>{
      const shown=()=>page.locator(SLIDE+':visible img').first().evaluate(i=>i.currentSrc||i.src);
      const before=await shown();
      assert.match(before,/ci-gallery-front/);
      await page.getByRole('button',{name:'Foto siguiente'}).first().click();
      await page.locator('.summary select[name=attribute_color]').selectOption({label:'Verde'});
      await page.waitForFunction(()=>/ci-gallery-detail/.test(document.querySelector('.woocommerce-product-gallery__image img')?.getAttribute('src')||''),undefined,{timeout:10000});
      assert.match(await shown(),/ci-gallery-detail/,'Selected variation changes the picture on the stage');
      assert.equal(await counter(page).innerText(),'1 de 2','Stage returns to the variation picture');
      assert.match(await page.locator(GALLERY+' .bk-gallery__thumbs img').first().getAttribute('src'),/ci-gallery-detail/,'Thumbnail follows');
    });
  } finally { await context.close(); }
}
async function nativeLabels() {
  const context=await contextFor(390);
  const page=await context.newPage();
  try {
    await open(page,'ci-pdp-simple','CI PDP Simple');
    await check('spanish-labels',async()=>{
      const tabs=await page.locator('.woocommerce-tabs ul.tabs').innerText();
      assert.match(tabs,/Descripción/);
      assert.doesNotMatch(await page.locator('.summary').innerText(),/add to cart|in stock/i,'Purchase area must be in Spanish');
      assert.doesNotMatch(tabs,/Description|Reviews/);
      assert.match(await page.locator('.woocommerce-breadcrumb').innerText(),/Inicio/);
      assert.doesNotMatch(await page.locator('.woocommerce-breadcrumb').innerText(),/Home/);
      const meta=await page.locator('.product_meta').innerText();
      assert.match(meta,/Categoría/);
      assert.doesNotMatch(meta,/Category|Categories/);
    });
  } finally { await context.close(); }
}
// Facts the owner has not confirmed must never reach the page.
const PENDING=/manantial|litros?\b|1,5|17\s*×|16,5|Plástico|PC y PP|WF050|En la caja|Envío incluido|días hábiles\s+de|2 a 6|Capacidad|Medidas|Material/i;
async function story(width) {
  const context=await contextFor(width);
  const page=await context.newPage();
  try {
    await open(page,'fuente-de-agua-para-mascotas','Fuente de agua para mascotas');
    await check('story-'+width,async()=>{
      const s=page.locator('.bk-story');
      assert.equal(await s.count(),1);
      assert.equal(await page.locator('.woocommerce-tabs').count(),0,'Story replaces the native tabs');
      assert.equal(await page.locator('.summary form.cart, .summary .stock').count()>=1,true,'Native purchase area stays');
      assert.equal(await page.locator('input[name=bakata_product_redirect]').count(),1,'Redirect field stays');
      await serviceBelowSummary(page,'.bk-story');
      const text=await s.innerText();
      assert.doesNotMatch(text,PENDING,'Pending facts are not printed');
      assert.match(text,/Un chorro suave/);
      assert.match(text,/grifo/);
      assert.match(text,/Agua en movimiento, siempre a la vista\./,'Closing text stays without its picture');
      assert.equal(await s.locator('.bk-story__row').count(),3);
      assert.equal(await s.locator('.bk-story__row img').count(),3,'Rows with a matching file keep the picture');
      assert.equal(await s.locator('.bk-story__closing img').count(),0,'Missing picture is dropped');
      assert.equal(await s.locator('.bk-story__closing a, .bk-story__closing button').count(),0,'Closing has no button');
      assert.equal(await s.locator('.bk-story__parts li').count(),5);
      assert(await s.locator('.bk-story__facts tr').count()>=1,'Facts table keeps confirmed rows');
      const faq=s.locator('details');
      assert.equal(await faq.count(),6);
      const opened=()=>faq.evaluateAll(d=>d.filter(x=>x.open).length);
      const before=await opened();
      await faq.nth(3).locator('summary').click();
      assert.equal(await opened(),before+1,'A question opens');
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
      assert(overflow<=1,'Horizontal overflow: '+overflow);
      await page.screenshot({path:out('product-story-'+width+'.png'),fullPage:true});
      await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
      const axe=await page.evaluate(tags=>window.axe.run(document,{runOnly:{type:'tag',values:tags}}),tags);
      await writeFile(out('axe-product-story-'+width+'.json'),JSON.stringify(axe,null,2));
      assert.equal(axe.violations.length,0,JSON.stringify(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)}))));
    });
    if(width===390||width===1440) {
      await page.evaluate(()=>scrollTo(0,0));
      await page.screenshot({path:out('product-story-top-'+width+'.png')});
    }
  } finally { await context.close(); }
}
try {
  for(const width of [320,768,1440]) {
    await layout(width,'ci-pdp-simple','CI PDP Simple');
    await layout(width,'ci-pdp-variable','CI PDP Variable');
  }
  const guarded=async(name,fn)=>{ try { await fn(); } catch(error) { failures.push({suite:name,error:String(error).split('\n')[0]}); } };
  for(const width of [320,1440]) {
    await guarded('grouped-action-'+width,()=>nativeOnlyAction(width,'ci-pdp-grouped','CI PDP Grouped','Agregar al carrito','post','/product/ci-pdp-grouped/'));
    await guarded('external-action-'+width,()=>nativeOnlyAction(width,'ci-pdp-external','CI PDP External','Ver proveedor ficticio','get','/qa-external-destination/'));
  }
  await guarded('viewer',viewer);
  await guarded('single-picture',singlePicture);
  await guarded('no-javascript',noScript);
  await guarded('variation-image',variationPicture);
  await guarded('spanish-labels',nativeLabels);
  for(const width of [320,390,768,1440]) await guarded('story-'+width,()=>story(width));
  await buy('ci-pdp-simple','CI PDP Simple');
  await buy('ci-pdp-variable','CI PDP Variable',true);
  await buyNow('ci-pdp-simple','CI PDP Simple');
  await buyNow('ci-pdp-simple','CI PDP Simple',{javaScriptEnabled:false});
  await buyNow('ci-pdp-variable','CI PDP Variable',{variable:true});
  await soldOut();
} finally {
  await browser.close();
  await writeFile(out('summary-product.json'),JSON.stringify({results,failures},null,2));
}
console.log(JSON.stringify({results,failures}));
if(failures.length)process.exitCode=1;
