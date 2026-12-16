import {fileURLToPath} from 'node:url';
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {readFile,mkdir} from "node:fs/promises";
import {chromium} from "playwright";

const origin="https://control-fixture.invalid";
const auth="https://fixture.auth.us-east-1.amazoncognito.com";
const clientId="fixtureclient123";
const fakeToken="fixture-token-not-a-real-credential";
const html=await readFile(new URL("../infra/ops-control/index.html",import.meta.url),"utf8");
const js=await readFile(new URL("../infra/ops-control/app.js",import.meta.url),"utf8");
const reports=new URL("./reports/ops-control/",import.meta.url);
await mkdir(reports,{recursive:true});
const browser=await chromium.launch({headless:true});
const errors=[];
try{
  const context=await browser.newContext({viewport:{width:1440,height:900},serviceWorkers:"block"});
  let challenge=null,mode="ok",ttl=900,exchangeCount=0,overviewCount=0,logoutCount=0,unexpected=[],requestCapability=false,requestPosts=0,requestReads=0,prepareCalls=0,prepareFault=false,requestFault=false,storedRequest=null,slowOverview=false,authorizeError=false;
  const data={
    captured:"2026-12-06T20:00:00Z",instance_count:1,scope:"aws-inventory-only",deploy_enabled:false,
    environments:[
      {environment:"production",label:"Producción",desired:"bakata-prod-4gb",actual:"bakata-prod-4gb",tag:"production",state:"running",availability:"available",network:"verified",snapshots:1,observed_at:"2026-12-06T20:00:00Z",host_observed_at:"2026-12-06T19:58:00Z",hostname:"ip-172-26-7-217",node_id:"mi-00a0a0f9c8820db5c",url:"https://bakata.store",reason:null},
      {environment:"qa",label:"Pruebas",desired:"bakata-qa",actual:null,tag:null,state:"not-provisioned",availability:"not-provisioned",network:"not-provisioned",snapshots:null,observed_at:null,url:null,reason:"<script>fixture</script>"}
    ],
    github:{state:"available",auth:"public",captured:"2026-12-09T12:00:00Z",page:1,per_page:30,next_page_estimate:null,
      commits:[{sha:"c".repeat(40),short:"c".repeat(12),message:"feat: fixture commit",author:"donardi-1997",
        date:"2026-12-09T11:00:00Z",ci:{state:"success",run_id:70,attempt:1},artifact:"listed",
        deployed_to:["production"],installed_to:["production"],full_ci_verified:false}],
      deployed:{production:{target:"production",deployment_id:4,sha:"c".repeat(40),state:"success",created_at:"2026-12-09T10:00:00Z"},
        qa:{target:"qa",deployment_id:null,sha:null,state:"none",created_at:null}},
      installed:{production:{target:"production",sha:"c".repeat(40),state:"observed",source:"host-evidence",observed_at:"2026-12-09T11:00:00Z"},
        qa:{target:"qa",sha:null,state:"not-provisioned",source:null,observed_at:"2026-12-06T20:00:00Z"}},
      release_delta:{production:{relation:"same",ahead_by:0,behind_by:0},qa:{relation:"unknown",reason:"installed-sha-unverified"}},
      targets:{production:{label:"Producción",activation:"blocked",workflow:"ops-deploy.yml"},
        qa:{label:"Pruebas",activation:"not-provisioned",workflow:null}},
      scope:"read-only-inventory",deploy_enabled:false}
  };
  data.bcs={state:"fresh",generated_at:1765000000,document:{schema:"bakata-bcs-control-v1",generated_at:1765000000,health:{ok:true},
  conversations:{total:5,open:2,human:1,handoffs:1},messages:{recorded:40,failed:1,ambiguous:0},
  quality:{ai_fallbacks:2},commerce:{cost_minor:150,profitability_minor:null},activation:{whatsapp_send:false,campaigns:false}}};
data.action_scheduler={state:"fresh",pending:3,past_due:1,failed:0,runner:"disabled",policy_hold:0,last_execution:null,alerts:[]};
data.agents={state:"fresh",captured:1765000000,counts:{active:1,blockers:1,pending_messages:5,registered:4},sessions:{active:1,unknown:1},agents:[
  {id:"A1",registered:true,active_session:true,task:"control",blockers:0,pending_messages:2,last_activity:new Date(Date.now()-3600000).toISOString()},
  {id:"A2",registered:true,active_session:false,task:"intelligence",blockers:1,pending_messages:3,last_activity:new Date(Date.now()-7200000).toISOString()},
  {id:"A6",registered:true,active_session:"unknown",task:"payments",blockers:0,pending_messages:0,last_activity:new Date(Date.now()-1800000).toISOString()},
  {id:"A12",registered:true,active_session:false,task:"future agent",blockers:0,pending_messages:0,last_activity:new Date(Date.now()-90000000).toISOString()}]};
const csp="default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self' "+auth+"; base-uri 'none'; frame-ancestors 'none'; form-action 'none'";
  const json=(route,body,status=200,headers={})=>route.fulfill({status,contentType:"application/json",headers:{"cache-control":"no-store",...headers},body:JSON.stringify(body)});
  // A synthetic document performs navigation, so each subsequent request
  // is independently intercepted; do not rely on mocked HTTP redirect chains.
  const navigate=(route,target)=>route.fulfill({status:200,contentType:"text/html; charset=utf-8",
    body:"<!doctype html><title>OAuth fixture</title><script>location.replace("+JSON.stringify(target)+")</script>"});
  await context.route("**/*",async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin===origin&&u.pathname==="/"&&req.method()==="GET")return route.fulfill({status:200,contentType:"text/html; charset=utf-8",headers:{"content-security-policy":csp,"cache-control":"no-store","referrer-policy":"no-referrer"},body:html});
    if(u.href===origin+"/app.js"&&req.method()==="GET")return route.fulfill({status:200,contentType:"application/javascript",body:js});
    if(u.href===origin+"/config.json"&&req.method()==="GET")return json(route,{origin,authOrigin:auth,clientId,loginLanguage:"es",...(requestCapability?{releaseRequests:true}:{})});
    if(u.origin===auth&&u.pathname==="/oauth2/authorize"&&req.method()==="GET"){
      assert.equal(u.searchParams.get("client_id"),clientId);
      assert.equal(u.searchParams.get("response_type"),"code");
      assert.equal(u.searchParams.get("redirect_uri"),origin+"/");
      assert.equal(u.searchParams.get("code_challenge_method"),"S256");
      assert.equal(u.searchParams.get("lang"),"es");
      assert.equal(u.searchParams.get("scope"),"openid bakata-control/read"+(requestCapability?" bakata-control/release-request":""));
      challenge=u.searchParams.get("code_challenge");
      assert.match(challenge,/^[A-Za-z0-9_-]{43}$/);
      const state=u.searchParams.get("state");assert.match(state,/^[A-Za-z0-9_-]{43}$/);
      if(authorizeError)return navigate(route,origin+"/?error=login_required&state="+encodeURIComponent(state));
      return navigate(route,origin+"/?code=fixture-code&state="+encodeURIComponent(state));
    }
    if(u.href===auth+"/oauth2/token"&&req.method()==="POST"){
      exchangeCount++;
      const form=new URLSearchParams(req.postData());
      assert.equal(form.get("code"),"fixture-code");
      assert.equal(form.get("grant_type"),"authorization_code");
      assert.equal(form.get("client_id"),clientId);
      assert.equal(form.get("redirect_uri"),origin+"/");
      assert.equal(createHash("sha256").update(form.get("code_verifier")).digest("base64url"),challenge);
      return json(route,{access_token:fakeToken,token_type:"Bearer",expires_in:ttl},200,{"access-control-allow-origin":origin});
    }
    if(requestCapability&&u.origin===origin&&u.pathname.startsWith("/api/releases/")){
      assert.equal(req.headers().authorization,"Bearer "+fakeToken);
      const pins={sha:"b".repeat(40),target:"production",ci_run:42,ci_attempt:1,publisher_run:55,publisher_attempt:2,artifact_id:56,github_digest:"sha256:"+"e".repeat(64)};
      if(u.pathname==="/api/releases/prepare"&&req.method()==="POST"){
        prepareCalls++;assert.deepEqual(req.postDataJSON(),{sha:pins.sha,target:"production"});
        if(prepareFault)return json(route,{error:"full-ci-not-verified"},409);
        return json(route,{...pins,eligibility:{eligible:true,reasons:[]},deployment_authorized:false,artifact_bytes_verified:false,execution_enabled:false});
      }
      if(u.pathname==="/api/releases/requests"&&req.method()==="POST"){
        requestPosts++;assert.deepEqual(req.postDataJSON(),{...pins,authorization:"AUTORIZO DESPLEGAR EN PRODUCCION"});
        const cid=createHash("sha256").update(JSON.stringify({artifact_id:56,ci_attempt:1,ci_run:42,sha:pins.sha,target:"production"})).digest("hex");
        storedRequest={...pins,schema:"bakata-control-request-reservation-v1",correlation_id:cid,state:"blocked",reason:"execution-not-enabled",created:new Date().toISOString(),deployment_authorized:false,deployment_performed:false};
        return requestFault?json(route,{error:"request_reconciliation_required"},503):json(route,storedRequest,201);
      }
      if(storedRequest&&u.pathname==="/api/releases/requests/"+storedRequest.correlation_id&&req.method()==="GET"){
        requestReads++;return json(route,storedRequest);
      }
    }
    if(u.origin===origin&&u.pathname==="/api/overview"&&req.method()==="GET"){
      overviewCount++;
      if(slowOverview)await new Promise(resolve=>setTimeout(resolve,800));
      assert.equal(req.headers().authorization,"Bearer "+fakeToken);
      if(mode==="forbidden")return json(route,{error:"forbidden"},403);
      if(mode==="unavailable")return json(route,{error:"inventory_unavailable"},503);
      if(mode==="duplicate")return json(route,{...data,environments:[data.environments[0],data.environments[0]]});
      if(mode==="stale")return json(route,{...data,p0:{state:"stale",captured:"2020-01-01T00:00:00Z"},p1:{state:"stale",captured:"2020-01-01T00:00:00Z"},p2:{state:"stale",captured:"2020-01-01T00:00:00Z"}});
      return json(route,{...data,...(requestCapability?{release_requests:{state:"enabled",execution_enabled:false},github:{...data.github,auth:"app"}}:{}),p0:{state:"fresh",captured:new Date().toISOString(),production:{wordpress:"healthy",database:"healthy",storefront:mode==="critical-alert"?"unhealthy":"healthy",woo_store_api:"unknown",commit:"a".repeat(40),commit_basis:"mounted-pointer",hostname:"ip-172-26-7-217",node_id:"mi-00a0a0f9c8820db5c",observed_at:new Date().toISOString(),containers:{wordpress:{name:"bakata-cutover-wp",status:"running"},mariadb:{name:"bakata-cutover-db",status:"running"},proxy:{name:"bakata-proxy",status:"running"}},catalog:mode==="missing-catalog"?null:{source:"wp-visible-catalog",scope:"production",mode:"observed-visible",captured:mode==="stale-catalog"?"2020-01-01T00:00:00Z":new Date().toISOString(),products:mode==="empty-catalog"?0:12,observations:mode==="empty-catalog"?0:24,latest_observation:mode==="empty-catalog"?null:new Date(Date.now()-(mode==="old-catalog"?90000000:3600000)).toISOString()},resources:{captured:mode==="stale-resources"?"2020-01-01T00:00:00Z":new Date().toISOString(),cpu_pct:0,memory_pct:52,root_disk_pct:79,uptime_seconds:90000}},workflows:mode==="no-workflows"?[]:[{workflow:"foundation",run_id:42,head_sha:"b".repeat(40),status:"completed",conclusion:"success",event:mode==="pr-ci"?"pull_request":"push",run_attempt:1,history:[{workflow:"foundation",run_id:42,head_sha:"b".repeat(40),status:"completed",conclusion:"success",run_started_at:new Date(Date.now()-120000).toISOString(),updated_at:new Date().toISOString(),run_attempt:1},{workflow:"foundation",run_id:41,head_sha:"c".repeat(40),status:"completed",conclusion:"failure",event:"push",run_attempt:1}]}]},p1:{state:mode==="p1-stale-backup"?"stale":"fresh",captured:new Date(Date.now()-(mode==="p1-stale-backup"?7200000:0)).toISOString(),release:{decision:"blocked"},repository:{captured:mode==="stale-repository"?"2020-01-01T00:00:00Z":new Date().toISOString(),main:{sha:"b".repeat(40)},store_artifacts:[{scope:"inventory-only",sha:"b".repeat(40),builder_sha:"d".repeat(40),run_id:55,attempt:2,publisher_state:"success",artifact_state:"listed",artifact_id:56,github_digest:"sha256:"+"e".repeat(64),expires_at:new Date(Date.now()+(mode==="expired-store"?-1000:86400000)).toISOString()}],census_artifact:{scope:"inventory-only",sha:"b".repeat(40),artifact_state:"listed",run_id:42,attempt:1,ci_state:"success"},pulls:[{number:254,draft:true,base:"main",updated_at:new Date().toISOString()}],release:{id:42,tag:"v3.0.0",published_at:new Date().toISOString()}},backup:mode==="backup-16h"?{state:"inventory-complete",count:2,latest:new Date(Date.now()-57600000).toISOString(),latest_attempt:new Date(Date.now()-57600000).toISOString(),latest_complete:new Date(Date.now()-57600000).toISOString(),files:4,expected:4,bytes:55998100,freshness:"fresh",source:{bucket:"bakata-dev-backups-765761474007-us-east-1",prefix:"prod4gb/"}}:mode==="p1-stale-backup"?{state:"inventory-complete",count:2,latest:new Date(Date.now()-7200000).toISOString(),latest_attempt:new Date(Date.now()-7200000).toISOString(),latest_complete:new Date(Date.now()-7200000).toISOString(),files:4,expected:4,bytes:55998100,freshness:"fresh",source:{bucket:"bakata-dev-backups-765761474007-us-east-1",prefix:"prod4gb/"}}:mode==="missing-backup"?{state:"missing",count:0,latest:null,latest_attempt:null,latest_complete:null,files:0,expected:4,bytes:0,freshness:"missing",source:{bucket:"bakata-dev-backups-765761474007-us-east-1",prefix:"prod4gb/"}}:{state:"inventory-complete",count:2,latest:"2026-12-07T08:01:44Z",latest_attempt:"2026-12-07T08:01:44Z",latest_complete:"2026-12-07T08:01:44Z",files:4,expected:4,bytes:55998100,freshness:"stale",source:{bucket:"bakata-dev-backups-765761474007-us-east-1",prefix:"prod4gb/"}},costs:{scope:"account",metric:"UnblendedCost",start:"2026-12-01",end_exclusive:"2026-12-07",estimated:true,usd_micros:2000000,services:[{service:"lightsail",usd_micros:2000000}],billing_captured:mode==="stale-billing"?"2020-01-01T00:00:00Z":new Date().toISOString(),daily:Array.from({length:6},(_,i)=>({date:"2026-12-0"+(i+1),usd_micros:i===0?2000000:0,estimated:true}))}},p2:{state:"fresh",captured:new Date().toISOString(),agents:{scope:"qa",schedule:"DISABLED",executions:{sample_count:10,counts:{RUNNING:0,SUCCEEDED:10,FAILED:0,TIMED_OUT:0,ABORTED:0,PENDING_REDRIVE:0},latest_start:"2026-12-05T22:44:44Z"},alarms:{"runtime-errors":"ALARM"},provisioned:false,availability:"not-provisioned"}},...(mode==="github-main-differs"?{github:{...data.github,main_sha:"e".repeat(40)}}:{}),...(mode==="paginated"&&u.searchParams.get("page")!=="2"?{github:{...data.github,main_sha:"b".repeat(40),next_page_estimate:2}}:{}),...(u.searchParams.get("page")==="2"?{github:{...data.github,page:2,per_page:30,main_sha:"b".repeat(40),next_page_estimate:null,commits:[{sha:"d".repeat(40),short:"d".repeat(12),message:"feat: older fixture commit",author:"donardi-1997",date:"2026-12-08T11:00:00Z",ci:{state:"none",run_id:null,attempt:null},artifact:"unknown",deployed_to:[],installed_to:[],full_ci_verified:false}]}}:{})});
    }
    if(u.origin===auth&&u.pathname==="/logout"&&req.method()==="GET"){
      logoutCount++;assert.equal(u.searchParams.get("logout_uri"),origin+"/");
      return navigate(route,origin+"/");
    }
    unexpected.push(req.method()+" "+u.origin+u.pathname);
    return route.abort();
  });
  const page=await context.newPage();
  page.on("pageerror",e=>errors.push(e.message));
  const waitStatus=async text=>{
    try{await page.getByRole("status").filter({hasText:text}).waitFor({timeout:12000});}
    catch(error){
      console.error("Fixture diagnostics",JSON.stringify({origin:new URL(page.url()).origin,
        status:await page.locator("#status").textContent({timeout:1000}).catch(()=>null),
        exchangeCount,overviewCount,logoutCount,unexpected,errors}));
      await page.screenshot({path:fileURLToPath(new URL("failure.png",reports))}).catch(()=>{});
      throw error;
    }
  };
  const signIn=async()=>{await page.getByRole("button",{name:"Iniciar sesión"}).click();await waitStatus("Inventario actualizado.");};
  const cards=page.locator("#environments article");
  const storage=async()=>page.evaluate(()=>({session:Object.keys(sessionStorage),local:Object.keys(localStorage),url:location.search}));
  await page.goto(origin+"/");
  await waitStatus("Acceso requerido.");
  assert.equal(overviewCount,0);
  assert.equal(await cards.count(),0);
  await page.screenshot({path:fileURLToPath(new URL("login-desktop.png",reports))});
  await page.goto(origin+"/?code=fixture-code&state=wrong");
  await waitStatus("No fue posible completar el acceso.");
  assert.equal(exchangeCount,0);assert.equal(overviewCount,0);
  assert.deepEqual(await storage(),{session:[],local:[],url:""});
  await signIn();
  assert.equal(exchangeCount,1);assert.equal(await cards.count(),2);
  const metrics=page.locator("#metrics article");
  assert.equal(await metrics.count(),5);
  assert.match(await metrics.nth(0).innerText(),/3 \/ 4/);
  assert.match(await metrics.nth(0).innerText(),/1 sin verificar/);
  assert.match(await metrics.nth(1).innerText(),/3 \/ 3/);
  assert.match(await page.locator("#capture").innerText(),/Colombia/);
  // Three clocks kept apart: portal consultation (this client) is labelled
  // separately from the collector/inventory capture in the same payload.
  assert.match(await page.locator("#capture").innerText(),/Consulta del portal:/);
  assert.match(await page.locator("#capture").innerText(),/Captura del inventario:/);
  assert.match(await page.locator("#freshness").innerText(),/Consulta del portal/);
  assert.match(await page.locator("#summary").innerText(),/consulta cada minuto/);
  assert.match(await page.locator("#summary").innerText(),/evidencia de host se publica cada ~2 minutos/);
  assert.match(await page.locator("#summary").innerText(),/inventario P1 cada ~30 minutos/);
  assert.equal(await page.locator("#metrics .metric strong").first().evaluate(el=>getComputedStyle(el).overflowWrap),"break-word");
  assert.equal(await page.locator("#metrics .metric strong").first().evaluate(el=>getComputedStyle(el).hyphens),"auto");
  const nav=page.getByRole("navigation",{name:"Navegación operativa"});
  assert.equal(await nav.getByRole("link").count(),12);
  for(const a of await nav.getByRole("link").all()){
    const target=await a.getAttribute("href");
    assert.match(target,/^#[a-z0-9-]+$/);
    assert.equal(await page.locator(target).count(),1);
  }
  const releases=page.locator("#releases");
  const config=page.locator("#config");
  assert.match(await config.innerText(),/Configuración del portal/);
  assert.match(await config.innerText(),/Solo lectura · despliegues deshabilitados/);
  assert.match(await config.innerText(),/Activación: bloqueada/);
  assert.match(await config.innerText(),/Activación: no aprovisionado/);
  assert.match(await config.innerText(),/Público \(sin credencial\)/);
  assert.match(await page.locator("#freshness").innerText(),/P0 fresca · P1 fresca · P2 fresca · GitHub pública/);
  const bcs=page.locator("#bcs");
  assert.match(await bcs.innerText(),/Customer Service \(BCS\)/i);
  assert.match(await bcs.innerText(),/Conversaciones abiertas/i);
  assert.match(await bcs.innerText(),/Atención humana/i);
  assert.match(await bcs.innerText(),/Beneficio: sin COGS/i);
  assert.match(await bcs.innerText(),/ninguna bandera activa/i);
  const scheduler=page.locator("#action-scheduler");
  assert.match(await scheduler.innerText(),/Action Scheduler/);
  assert.match(await scheduler.innerText(),/Pendientes/);
  assert.match(await scheduler.innerText(),/Deshabilitado/);
  assert.match(await scheduler.innerText(),/Solo lectura/);
  const agents=page.locator("#agents");
  assert.match(await agents.innerText(),/Agents \(BAB\)/);
  assert.match(await agents.innerText(),/Sesión activa/);
  assert.match(await agents.innerText(),/Sesión sin verificar/);
  assert.match(await agents.innerText(),/1 confirmadas · 1 sin verificar/);
  assert.match(await agents.innerText(),/última actividad hace/);
  assert.match(await agents.innerText(),/Solo registrado/);
  assert.match(await agents.innerText(),/A6/);
  assert.match(await agents.innerText(),/A12/);
  assert.match(await agents.innerText(),/no implica una sesión activa/);
  const originalAgents=data.agents;
  data.agents={...originalAgents,sessions:{active:1,unknown:2},agents:[...originalAgents.agents,{id:"A19",registered:false,active_session:"unknown",task:"sin responsabilidad",blockers:0,pending_messages:0,last_activity:new Date().toISOString()}]};
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await agents.innerText(),/Registrados: 4 de 5 filas/);
  assert.match(await agents.innerText(),/sobre 5 filas/);
  assert.match(await agents.innerText(),/1 confirmadas · 2 sin verificar/);
  assert.match(await agents.innerText(),/A19/);
  assert.match(await agents.innerText(),/ventana de frescura del consumidor: 15 min \(900 s\)/);
  data.agents=originalAgents;
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  // BAB consumer TTL is 900 s (backend state): a stale aggregate captured
  // an hour ago renders Vencido and never fresh counts.
  data.agents={...originalAgents,state:"stale",captured:Math.floor(Date.now()/1000)-3600};
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await agents.innerText(),/Vencido/);
  assert.match(await agents.innerText(),/Captura BAB vencida hace 1 h/);
  assert.match(await agents.innerText(),/ventana de frescura del consumidor: 15 min \(900 s\)/);
  data.agents=originalAgents;
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  data.bcs=null;
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await bcs.innerText(),/Proyección no disponible/);
  assert.equal(await releases.locator("[data-target]").count(),2);
  assert.match(await releases.innerText(),/Versiones y commits de main/);
  assert.match(await releases.innerText(),/acceso público sin credencial/);
  assert.match(await releases.innerText(),/feat: fixture commit/);
  assert.match(await releases.innerText(),/CI exitoso/);
  assert.match(await releases.innerText(),/Desplegado en: PROD/);
  assert.match(await releases.locator('#release-environments [data-release-target="production"]').innerText(),/Activación: bloqueada/);
  assert.match(await releases.locator('#release-environments [data-release-target="qa"]').innerText(),/Activación: no aprovisionado/);
  assert.equal(await releases.locator("#release-commits .commit").count(),1);
  assert.match(await releases.innerText(),/CI inventario exacto observado: success/);
  assert.match(await releases.innerText(),/tercer destino Dev/i);
  assert.match(await releases.locator('[data-target="qa"]').innerText(),/No aprovisionado/);
  assert.match(await releases.locator('[data-target="production"]').innerText(),/SHA distinto/);
  assert.equal(await releases.getByRole("button").count(),2);
  assert.match(await releases.locator("#release-request-intake").innerText(),/API de solicitudes aún no habilitada/);
  assert.equal(requestPosts+prepareCalls+requestReads,0);
  for(const button of await releases.getByRole("button").all()) assert.equal(await button.isDisabled(),true);
  const version=releases.getByLabel("Versión candidata");
  assert.equal(await version.inputValue(),"b".repeat(40));
  assert.match(await releases.innerText(),/Intelligence census: Listado/);
  assert.match(await releases.innerText(),/Artefacto tienda \(BPR\): Listado/);
  assert.match(await releases.innerText(),/SHA-256 contenedor GitHub/);
  const prodCommand=releases.getByLabel("Preparar plan para Producción (manual)");
  const qaCommand=releases.getByLabel("Preparar plan para TEST (manual)");
  assert.match(await prodCommand.inputValue(),/target=production/);
  assert.equal(await qaCommand.count(),0);
  assert.match(await prodCommand.inputValue(),/publisher_run=55 -f publisher_attempt=2 -f expected_artifact_id=56/);
  assert.match(await prodCommand.inputValue(),/expected_github_digest=sha256:e{64}/);
  assert.equal(await prodCommand.getAttribute("readonly"),"");
  // Pagination: "Main según GitHub" is the backend main_sha (b...), never
  // the first commit of the older page (d...).
  mode="paginated";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await releases.innerText(),/Main según GitHub: b{12}\./);
  slowOverview=true;
  await releases.getByRole("button",{name:"Ver commits anteriores"}).click();
  await releases.getByText("Consultando inventario…",{exact:true}).waitFor({timeout:5000});
  await waitStatus("Inventario actualizado.");
  slowOverview=false;
  assert.match(await releases.innerText(),/feat: older fixture commit/);
  assert.match(await releases.innerText(),/Main según GitHub: b{12}\./);
  assert.doesNotMatch(await releases.innerText(),/Main según GitHub: d{12}/);
  mode="ok";
  await releases.getByRole("button",{name:"Volver a los más recientes"}).click();
  await waitStatus("Inventario actualizado.");
  assert.match(await releases.innerText(),/feat: fixture commit/);
  mode="expired-store";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await releases.innerText(),/Artefacto tienda \(BPR\): Caducado/);
  assert.doesNotMatch(await releases.innerText(),/SHA-256 contenedor GitHub/);
  assert.equal(await prodCommand.count(),0);
  assert.equal(await qaCommand.count(),0);
  mode="ok";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  await version.selectOption("c".repeat(40));
  assert.equal(await prodCommand.count(),0);
  assert.match(await releases.innerText(),/SHA seleccionado: c{40}/);
  assert.match(await releases.innerText(),/Intelligence census: sin inventario/);
  assert.match(await releases.innerText(),/Artefacto tienda \(BPR\): sin inventario/);
  assert.match(await version.locator("option:checked").innerText(),/failure/);
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.equal(await version.inputValue(),"c".repeat(40));
  await version.selectOption("b".repeat(40));
  mode="pr-ci";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await releases.innerText(),/CI inventario exacto de main: sin verificar/);
  assert.equal(await prodCommand.count(),0);
  mode="ok";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  await page.getByRole("button",{name:"Modo oscuro"}).click();
  assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
  assert.equal(await page.getByRole("button",{name:"Modo claro"}).getAttribute("aria-pressed"),"true");
  assert.equal(await page.evaluate(()=>localStorage.getItem("bakata-control-theme")),"dark");
  await page.screenshot({path:fileURLToPath(new URL("inventory-dark.png",reports)),fullPage:true});
  // Persisted theme is applied on load after a full reload, and the session
  // is restored silently through the authorize flow (no gate click, one new
  // token exchange; unauthenticated paths never probe an endpoint first).
  const exchangesBeforeReload=exchangeCount;
  await page.reload();await waitStatus("Inventario actualizado.");
  assert.equal(exchangeCount,exchangesBeforeReload+1);
  assert.equal(await cards.count(),2);
  assert.equal(await page.locator("#access").isHidden(),true);
  assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
  assert.equal(await page.getByRole("button",{name:"Modo claro"}).getAttribute("aria-pressed"),"true");
  // Silent restore with no SSO session: authorize returns an error, the
  // bootstrap fails closed to the gate (marker cleared, no token exchange,
  // no overview probe, no redirect loop) and a click signs in again.
  authorizeError=true;
  const overviewsBeforeError=overviewCount,exchangesBeforeError=exchangeCount;
  await page.reload();await waitStatus("No fue posible completar el acceso.");
  assert.equal(overviewCount,overviewsBeforeError);
  assert.equal(exchangeCount,exchangesBeforeError);
  assert.equal(await cards.count(),0);
  assert.deepEqual((await storage()).session,[]);
  authorizeError=false;
  await signIn();
  await page.getByRole("button",{name:"Modo claro"}).click();
  assert.equal(await page.locator("html").getAttribute("data-theme"),"light");
  assert.equal(await page.evaluate(()=>localStorage.getItem("bakata-control-theme")),"light");
  assert.match(await page.locator("#p0").innerText(),/Checkout montado de producción/);
  assert.match(await page.locator("#p0").innerText(),/Contenedor proxy/);
  assert.match(await page.locator("#p0").innerText(),/bakata-proxy · running/);
  assert.match(await page.locator("#p0").innerText(),/bakata-cutover-wp · running/);
  assert.match(await cards.nth(0).innerText(),/Hostname del host/);
  assert.match(await cards.nth(0).innerText(),/ip-172-26-7-217/);
  assert.match(await cards.nth(0).innerText(),/mi-00a0a0f9c8820db5c/);
  assert.doesNotMatch(await cards.nth(1).innerText(),/Hostname del host/);
  assert.match(await cards.nth(0).innerText(),/Commit observado/);
  assert.equal(await cards.nth(0).getByRole("link",{name:"a".repeat(12),exact:true}).getAttribute("href"),"#p0");
  assert.doesNotMatch(await cards.nth(0).innerText(),/Ver observabilidad/);
  assert.match(await cards.nth(1).innerText(),/Sin observación de host/);
  assert.match(await page.locator("#p1").innerText(),/Último intento/);
  assert.match(await page.locator("#p1").innerText(),/Última copia completa/);
  const resourceCards=page.locator("#host-resources .metric");
  assert.equal(await resourceCards.count(),4);
  assert.match(await resourceCards.nth(0).innerText(),/0 %/);
  assert.match(await resourceCards.nth(1).innerText(),/52 %/);
  assert.match(await resourceCards.nth(2).innerText(),/79 %/);
  assert.match(await resourceCards.nth(3).innerText(),/1 d 1 h/);
  assert.match(await page.locator("#p1").innerText(),/Antigüedad/);
  assert.match(await page.locator("#p0").innerText(),/Foundation checks · success/);
  assert.equal(await page.locator("#p0 a").first().getAttribute("href"),"https://github.com/donardi-1997/bakata/actions/runs/42");
  assert.equal(await page.locator("#p0 a").count(),2);
  assert.match(await page.locator("#p0").innerText(),/2 min 0 s/);
  assert.match(await page.locator("#p0").innerText(),/#41 · failure/);
  assert.match(await page.locator("#p1").innerText(),/main difiere del checkout observado/);
  assert.match(await page.locator("#p1").innerText(),/v3\.0\.0/);
  assert.equal(await page.getByRole("link",{name:"#254",exact:true}).getAttribute("href"),"https://github.com/donardi-1997/bakata/pull/254");
  assert.match(await page.locator("#p1").innerText(),/Despliegue bloqueado/);
  assert.match(await page.locator("#p1").innerText(),/4 \/ 4/);
  assert.match(await page.locator("#p1").innerText(),/prod4gb\//);
  assert.match(await page.locator("#p1").innerText(),/Vencido/);
  assert.match(await page.locator("#p1").innerText(),/Integridad \(recibo remoto\)/);
  assert.match(await page.locator("#p1").innerText(),/Restauración \(ensayo desechable\)/);
  assert.match(await page.locator("#p1").innerText(),/Commit fuente del respaldo/);
  assert.match(await page.locator("#p1").innerText(),/Sin verificar: sin salida del colector/);
  assert.match(await page.locator("#p1").innerText(),/Sin salida de verificación del colector en esta captura/);
  assert.match(await page.locator("#p1").innerText(),/El último intento y la última copia completa son el mismo grupo/);
  assert.match(await releases.locator("#release-operations").innerText(),/misma fórmula que el CID de la solicitud/);
  assert.match(await page.locator("#finops").innerText(),/Lightsail/);
  const forecastCard=page.locator("#finops .metric").filter({has:page.locator(".label").filter({hasText:/^Proyección de cierre$/i})});
  assert.equal(await forecastCard.count(),1);
  assert.equal(await forecastCard.locator(".label").textContent(),"Proyección de cierre");
  assert.match(await forecastCard.locator("strong").innerText(),/USD\s+10,3333/);
  assert.equal(await page.locator("#finops progress").count(),7);
  await page.locator("#planning-budget").fill("5");
  assert.match(await page.locator("#finops").innerText(),/40\.0 %/);
  assert.match(await page.locator("#finops").innerText(),/Proyección supera la referencia/);
  await page.locator("#planning-budget").fill("");

  assert.match(await page.locator("#p2").innerText(),/Agentes BBA · TEST/);
  assert.match(await page.locator("#p2").innerText(),/Deshabilitada/);
  assert.match(await page.locator("#p2").innerText(),/Sin host TEST/);
  const catalogMetrics=page.locator("#catalog-metrics");
  assert.match(await catalogMetrics.innerText(),/Identidades observadas/i);
  const catalogValues=catalogMetrics.locator(".metric strong");
  assert.equal(await catalogValues.count(),3);
  assert.equal(await catalogValues.nth(0).innerText(),"12");
  assert.equal(await catalogValues.nth(1).innerText(),"24");
  assert.doesNotMatch(await catalogValues.nth(2).innerText(),/Sin evidencia|Catálogo vacío/);
  assert.match(await page.locator("#p2").innerText(),/Intelligence es el propietario del embudo/);
  assert.doesNotMatch(await page.locator("#p2").innerText(),/Productos filtrados|Rentabilidad evaluada/);
  assert.equal(await page.locator('#p2 a[href="https://bakata.store/wp-admin/admin.php?page=bakata-funnel"]').count(),1);
  assert.match(await page.locator("#alerts").innerText(),/Errores de runtime: Alarma activa/);
  const alerts=page.locator("#alert-center");
  assert.equal(await alerts.locator('[data-level="critical"]').count(),0);
  assert.match(await alerts.locator('[data-level="warning"]').filter({hasText:"Errores de runtime"}).innerText(),/BBA QA/);
  await page.locator("#alert-filter").selectOption("critical");
  assert.equal(await alerts.locator(".alert-item").count(),0);
  await page.locator("#alert-filter").selectOption("all");
  await page.locator("#planning-budget").fill("2");
  assert.match(await alerts.innerText(),/Presupuesto local: referencia alcanzada o superada/);
  assert.match(await alerts.innerText(),/Proyección supera la referencia local/);
  await page.locator("#planning-budget").fill("");
  assert.doesNotMatch(await alerts.innerText(),/Presupuesto local: referencia alcanzada/);
  mode="critical-alert";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await alerts.locator('[data-level="critical"]').innerText(),/Tienda HTTPS: incidencia observada/);
  await page.locator("#alert-filter").selectOption("warning");
  assert.equal(await alerts.locator('[data-level="critical"]').count(),0);
  mode="old-catalog";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.equal(await page.locator("#alert-filter").inputValue(),"warning");
  assert.match(await alerts.innerText(),/Última observación de catálogo mayor de 24 horas/);
  await page.locator("#alert-filter").selectOption("all");
  mode="ok";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");

  assert.equal(await page.locator("#environments script").count(),0);
  assert.match(await cards.nth(1).innerText(),/<script>fixture<\/script>/);
  assert.deepEqual(await storage(),{session:["bco-sso-restore-v1"],local:["bakata-control-theme"],url:""});
  assert.equal(await cards.nth(0).getByRole("link",{name:"Administración"}).getAttribute("href"),"https://bakata.store/wp-admin/");
  await page.screenshot({path:fileURLToPath(new URL("inventory-desktop.png",reports)),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.screenshot({path:fileURLToPath(new URL("inventory-mobile.png",reports)),fullPage:true});
  mode="stale-repository";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#p1").innerText(),/Sin muestra reciente de pull requests/);
  assert.doesNotMatch(await page.locator("#p1").innerText(),/v3\.0\.0/);
  assert.match(await releases.innerText(),/CI inventario exacto de main: sin verificar/);
  assert.equal(await releases.locator("a:not(#release-commits a)").count(),1);
  assert.equal(await version.inputValue(),"");
  assert.equal(await version.isDisabled(),true);
  mode="github-main-differs";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#p1").innerText(),/Fuente de main: GitHub/);
  assert.match(await page.locator("#p1").innerText(),/e{12}/);
  assert.match(await releases.innerText(),/Main según GitHub: e{12}\./);
  mode="ok";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  mode="stale-billing";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#finops").innerText(),/Facturación vencida/);
  assert.equal(await page.locator("#finops progress").count(),0);
  for(const state of ["stale-catalog","missing-catalog","empty-catalog"]){
    mode=state;
    await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
    assert.deepEqual(await catalogValues.allTextContents(),state==="empty-catalog"?["0","0","Catálogo vacío"]:["Sin evidencia","Sin evidencia","Sin evidencia"]);
    assert.match(await page.locator("#p2").innerText(),/Agentes BBA · TEST/);
  }
  mode="stale-resources";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await resourceCards.nth(0).innerText(),/Sin verificar/);
  assert.doesNotMatch(await resourceCards.nth(1).innerText(),/52 %/);
  assert.match(await page.locator("#p0").innerText(),/Checkout montado de producción/);
  mode="missing-backup";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await metrics.nth(2).innerText(),/Sin copias encontradas/);
  assert.match(await page.locator("#p1").innerText(),/Sin copias encontradas/);
  assert.match(await alerts.innerText(),/Respaldos: sin copias encontradas/);
  // Three clocks: P1 fresh + backup 16 h shows only the age (no expired
  // alarm); P1 capture expired gates the backup section even when the
  // backup itself is only 2 h old.
  mode="backup-16h";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#p1").innerText(),/Antigüedad/);
  assert.match(await page.locator("#p1").innerText(),/16 h/);
  assert.match(await page.locator("#p1").innerText(),/Reciente/);
  assert.doesNotMatch(await page.locator("#p1").innerText(),/captura del colector vencida/);
  assert.doesNotMatch(await metrics.nth(2).innerText(),/Vencido|Captura vencida/);
  assert.match(await metrics.nth(2).innerText(),/Inventario completo/);
  assert.match(await metrics.nth(2).innerText(),/antigüedad 16 h/);
  mode="p1-stale-backup";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#p1").innerText(),/captura del colector vencida/);
  assert.match(await page.locator("#p1").innerText(),/Antigüedad/);
  assert.match(await metrics.nth(2).innerText(),/Captura vencida/);
  assert.match(await alerts.innerText(),/captura del colector vencida/);
  mode="ok";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  mode="no-workflows";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#ci-metrics").innerText(),/Sin verificar/);
  assert.doesNotMatch(await page.locator("#ci-metrics").innerText(),/0 \/ 0/);
  assert.match(await page.locator("#p1").innerText(),/4 \/ 4/);
  mode="stale";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.match(await page.locator("#p0").innerText(),/Evidencia obsoleta \(sin evidencia reciente\)/);
  assert.match(await page.locator("#p1").innerText(),/Evidencia P1 obsoleta/);
  assert.match(await page.locator("#p1").innerText(),/Despliegues bloqueados/);
  assert.match(await page.locator("#p2").innerText(),/Evidencia obsoleta \(sin evidencia reciente de agentes\)/);
  assert.equal(await alerts.locator('[data-level="critical"]').count(),0);
  assert.equal(await alerts.locator('[data-level="unknown"]').count(),4);
  assert.doesNotMatch(await page.locator("#p0").innerText(),/Checkout montado de producción/);
  assert.match(await metrics.nth(0).innerText(),/Sin verificar/);
  assert.match(await metrics.nth(1).innerText(),/0 \/ 3/);
  assert.equal(await releases.locator("a:not(#release-commits a)").count(),0);
  assert.match(await cards.nth(0).innerText(),/Commit observado/);
  assert.equal(await cards.nth(0).getByRole("link",{name:"a".repeat(12),exact:true}).count(),0);
  assert.match(await releases.innerText(),/Sin evidencia suficiente/);
  assert.equal(await page.locator("#finops").count(),1);
  mode="unavailable";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario no disponible.");
  assert.equal(await cards.count(),0);
  assert.equal(await page.locator("#capture").innerText(),"");
  assert.equal(await metrics.count(),0);
  assert.equal(await releases.locator("*").count(),0);
  mode="duplicate";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario no disponible.");
  assert.equal(await cards.count(),0);
  mode="ok";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Inventario actualizado.");
  assert.equal(await cards.count(),2);
  mode="forbidden";
  await page.getByRole("button",{name:"Actualizar inventario"}).click();await waitStatus("Acceso no autorizado");
  assert.equal(await cards.count(),0);assert.equal(await page.locator("#overview").isVisible(),false);
  mode="ok";ttl=2;
  await page.clock.install();
  await signIn();
  await page.clock.fastForward(3000);
  await waitStatus("Sesión vencida.");
  assert.equal(await cards.count(),0);assert.equal(await page.locator("#overview").isVisible(),false);
  ttl=900;
  await signIn();
  await page.getByRole("button",{name:"Cerrar sesión"}).click();
  await waitStatus("Acceso requerido.");
  assert.equal(logoutCount,1);assert.equal(await cards.count(),0);assert.equal(await metrics.count(),0);
  assert.equal(await releases.locator("*").count(),0);
  // Theme preference is not session data: logout keeps it.
  assert.equal(await page.evaluate(()=>localStorage.getItem("bakata-control-theme")),"light");
  assert.deepEqual(await storage(),{session:[],local:["bakata-control-theme"],url:""});
  requestCapability=true;requestFault=true;
  await page.reload();await waitStatus("Acceso requerido.");await signIn();
  const intake=releases.locator("#release-request-intake");
  // CID feedback: shown only for a non-empty invalid value, cleared when
  // valid or empty; Consultar stays disabled until the value is valid.
  const cidInput=intake.locator("#release-cid-query");
  const cidError=intake.locator("#release-cid-error");
  const cidMessage="El identificador debe tener 64 caracteres hexadecimales en minúsculas.";
  assert.equal(await cidError.getAttribute("aria-live"),"polite");
  assert.equal(await cidError.textContent(),"");
  await cidInput.fill("xyz");
  assert.equal(await cidError.textContent(),cidMessage);
  assert.equal(await cidInput.getAttribute("aria-describedby"),"release-cid-error");
  assert.equal(await cidInput.getAttribute("aria-invalid"),"true");
  assert.equal(await intake.getByRole("button",{name:"Consultar",exact:true}).isDisabled(),true);
  await cidInput.fill("a".repeat(64));
  assert.equal(await cidError.textContent(),"");
  assert.equal(await cidInput.getAttribute("aria-invalid"),"false");
  assert.equal(await intake.getByRole("button",{name:"Consultar",exact:true}).isDisabled(),false);
  await cidInput.fill("XYZ");
  assert.equal(await cidError.textContent(),cidMessage);
  assert.equal(await cidInput.getAttribute("aria-invalid"),"true");
  assert.equal(await intake.getByRole("button",{name:"Consultar",exact:true}).isDisabled(),true);
  await cidInput.fill("");
  assert.equal(await cidError.textContent(),"");
  assert.equal(await cidInput.getAttribute("aria-invalid"),"false");
  assert.equal(await intake.getByRole("button",{name:"Consultar",exact:true}).isDisabled(),true);
  prepareFault=true;
  await intake.getByRole("button",{name:"Revalidar solicitud"}).click();
  await intake.getByText("No se pudo verificar el Full CI exacto. (HTTP 409).",{exact:true}).waitFor();
  assert.equal(await intake.getByLabel("Confirmación de solicitud").count(),0);
  assert.equal(requestPosts,0);
  prepareFault=false;
  await intake.getByRole("button",{name:"Revalidar solicitud"}).click();
  const confirm=intake.getByLabel("Confirmación de solicitud");await confirm.waitFor();
  const register=intake.getByRole("button",{name:"Registrar solicitud (sin desplegar)"});
  assert.equal(await register.isDisabled(),true);
  await confirm.fill("incorrecta");assert.equal(await register.isDisabled(),true);
  await confirm.fill("AUTORIZO DESPLEGAR EN PRODUCCION");await register.click();
  await intake.getByText("Registro sin confirmar.",{exact:false}).waitFor();
  assert.equal(requestPosts,1);assert.equal(prepareCalls,2);
  assert.equal(await intake.getByRole("button",{name:"Revalidar solicitud"}).isDisabled(),true);
  assert.equal(await register.count(),0);
  await intake.getByRole("button",{name:"Consultar solicitud"}).click();
  await intake.getByText("Solicitud consultada · ejecución bloqueada.",{exact:true}).waitFor();
  assert.equal(requestReads,1);assert.equal(requestPosts,1);
  const execCommand=intake.getByLabel("Ejecución manual en GitHub (copiar comando)");
  assert.match(await execCommand.inputValue(),/gh workflow run ops-deploy\.yml --repo donardi-1997\/bakata --ref main -f source=b{40} -f target=production -f publisher_run=55 -f publisher_attempt=2 -f expected_artifact_id=56 -f expected_github_digest=sha256:e{64}/);
  assert.doesNotMatch(await execCommand.inputValue(),/authorization=|owner_sub=|-f dispatch=/);
  assert.match(await intake.innerText(),/doble opt-in \(dispatch=true y BCO_DISPATCH_ENABLED=true\)/);
  assert.match(await intake.innerText(),/se recalculan desde idénticas referencias fijadas \(misma fórmula\)/);
  assert.equal(await releases.getByRole("button",{name:"Desplegar a Producción"}).isDisabled(),true);
  await page.getByRole("button",{name:"Cerrar sesión"}).click();await waitStatus("Acceso requerido.");
  assert.equal(await releases.locator("*").count(),0);
  assert.deepEqual(await storage(),{session:[],local:["bakata-control-theme"],url:""});
  assert.deepEqual(unexpected,[]);
  assert.deepEqual(errors,[]);
  console.log("BCO portal browser acceptance: simulated PKCE/state, authorized overview, responsive, failure recovery, denial, expiry and logout PASS");
  await context.close();
}finally{await browser.close();}
