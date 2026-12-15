import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const source=await readFile('wp-content/plugins/bakata-core/src/Intelligence/SessionCatalogPilot.php','utf8');
const css=source.split('<style>\n')[1].split('</style>')[0];
const js=source.split('<script>\n')[1].split('</script>')[0];
const browser=await chromium.launch();
try {
  const page=await browser.newPage();
  const errors=[],calls=[];
  page.on('pageerror',err=>errors.push(String(err)));
  let pages=606,state='reserved',rangeStart=null,rangeEnd=null,paused=false,phase='legacy-unknown',recoverAllowed=false,splitPart=0,stagedCount=0,providerFailure=null,flex=false,flexEditable=false,cursor=608,blocked=[],completeAllowed=false,completePage=null,completePhase=null,retryAllowed=false,retryPage=null,retryPhase=null;
  const snapshot=()=>{
    const active=state==='ready'&&rangeEnd!==null&&(flex?cursor<=rangeEnd:pages<rangeEnd);
    return {state,pages,unique:pages*10,target_pages:1000,can_extend:false,next_target:null,last_ids:[],
      authorization_required:false,wait:0,attempt_phase:state==='reserved'?phase:null,range_start:rangeStart,range_end:rangeEnd,paused,next_page:flex?cursor:pages+1,max_end:1000,
      can_start:flexEditable||state==='ready'&&!active,can_resume:active,can_step:active&&!paused,can_recover:recoverAllowed&&state==='reserved'&&(phase==='legacy-unknown'||splitPart>0),recovery_part:splitPart,provider_failure:providerFailure,staged_count:stagedCount,
      // v1 never advertises completion; only the flexible state can (mirrors publicState()).
      can_complete:flex?completeAllowed:false,complete_page:flex?completePage:null,complete_phase:flex?completePhase:null,
      can_retry_blocked:flex?retryAllowed:false,retry_blocked_page:flex?retryPage:null,retry_page:flex?retryPage:null,retry_phase:flex?retryPhase:null,
      free_range:flex,editable_range:flexEditable,suggested_from:flexEditable?cursor:pages+1,blocked_pages:flexEditable||flex?blocked:state==='reserved'?[pages+1]:[],range_done:flex?cursor-rangeStart:Math.max(0,pages-(rangeStart??1)+1),last_page:flex?cursor-1:pages};
  };
  let release,arrived;
  const firstStep=new Promise(resolve=>{arrived=resolve;});
  const gate=new Promise(resolve=>{release=resolve;});
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!=='https://fixture.invalid')return route.abort();
    if(u.pathname==='/wp-admin/admin.php')return route.fulfill({contentType:'text/html',body:'<div class="wrap"><h1>Productos</h1><table><tbody><tr><td>Tabla comercial</td></tr></tbody></table></div>'});
    if(u.pathname!=='/wp-admin/admin-ajax.php'||route.request().method()!=='POST')return route.abort();
    const p=new URLSearchParams(route.request().postData());
    const op=p.get('op');calls.push([op,p.get('from_page'),p.get('to_page'),p.get('expected_page')]);
    assert.equal(p.get('action'),'bakata_session_catalog_pilot');assert.equal(p.get('nonce'),'synthetic');
    if(op==='start'){rangeStart=Number(p.get('from_page'));rangeEnd=Number(p.get('to_page'));if(flexEditable){flex=true;flexEditable=false;state='ready';cursor=rangeStart;}else{assert.equal(state,'ready');assert.equal(rangeStart,pages+1);}}
    else if(op==='step'){
      assert.equal(state,'ready');assert.equal(paused,false);assert.equal(Number(p.get('from_page')),rangeStart);assert.equal(Number(p.get('to_page')),rangeEnd);assert.equal(Number(p.get('expected_page')),flex?cursor:pages+1);
      if(!flex&&pages===606){arrived();await gate;}
      pages++;if(flex&&++cursor>rangeEnd){state='done';flexEditable=true;}
    }else if(op==='pause'||op==='resume'){
      assert.equal(Number(p.get('from_page')),rangeStart);assert.equal(Number(p.get('to_page')),rangeEnd);paused=op==='pause';
    }else if(op==='recover'){
      if(completeAllowed){
        assert.equal(state,'ready');assert.equal(Number(p.get('expected_page')),completePage);
        assert.equal(p.get('confirm'),'deferred-'+completePage);
        completeAllowed=false;completePage=null;completePhase=null;stagedCount=0;blocked=[];pages++;
      }else{
        assert(recoverAllowed);assert.equal(state,'reserved');assert.equal(p.get('expected_page'),String(pages+1));
        assert.equal(p.get('confirm'),splitPart?'split-'+splitPart:'repeat-once');
        if(splitPart===1){phase='split-first-confirmed';stagedCount=5;splitPart=0;recoverAllowed=false;}
        else {recoverAllowed=false;splitPart=0;stagedCount=0;pages++;state='ready';}
      }
    }else if(op==='retry-blocked'){
      assert.equal(state,'done');assert.equal(Number(p.get('expected_page')),retryPage);
      assert.equal(p.get('confirm'),'retry-blocked-'+retryPage);
      blocked=blocked.filter(page=>page!==retryPage);retryAllowed=false;retryPage=null;retryPhase=null;pages++;
    }else assert.equal(op,'status');
    return route.fulfill({contentType:'application/json',body:JSON.stringify({success:true,data:snapshot()})});
  });
  await page.goto('https://fixture.invalid/wp-admin/admin.php?page=dropi-products');
  await page.addStyleTag({content:css});
  await page.evaluate(()=>{window.bakataSessionCatalogPilot={url:'/wp-admin/admin-ajax.php',nonce:'synthetic',action:'bakata_session_catalog_pilot'};});
  await page.addScriptTag({content:js});
  const panel=page.locator('#bk-session-catalog-pilot');
  const start=panel.getByRole('button',{name:'Iniciar lectura'}),pause=panel.getByRole('button',{name:'Pausar'}),resume=panel.getByRole('button',{name:'Continuar'}),refresh=panel.getByRole('button',{name:'Actualizar estado'});
  const until=panel.getByLabel('Hasta página'),status=panel.locator('[data-bk="state"]');
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='reserved');
  assert.equal(await status.innerText(),'Revisión pendiente');
  assert.match(await panel.locator('[data-bk="staged"]').innerText(),/Captura parcial: 0 productos/);
  assert(await start.isDisabled());assert(await resume.isDisabled());assert(await pause.isDisabled());
  assert.deepEqual(calls.map(x=>x[0]),['status']);
  assert.equal(await panel.getByRole('progressbar').getAttribute('aria-valuenow'),'60.6');
  assert.match(await panel.locator('[data-bk="message"]').innerText(),/Página 607 pendiente de conciliación.*Etapa del intento anterior no registrada/);
  for(const [value,expected] of [['provider-unconfirmed','Respuesta del proveedor no confirmada'],['projection-unconfirmed','Validación de los productos no confirmada'],['archive-unconfirmed','Persistencia de la página no confirmada'],['checkpoint-unconfirmed','avance del checkpoint no confirmado']]){
    phase=value;await refresh.click();
    await page.waitForFunction(text=>document.querySelector('[data-bk="message"]')?.textContent.includes(text),expected);
    assert(await start.isDisabled());assert(await resume.isDisabled());
  }
  assert(calls.every(x=>x[0]==='status'));
  // A synthetic operator reconciliation is deliberately outside this UI.
  state='ready';await refresh.click();await start.waitFor();await until.fill('609');
  assert.equal(await panel.getByLabel('Desde página').inputValue(),'607');
  await start.click();await firstStep;
  assert.equal(await panel.getAttribute('data-state'),'running');
  assert.equal(await panel.locator('.bk-dot').evaluate(el=>getComputedStyle(el).animationName),'bk-catalog-pulse');
  await pause.click();release();
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='paused');
  assert.equal(await panel.locator('[data-bk="last"]').innerText(),'607');
  assert.equal(await panel.locator('.bk-dot').evaluate(el=>getComputedStyle(el).animationName),'none');
  await resume.click();
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='done');
  assert.equal(await panel.getByRole('progressbar').getAttribute('aria-valuenow'),'100');
  assert.deepEqual(calls.filter(x=>x[0]==='step').map(x=>x[3]),['607','608','609']);
  assert.deepEqual(calls.filter(x=>x[0]==='pause'||x[0]==='resume').map(x=>x.slice(0,3)),[['pause','607','609'],['resume','607','609']]);
  assert.equal(await panel.locator('[data-bk="last"]').innerText(),'609');
  assert.equal(await page.getByText('Tabla comercial',{exact:true}).count(),1);
  await page.emulateMedia({reducedMotion:'reduce'});
  assert.equal(await panel.locator('.bk-bar').evaluate(el=>getComputedStyle(el).transitionProperty),'none');
  // Isolated manual recovery does not enter the normal range loop.
  pages=606;state='reserved';rangeStart=null;rangeEnd=null;paused=false;phase='legacy-unknown';recoverAllowed=true;
  await refresh.click();
  const recover=panel.getByRole('button',{name:'Recuperar página'});
  await recover.waitFor({state:'visible'});
  const beforeRecovery=calls.length;
  page.once('dialog',dialog=>dialog.accept());
  await recover.click();
  await page.waitForFunction(()=>document.querySelector('[data-bk="last"]')?.textContent==='607');
  assert.deepEqual(calls.slice(beforeRecovery).map(x=>x[0]),['recover']);
  assert(await start.isEnabled());assert(await recover.isHidden());
  pages=606;state='reserved';phase='provider-unconfirmed';recoverAllowed=true;splitPart=1;
  await refresh.click();
  const half1=panel.getByRole('button',{name:'Recuperar parte 1 de 2'});
  await half1.waitFor({state:'visible'});
  page.once('dialog',dialog=>dialog.accept());
  const splitBefore=calls.length;
  await half1.click();
  await page.waitForFunction(()=>document.querySelector('[data-bk="message"]')?.textContent.includes('Primera mitad validada'));
  assert.equal(await panel.locator('[data-bk="last"]').innerText(),'606');
  assert.deepEqual(calls.slice(splitBefore).map(x=>x[0]),['recover']);
  assert.match(await panel.locator('[data-bk="staged"]').innerText(),/Captura parcial: 5 productos/);
  assert(await start.isDisabled());assert(await half1.isHidden());
  splitPart=2;recoverAllowed=true;
  await refresh.click();
  const half2=panel.getByRole('button',{name:'Recuperar parte 2 de 2'});
  await half2.waitFor({state:'visible'});
  page.once('dialog',dialog=>dialog.accept());
  await half2.click();
  await page.waitForFunction(()=>document.querySelector('[data-bk="last"]')?.textContent==='607');
  assert.deepEqual(calls.slice(splitBefore).map(x=>x[0]),['recover','status','recover']);
  assert.match(await panel.locator('[data-bk="staged"]').innerText(),/Captura parcial: 0 productos/);
  assert(await start.isEnabled());
  // Deferred completion runs in ready state and is independent of next_page.
  pages=606;state='ready';rangeStart=608;rangeEnd=1000;paused=false;phase='legacy-unknown';recoverAllowed=false;splitPart=0;stagedCount=5;flex=true;flexEditable=false;cursor=608;blocked=[607];completeAllowed=true;completePage=607;completePhase='projection-unconfirmed';
  await refresh.click();
  const complete=panel.getByRole('button',{name:'Completar página 607'});
  await complete.waitFor({state:'visible'});
  page.once('dialog',dialog=>dialog.accept());
  const completeBefore=calls.length;
  await complete.click();
  await page.waitForFunction(()=>document.querySelector('[data-bk="staged"]')?.textContent.includes('0 productos'));
  assert.deepEqual(calls.slice(completeBefore).map(x=>[x[0],x[3]]),[['recover','607']]);
  completeAllowed=false;completePage=607;completePhase='bogus';
  await refresh.click();
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='error');
  completePage=null;completePhase=null;
  // Generic blocked retry: hidden without the predicate, one confirmed full-page op with it.
  pages=607;state='done';rangeStart=1;rangeEnd=1000;paused=false;phase='legacy-unknown';recoverAllowed=false;splitPart=0;stagedCount=0;flex=true;flexEditable=false;cursor=1001;blocked=[608];completeAllowed=false;completePage=null;completePhase=null;retryAllowed=false;retryPage=608;retryPhase=null;providerFailure=null;
  await refresh.click();
  const retry=panel.getByRole('button',{name:'Reintentar página 608'});
  assert(await retry.isHidden());
  retryAllowed=true;retryPhase='provider-unconfirmed';
  await refresh.click();
  await retry.waitFor({state:'visible'});
  assert(await retry.isEnabled());
  let retryDialogText='';
  page.once('dialog',dialog=>{retryDialogText=dialog.message();dialog.accept();});
  const retryBefore=calls.length;
  await retry.click();
  await page.waitForFunction(()=>document.querySelector('[data-bk="retry-blocked"]')?.hidden===true);
  assert.match(retryDialogText,/Reintentar la página 608/);
  assert.deepEqual(calls.slice(retryBefore).map(x=>[x[0],x[3]]),[['retry-blocked','608']]);
  retryAllowed=true;retryPage=608;retryPhase='bogus';
  await refresh.click();
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='error');
  retryAllowed=false;retryPage=null;retryPhase=null;
  pages=606;state='reserved';rangeStart=null;rangeEnd=null;phase='provider-unconfirmed';flexEditable=true;cursor=608;blocked=[607];
  await refresh.click();
  const from=panel.getByLabel('Desde página');
  await page.waitForFunction(()=>!document.querySelector('#bk-catalog-from').disabled);
  assert.equal(await from.inputValue(),'608');
  assert(await until.isEnabled());
  await from.fill('900');await until.fill('901');
  const flexibleBefore=calls.length;
  await start.click();
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='done');
  assert.deepEqual(calls.slice(flexibleBefore).map(x=>[x[0],x[3]]),[['start',null],['step','900'],['step','901']]);
  assert.equal(await panel.locator('[data-bk="last"]').innerText(),'901');
  assert.match(await panel.locator('[data-bk="gaps"]').innerText(),/607/);
  assert.equal((await panel.locator('[data-bk="unique"]').innerText()).replace(/\D/g,''),'6080');
  assert(await from.isEnabled());assert(await until.isEnabled());
  const beforeInvalid=calls.length;
  stagedCount=3;await refresh.click();
  await page.waitForFunction(()=>document.querySelector('#bk-session-catalog-pilot')?.dataset.state==='error');
  assert.equal(await panel.locator('[data-bk="staged"]').innerText(),'Captura parcial: sin confirmar.');
  assert(await start.isDisabled());
  assert.deepEqual(calls.slice(beforeInvalid).map(x=>x[0]),['status']);
  // Provider diagnostics carry an explicit severity; success and pending gaps do not share it.
  const message=panel.locator('.bk-message');
  const severity=()=>message.getAttribute('data-severity');
  const messageColor=()=>message.evaluate(el=>getComputedStyle(el).color);
  const refreshStatus=async()=>{await page.waitForFunction(()=>!document.querySelector('[data-bk="refresh"]').disabled);await refresh.click();};
  stagedCount=0;
  for(const [code,expected,expectedColor] of [['transport','error','rgb(179, 83, 36)'],['integration','error','rgb(179, 83, 36)'],['invalid-response','error','rgb(179, 83, 36)'],['http-401','warning','rgb(166, 111, 17)'],['http-429','warning','rgb(166, 111, 17)'],['http-503','error','rgb(179, 83, 36)']]){
    state='reserved';phase='provider-unconfirmed';providerFailure=code;flex=true;flexEditable=false;cursor=901;
    await refreshStatus();
    await page.waitForFunction(value=>document.querySelector('[data-bk="message"]')?.textContent.includes('Código: '+value),code);
    assert.equal(await severity(),expected);
    assert.equal(await messageColor(),expectedColor);
    assert.equal(await message.getAttribute('role'),expected==='error'?'alert':'status');
  }
  state='done';phase='legacy-unknown';providerFailure=null;blocked=[];flex=true;flexEditable=true;cursor=902;rangeStart=900;rangeEnd=901;
  await refreshStatus();
  await page.waitForFunction(()=>document.querySelector('.bk-message')?.dataset.severity==='success');
  assert.equal(await severity(),'success');
  assert.equal(await messageColor(),'rgb(32, 131, 84)');
  assert.equal(await message.getAttribute('role'),'status');
  assert.equal(await panel.getAttribute('data-state'),'done');
  // A completed range with a pending failed page keeps the warning message, not the success one.
  blocked=[607];state='done';providerFailure=null;
  await refreshStatus();
  await page.waitForFunction(()=>document.querySelector('.bk-message')?.dataset.severity==='warning');
  assert.equal(await severity(),'warning');
  assert.equal(await messageColor(),'rgb(166, 111, 17)');
  assert.deepEqual(errors,[]);
  console.log('Session catalog pilot browser fixture PASS');
} finally {await browser.close();}
