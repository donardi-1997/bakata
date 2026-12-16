"use strict";
const $=id=>document.getElementById(id);
let config=null, access=null, expires=0, generation=0, expiryTimer=null, pollTimer=null, evidence=null, overviewLoadedAt=null;
const STORE="bco-pkce-v1";
// Silent SSO restore marker (not a credential): set only after a successful
// token exchange, cleared by clearSession/logout/expiry. On reload the
// bootstrap re-runs the existing authorize redirect once; a valid Cognito
// SSO session returns a code with no click, while no/invalid SSO lands on
// the login gate. The access token itself is never persisted (memory only)
// and no me-probe endpoint exists in any route, so unauthenticated load makes
// no authenticated request at all.
const SESSION_RESTORE="bco-sso-restore-v1";
function sessionRestoreMarked(){try{return sessionStorage.getItem(SESSION_RESTORE)==="1";}catch{return false;}}
let planningBudget="", selectedRelease=null, selectedArtifact=null, releasePage=1;
let requestState={busy:false, pins:null, eligibility:null, cid:null, cidQuery:"", row:null, message:"", confirmation:"", uncertain:false};
function status(value){$("status").textContent=value;}
const colombia=new Intl.DateTimeFormat("es-CO",{timeZone:"America/Bogota",dateStyle:"medium",timeStyle:"medium"});
function localDate(value){const ms=typeof value==="string"?Date.parse(value):NaN;return Number.isFinite(ms)?colombia.format(ms)+" (Colombia)":"Sin verificar";}
function freshEvidence(e,limit){const age=Date.now()-Date.parse(e?.captured||"");return e?.state==="fresh"&&Number.isFinite(age)&&age>=-30000&&age<=limit;}
function durationAgo(value){const ms=Date.parse(value||"");if(!Number.isFinite(ms))return "Sin verificar";let age=Date.now()-ms;if(age<-30000)return "Sin verificar";if(age<0)age=0;const days=Math.floor(age/86400000);if(days>0)return days+" d "+Math.floor(age%86400000/3600000)+" h";return Math.floor(age/3600000)+" h "+Math.floor(age%3600000/60000)+" min";}
function envelopeLabel(e,limit){if(e?.state==="missing")return "sin publicar";if(freshEvidence(e,limit))return "fresca";if(Number.isFinite(Date.parse(e?.captured||"")))return "obsoleta · capturada hace "+durationAgo(e.captured);return "sin verificar";}
// Three clocks, kept apart: portal consultation (last successful /api/overview
// load on this client), collector capture (payload captured per section) and
// backup age (latest complete copy vs the 24 h threshold, gated by the P1
// collector clock at 1 h). A stale collector never presents old values as
// current, even when the backup itself is younger than 24 h.
function portalQueryLabel(){return overviewLoadedAt?localDate(new Date(overviewLoadedAt).toISOString()):"Sin verificar";}
function backupAgeExpired(b){const age=Date.now()-Date.parse(b?.latest_complete||b?.latest||"");return Number.isFinite(age)&&age>86400000;}
function backupFreshnessLabel(b,envelopeStale){
  if(!b)return "Sin verificar";
  if(envelopeStale)return "captura del colector vencida";
  if(backupAgeExpired(b))return "Vencido";
  return b.freshness==="fresh"?"Reciente":b.freshness==="stale"?"Vencido":"Sin verificar: sin salida del colector";
}
function heading(text,id){const h=element("h3",text);h.id=id;return h;}
function metric(label,value,detail){const card=element("article",null,"metric");card.append(element("div",label,"label"),element("strong",value),element("div",detail,"note"));return card;}
function renderSummary(data){
  const panel=$("metrics");panel.replaceChildren();
  const p0=freshEvidence(data.p0,300000),p1=freshEvidence(data.p1,3600000),p2=freshEvidence(data.p2,300000);
  const checks=["wordpress","database","storefront","woo_store_api"];
  const healthy=p0?checks.filter(k=>data.p0.production?.[k]==="healthy").length:0;
  const failed=p0?checks.filter(k=>data.p0.production?.[k]==="unhealthy").length:0;
  const known=p0?healthy+failed:0;
  const b=data.p1?.backup||null,candidate=p1?data.p1.costs:null,a=p2?data.p2.agents:null;
  const cost=candidate&&(!candidate.billing_captured||billingFresh(candidate))?candidate:null;
  const money=new Intl.NumberFormat("es-CO",{style:"currency",currency:"USD",currencyDisplay:"code",maximumFractionDigits:4});
  panel.append(metric("Salud de producción",p0?healthy+" / 4":"Sin verificar",p0?failed+" con incidencia · "+(4-known)+" sin verificar":"P0 sin evidencia reciente"),
    metric("Evidencias P0–P2",[p0,p1,p2].filter(Boolean).length+" / 3","Capturas recientes, no certificación integral"),
    metric("Respaldos",b?.state==="missing"?"Sin copias encontradas":b&&!p1&&b.freshness!=="missing"?"Captura vencida":b&&backupAgeExpired(b)?"Vencido":b?.freshness==="stale"?"Vencido":b?.state==="inventory-complete"?"Inventario completo":b?"Incompleto":"Sin verificar",b?(b.source?"Fuente "+b.source.bucket+(b.source.prefix?"/"+b.source.prefix:""):"Fuente sin declarar")+(b.restore==="verified-disposable"?" · restauración verificada en ensayo desechable":" · restauración sin verificar")+(b.latest_complete?" · última completa "+localDate(b.latest_complete)+" · antigüedad "+backupAgeLabel(b.latest_complete):b.state==="missing"?" · sin copias en el inventario":""):"Sin inventario reciente"),
    metric("Costos AWS",Number.isSafeInteger(cost?.usd_micros)?money.format(cost.usd_micros/1000000):"Sin verificar",cost?cost.start+" a "+cost.end_exclusive+" (fin exclusivo)"+(cost.estimated?" · estimado":""):"Cuenta completa"),
    metric("Agentes BBA · TEST",a?.provisioned===false?"No aprovisionado":a?.schedule==="ENABLED"?"Habilitada":a?.schedule==="DISABLED"?"Deshabilitada":"Sin verificar",a?.provisioned===false?"Sin host TEST; solo datos históricos":"Programación diaria, no resultados comerciales"));
  const github=data.github,githubState=github?.state==="available"
    ? ({app:"App autenticada",public:"pública",injected:"verificada"}[github.auth]||"sin verificar")
    : github?.auth==="failed"?"fallo de autenticación":"no disponible";
  const freshness=element("p",["P0 "+envelopeLabel(data.p0,300000),"P1 "+envelopeLabel(data.p1,3600000),
    "P2 "+envelopeLabel(data.p2,300000),"GitHub "+githubState,"Consulta del portal "+portalQueryLabel()].join(" · "),"note");
  freshness.id="freshness";
  panel.append(freshness);
}
const THEME_KEY="bakata-control-theme";
function syncThemeButton(dark){const button=$("theme");if(!button)return;button.setAttribute("aria-pressed",String(dark));button.textContent=dark?"Modo claro":"Modo oscuro";}
function storedTheme(){try{const value=localStorage.getItem(THEME_KEY);return value==="dark"||value==="light"?value:null;}catch{return null;}}
function applyStoredTheme(){const value=storedTheme();if(!value)return;document.documentElement.dataset.theme=value;syncThemeButton(value==="dark");}
// Deferred script: applying here is the earliest point in app.js; the
// stored choice survives reload/logout (clearSession only drops session
// state, never localStorage) and defaults to the light HTML above.
applyStoredTheme();
if(sessionRestoreMarked()){$("access").hidden=true;status("Restableciendo sesión…");}
function toggleTheme(){
  const dark=document.documentElement.dataset.theme!=="dark";
  const value=dark?"dark":"light";
  document.documentElement.dataset.theme=value;
  try{localStorage.setItem(THEME_KEY,value);}catch{}
  syncThemeButton(dark);
}
function base64url(bytes){return btoa(String.fromCharCode(...bytes)).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");}
function random(){return base64url(crypto.getRandomValues(new Uint8Array(32)));}
function element(tag,value,cls){const el=document.createElement(tag);if(value!=null)el.textContent=String(value);if(cls)el.className=cls;return el;}
function clearSession(){requestState={busy:false,pins:null,eligibility:null,cid:null,cidQuery:"",row:null,message:"",confirmation:"",uncertain:false};planningBudget="";selectedRelease=null;selectedArtifact=null;releasePage=1;alertFilter="all";clearTimeout(pollTimer);pollTimer=null;evidence=null;overviewLoadedAt=null;clearTimeout(expiryTimer);expiryTimer=null;generation++;try{sessionStorage.removeItem(SESSION_RESTORE);}catch{}access=null;expires=0;$("overview").hidden=true;$("metrics").replaceChildren();$("environments").replaceChildren();$("p0").replaceChildren();$("p1").replaceChildren();$("releases").replaceChildren();$("p2").replaceChildren();$("finops").replaceChildren();$("alerts").replaceChildren();$("config").replaceChildren();$("bcs").replaceChildren();$("action-scheduler").replaceChildren();$("agents").replaceChildren();$("capture").textContent="";$("logout").hidden=true;$("access").hidden=false;}
function validConfig(c){return c&&c.origin===location.origin&&/^https:\/\/[a-z0-9-]+\.auth\.[a-z0-9-]+\.amazoncognito\.com$/.test(c.authOrigin)&&/^[a-z0-9]{10,128}$/.test(c.clientId)&&(c.loginLanguage===undefined||c.loginLanguage==="es")&&(c.releaseRequests===undefined||typeof c.releaseRequests==="boolean");}
async function login(){
  if(!config)return;
  $("login").disabled=true;
  try{
    const verifier=random(),state=random();
    const challenge=base64url(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(verifier))));
    sessionStorage.setItem(STORE,JSON.stringify({verifier,state,at:Date.now()}));
    const url=new URL("/oauth2/authorize",config.authOrigin);
    url.search=new URLSearchParams({client_id:config.clientId,response_type:"code",scope:"openid bakata-control/read"+(config.releaseRequests===true?" bakata-control/release-request":""),redirect_uri:config.origin+"/",state,code_challenge:challenge,code_challenge_method:"S256"});
    if(config.loginLanguage==="es")url.searchParams.set("lang","es");
    location.assign(url.href);
  }catch{status("No fue posible iniciar el acceso.");$("login").disabled=false;$("access").hidden=false;}
}
async function callback(){
  const params=new URLSearchParams(location.search);
  if(!params.has("code")&&!params.has("error"))return false;
  history.replaceState(null,"",location.pathname);
  let saved=null;
  try{saved=JSON.parse(sessionStorage.getItem(STORE));}catch{}
  sessionStorage.removeItem(STORE);
  const code=params.get("code");
  if(params.has("error")||params.getAll("code").length!==1||params.getAll("state").length!==1||!saved||saved.state!==params.get("state")||!/^[A-Za-z0-9_-]{43}$/.test(saved.verifier)||typeof saved.at!=="number"||Date.now()-saved.at<0||Date.now()-saved.at>600000||!code||code.length>2048)throw Error("invalid callback");
  const r=await fetch(config.authOrigin+"/oauth2/token",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body:new URLSearchParams({grant_type:"authorization_code",client_id:config.clientId,code,redirect_uri:config.origin+"/",code_verifier:saved.verifier}),credentials:"omit",cache:"no-store",redirect:"error"});
  if(!r.ok)throw Error("token exchange");
  const token=await r.json();
  if(typeof token.access_token!=="string"||token.access_token.length>16384||!Number.isFinite(token.expires_in)||token.expires_in<=0||token.expires_in>3600||String(token.token_type).toLowerCase()!=="bearer")throw Error("invalid token");
  access=token.access_token;expires=Date.now()+token.expires_in*1000;
  clearTimeout(expiryTimer);expiryTimer=setTimeout(expireIfNeeded,token.expires_in*1000+50);
  $("access").hidden=true;$("logout").hidden=false;
  try{sessionStorage.setItem(SESSION_RESTORE,"1");}catch{}
  await refresh();
  schedulePoll();
  return true;
}
function link(text,url){const a=element("a",text,"link secondary");a.href=url;return a;}
function validInventory(data){
  if(!data||data.scope!=="aws-inventory-only"||data.deploy_enabled!==false||!Array.isArray(data.environments)||data.environments.length!==2||!Number.isSafeInteger(data.instance_count)||data.instance_count<0||typeof data.captured!=="string"||!Number.isFinite(Date.parse(data.captured)))return false;
  const ids=new Set(data.environments.map(item=>item&&item.environment));
  return ids.size===2&&ids.has("production")&&ids.has("qa");
}

function renderP0(data){
  const container=$("p0");container.replaceChildren();
  const evidence=data.p0, fresh=evidence?.state==="fresh"&&Number.isFinite(Date.parse(evidence.captured))
    && Date.now()-Date.parse(evidence.captured)<=300000&&Date.now()-Date.parse(evidence.captured)>=-30000;
  container.append(element("h2","Observabilidad operativa"));
  const envCap=Date.parse(evidence?.captured||"");
  container.append(element("p",fresh?"Captura verificada: "+localDate(evidence.captured):evidence?.state==="missing"?"Sin publicar: P0 aún no se ha publicado; actualiza el colector.":Number.isFinite(envCap)?"Evidencia obsoleta (sin evidencia reciente): capturada hace "+durationAgo(evidence.captured)+" · "+localDate(evidence.captured)+". Los recursos siguientes son de la última captura y pueden estar vencidos.":"Sin evidencia reciente; actualiza el colector.","note"));
  const resources=evidence?.production?.resources||null;
  const age=Date.now()-Date.parse(resources?.captured||"");
  const resCap=Date.parse(resources?.captured||"");
  const consistent=Number.isFinite(envCap)&&Number.isFinite(resCap)&&resCap>=envCap-300000&&resCap<=envCap+30000;
  const valid=Boolean(resources)&&consistent&&Number.isFinite(age)&&age>=-30000;
  const staleResources=valid&&age>300000;
  container.append(element("h3","Recursos del host de producción"));
  const resourceGrid=element("div",null,"metrics");resourceGrid.id="host-resources";
  for(const [key,label,detail] of [["cpu_pct","CPU","Muestra de un segundo"],["memory_pct","Memoria","Memoria no disponible para nuevas cargas"],["root_disk_pct","Disco raíz","Ocupación del sistema de archivos raíz"]]){
    const v=valid?resources[key]:null;
    const ok=Number.isInteger(v)&&v>=0&&v<=100;
    resourceGrid.append(metric(label,ok?v+" %"+(staleResources?" · vencido":""):"Sin verificar",detail+(staleResources?" · muestra obsoleta":"")));
  }
  const uptime=valid?resources.uptime_seconds:null;
  const up=Number.isInteger(uptime)&&uptime>=0&&uptime<=3153600000;
  resourceGrid.append(metric("Tiempo encendido",up?Math.floor(uptime/86400)+" d "+Math.floor(uptime%86400/3600)+" h"+(staleResources?" · vencido":""):"Sin verificar","Uptime del host; no SLA"));
  container.append(resourceGrid,element("p",valid?(staleResources?"Muestra del host obsoleta (vencida): "+localDate(resources.captured)+" · capturada hace "+durationAgo(resources.captured):"Muestra del host: "+localDate(resources.captured)):"Sin muestra reciente de recursos del host. No se infiere el uso de QA.","note"));
  if(!fresh)return;
  const states={healthy:"Saludable",unhealthy:"Con incidencia",unknown:"Sin verificar"};
  const host=evidence.production||{};
  const dl=element("dl");
  for(const [name,value] of [["WordPress",states[host.wordpress]],["MariaDB",states[host.database]],["Tienda HTTPS",states[host.storefront]],["WooCommerce Store API",states[host.woo_store_api]],["Checkout montado de producción",host.commit_basis==="mounted-pointer"&&/^[a-f0-9]{40}$/.test(host.commit||"")?host.commit:"Sin verificar"]]){
    dl.append(element("dt",name),element("dd",value||"Sin verificar"));
  }
  const containerStatuses=["running","paused","restarting","exited","dead","created"];
  for(const [role,label] of [["wordpress","Contenedor WordPress"],["mariadb","Contenedor MariaDB"],["proxy","Contenedor proxy"]]){
    const c=host.containers?.[role];
    const cname=typeof c?.name==="string"&&/^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/.test(c.name)?c.name:null;
    const cstatus=containerStatuses.includes(c?.status)?c.status:null;
    dl.append(element("dt",label),element("dd",cname&&cstatus?cname+" · "+cstatus:"Sin verificar"));
  }
  dl.append(element("dt","Hostname del host"),element("dd",typeof host.hostname==="string"&&/^ip-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}$/.test(host.hostname)?host.hostname:"Sin verificar"));
  dl.append(element("dt","Nodo administrado"),element("dd",typeof host.node_id==="string"&&/^mi-[0-9a-f]{17}$/.test(host.node_id)?host.node_id:"Sin verificar"));
  container.append(dl,element("p","El checkout observado no certifica cada componente instalado; QA no se observa en esta fase.","note"));
  renderWorkflowHistory(container,evidence.workflows);

}


function validSha(sha){return typeof sha==="string"&&/^[a-f0-9]{40}$/.test(sha);}
function commitLink(sha){return link(sha.slice(0,12),"https://github.com/donardi-1997/bakata/commit/"+sha);}
function durationLabel(row){
  const start=Date.parse(row.run_started_at||""),end=Date.parse(row.updated_at||"");
  if(row.status!=="completed"||!Number.isFinite(start)||!Number.isFinite(end)||end<start)return "Sin verificar";
  const sec=Math.floor((end-start)/1000);
  return Math.floor(sec/60)+" min "+sec%60+" s";
}
function renderWorkflowHistory(container,workflows){
  container.append(element("h3","GitHub Actions · última captura"));
  const names={foundation:"Foundation checks",portal:"Portal validation",preflight:"Portal preflight"};
  const rows=Array.isArray(workflows)?workflows:[];
  const success=rows.filter(r=>r.status==="completed"&&r.conclusion==="success").length;
  const failure=rows.filter(r=>r.status==="completed"&&["failure","timed_out","startup_failure"].includes(r.conclusion)).length;
  const grid=element("div",null,"metrics");grid.id="ci-metrics";
  grid.append(metric("CI observado",rows.length?rows.length+" / 3":"Sin verificar","Workflows objetivo"),metric("Últimas ejecuciones exitosas",rows.length?success+" / "+rows.length:"Sin verificar","No acredita despliegue"),metric("Fallos observados",rows.length?String(failure):"Sin verificar","Último resultado por workflow"));
  container.append(grid);
  for(const row of rows){
    if(!Object.hasOwn(names,row.workflow)||!Number.isSafeInteger(row.run_id)||row.run_id<=0)continue;
    const item=element("div",null,"card");
    item.append(element("h4",names[row.workflow]+" · "+(row.conclusion||row.status)+" · "+String(row.head_sha||"").slice(0,7)));
    const runs=Array.isArray(row.history)&&row.history.length?row.history:[row];
    for(const run of runs){
      if(!Number.isSafeInteger(run.run_id)||run.run_id<=0)continue;
      const line=element("div",null,"actions");
      line.append(element("span","#"+run.run_id+" · "+(run.conclusion||run.status)+" · "+String(run.head_sha||"").slice(0,7)+" · "+durationLabel(run)+(run.run_attempt?" · intento "+run.run_attempt:"")));
      if(run.created_at)line.append(element("span",localDate(run.created_at),"note"));
      line.append(link("Ver ejecución","https://github.com/donardi-1997/bakata/actions/runs/"+run.run_id));item.append(line);
    }
    container.append(item);
  }
  container.append(element("p",rows.length?"Hasta cinco ejecuciones por workflow, tomadas de las últimas 50 de main. Duración aproximada entre inicio y última actualización de una ejecución completada; no es tiempo facturado.":"Sin evidencia de CI.","note"));
}
function renderRepository(container,data){
  container.append(element("h3","Repositorio y trazabilidad"));
  const e=data.p1,repo=e.repository,age=Date.now()-Date.parse(repo?.captured||"");
  const recent=Number.isFinite(age)&&age>=-30000&&age<=3600000;
  const repoMain=recent&&validSha(repo?.main?.sha)?repo.main.sha:null;
  const githubMain=data.github?.state==="available"&&validSha(data.github.main_sha)?data.github.main_sha:null;
  const main=githubMain||repoMain;
  const mainSource=githubMain?"GitHub":repoMain?"inventario P1":"sin verificar";
  const host=freshEvidence(data.p0,300000)&&data.p0.production?.commit_basis==="mounted-pointer"&&validSha(data.p0.production.commit)?data.p0.production.commit:null;
  const candidate=e.release?.decision==="review-required"&&validSha(e.release.commit)?e.release.commit:null;
  const dl=element("dl");
  for(const [label,sha] of [["Último main observado",main],["Checkout montado en producción",host],["Candidato de promoción",candidate]]){
    const dd=element("dd");dd.append(sha?commitLink(sha):element("span","Sin verificar"));
    dl.append(element("dt",label),dd);
  }
  container.append(dl,element("p",main&&host?(main===host?"main coincide con el checkout observado.":"main difiere del checkout observado; no implica que producción esté atrasada."):"No es posible comparar main y producción con evidencia vigente.","note"),element("p","Fuente de main: "+mainSource+".","note"));
  container.append(element("p","La comparación de SHA no certifica una instalación ni autoriza un despliegue.","note"));
  const pulls=recent&&Array.isArray(repo.pulls)?repo.pulls:null;
  container.append(element("h3","Pull requests abiertos · muestra"));
  if(pulls){
    container.append(element("p",pulls.length+" observados (máximo 20; no es un total del repositorio)."));
    for(const pr of pulls){
      if(!Number.isSafeInteger(pr.number)||pr.number<=0)continue;
      const line=element("div",null,"actions");
      line.append(link("#"+pr.number,"https://github.com/donardi-1997/bakata/pull/"+pr.number),element("span",(pr.draft?"Borrador":"Abierto")+" · base "+pr.base),element("span",localDate(pr.updated_at),"note"));container.append(line);
    }
  }else container.append(element("p","Sin muestra reciente de pull requests.","note"));
  container.append(link("Todos los pull requests","https://github.com/donardi-1997/bakata/pulls"));
  container.append(element("h3","Último release publicado observado"));
  const release=recent?repo.release:null;
  container.append(element("p",release?release.tag+" · "+localDate(release.published_at):"Sin release verificado; no significa que no existan releases."));
  container.append(link("Releases en GitHub","https://github.com/donardi-1997/bakata/releases"));
  container.append(element("h3","Paquete de Intelligence · inventario de main"));
  const census=recent?repo.census_artifact:null;
  const labels={listed:"Listado",missing:"Ausente",expired:"Caducado",unknown:"Sin verificar"};
  if(census?.scope==="inventory-only"&&validSha(census.sha)&&Number.isSafeInteger(census.run_id)&&census.run_id>0&&Object.hasOwn(labels,census.artifact_state)){
    const line=element("div",null,"actions");
    line.append(element("span",labels[census.artifact_state]+" · CI "+census.ci_state+" · intento "+census.attempt),commitLink(census.sha),link("Ver ejecución","https://github.com/donardi-1997/bakata/actions/runs/"+census.run_id));
    container.append(line);
  }else container.append(element("p","Sin inventario reciente del paquete de Intelligence.","note"));
  container.append(element("p","Metadatos únicamente: no certifican la integridad, autorización o instalación del paquete.","note"));
  if(recent)container.append(element("p","Captura del repositorio: "+localDate(repo.captured),"note"));
}
function backupIntegrityLabel(b){if(b?.integrity==="verified")return "Verificada (recibo remoto)";if(b?.integrity==="unknown")return "Sin verificar: el recibo del respaldo no acredita integridad";return "Sin verificar: sin salida del colector";}
function backupRestoreLabel(b){if(b?.restore==="verified-disposable")return "Verificada en ensayo desechable";if(b?.restore==="unknown")return "Sin verificar: sin ensayo de restauración acreditado";return "Sin verificar: sin salida del colector";}
function backupAvailabilityLabel(b){if(b?.availability==="listed")return "Listado (recibo remoto)";if(b?.availability==="unknown")return "Sin recibo válido en el respaldo";return "Sin verificar: sin salida del colector";}
function backupSourceCommitLabel(b){if(validSha(b?.source_commit))return b.source_commit;if(b?.verification)return "Sin commit fuente en el recibo";return "Sin verificar: sin salida del colector";}
function backupAgeLabel(value){
  const age=Date.now()-Date.parse(value||"");
  if(!Number.isFinite(age)||age<0)return "Sin verificar";
  const hours=Math.floor(age/3600000);
  return hours+" h "+Math.floor(age%3600000/60000)+" min"+(age>86400000?" · mayor de 24 h":"");
}
// BCO-12: read-only GitHub inventory. CI state never certifies an artifact.
function renderReleaseCenter(panel,data){
  const gh=data.github;
  panel.append(heading("Versiones y commits de main","release-center"));
  const ops=data.release_operations||{}, opsDispatch=ops.dispatch||null;
  const opsBox=element("section",null,"card");opsBox.id="release-operations";
  opsBox.append(element("h3","Despacho, recibo y cierre (PROD)"));
  const phaseLabels={reserved:"Reservado","send-intent":"Intención de envío registrada","command-recorded":"Comando registrado","reconciliation-required":"Reconciliación requerida","cancelled-before-send":"Cancelado antes del envío"};
  const ledgerLabels={requested:"Solicitado",validated:"Validado",blocked:"Bloqueado",dispatched:"Despachado",running:"En ejecución",verifying:"Verificando",succeeded:"Exitoso",failed:"Fallido","rolled-back":"Revertido"};
  if(opsDispatch&&Number.isSafeInteger(opsDispatch.generation)&&opsDispatch.generation>0){
    const dl=element("dl");
    dl.append(element("dt","Despacho"),element("dd","Generación "+opsDispatch.generation+" · "+(phaseLabels[opsDispatch.phase]||"Fase sin verificar")));
    const runDd=element("dd");
    if(Number.isSafeInteger(opsDispatch.run_id)&&opsDispatch.run_id>0)runDd.append(link("#"+opsDispatch.run_id+(Number.isSafeInteger(opsDispatch.run_attempt)?" · intento "+opsDispatch.run_attempt:""),"https://github.com/donardi-1997/bakata/actions/runs/"+opsDispatch.run_id));
    else runDd.textContent="Sin verificar";
    dl.append(element("dt","Ejecución"),runDd);
    dl.append(element("dt","Comando SSM"),element("dd",typeof opsDispatch.command_id==="string"&&opsDispatch.command_id?opsDispatch.command_id.slice(0,8)+"\u2026":"Sin comando registrado"));
    dl.append(element("dt","Correlación"),element("dd",typeof opsDispatch.correlation_id==="string"&&opsDispatch.correlation_id?opsDispatch.correlation_id.slice(0,12)+"\u2026":"Sin verificar"));
    if(validSha(ops.request?.sha)){const shaDd=element("dd");shaDd.append(commitLink(ops.request.sha));dl.append(element("dt","SHA solicitado"),shaDd);}
    if(ops.history)dl.append(element("dt","Admisión"),element("dd","Historial registrado · versión \u2026"+(ops.history.version_suffix||"sin verificar")));
    dl.append(element("dt","Actualizado"),element("dd",opsDispatch.updated_at?localDate(opsDispatch.updated_at):"Sin verificar"));
    opsBox.append(dl);
  }else opsBox.append(element("p","Despacho: sin verificar en este momento. No se afirma que no exista un despacho.","note"));
  const opsReceipt=ops.receipt||null;
  if(opsReceipt&&validSha(opsReceipt.sha)){
    const receiptLine=element("div",null,"actions");
    receiptLine.append(element("span","Recibo publicado · "+(ledgerLabels[opsReceipt.state]||"estado sin verificar")+" · observado "+(opsReceipt.observed_at?localDate(opsReceipt.observed_at):"sin verificar")+(opsReceipt.version_suffix?" · versión \u2026"+opsReceipt.version_suffix:"")),commitLink(opsReceipt.sha));
    opsBox.append(receiptLine);
    if(Number.isSafeInteger(opsReceipt.checks_passed)&&Number.isSafeInteger(opsReceipt.checks_total))opsBox.append(element("p","Comprobaciones del recibo: "+opsReceipt.checks_passed+" / "+opsReceipt.checks_total+" en verde. El recibo por sí solo no certifica el despliegue.","note"));
  }else opsBox.append(element("p","Recibo: sin verificar en este momento.","note"));
  const opsCloseout=ops.closeout||null;
  if(opsCloseout&&opsCloseout.outcome==="succeeded-verified")opsBox.append(element("p","Cierre registrado · generación "+(Number.isSafeInteger(opsCloseout.generation)?opsCloseout.generation:"sin verificar")+" · "+(opsCloseout.closed_at?localDate(opsCloseout.closed_at):"fecha sin verificar")+(opsCloseout.version_suffix?" · versión \u2026"+opsCloseout.version_suffix:"")+".","note"));
  else if(opsDispatch)opsBox.append(element("p","Cierre: sin verificar; el despacho permanece abierto hasta su cierre registrado.","note"));
  else opsBox.append(element("p","Cierre: sin verificar en este momento.","note"));
  const opsLedger=ops.ledger||null;
  if(opsLedger?.state==="observed"&&Number.isSafeInteger(opsLedger.entries)){
    opsBox.append(element("p","Ledger de releases: "+opsLedger.entries+" entradas registradas.","note"));
    const rollbackLine=element("div",null,"actions");
    rollbackLine.append(element("span","Último éxito verificado (PROD):"));
    rollbackLine.append(validSha(opsLedger.previous_verified)?commitLink(opsLedger.previous_verified):element("span","Sin verificar"));
    const rollbackTargetLine=element("div",null,"actions");
    rollbackTargetLine.append(element("span","Objetivo de reversión (distinto de lo instalado):"));
    rollbackTargetLine.append(validSha(opsLedger.rollback_target)?commitLink(opsLedger.rollback_target):element("span","Sin verificar"));
    opsBox.append(rollbackLine,rollbackTargetLine);
    for(const entry of Array.isArray(opsLedger.latest)?opsLedger.latest:[]){
      if(!validSha(entry?.sha))continue;
      const entryLine=element("div",null,"actions");
      entryLine.append(element("span",(entry.target==="production"?"PROD":"TEST")+" · "+(ledgerLabels[entry.state]||"estado sin verificar")+" · "+(entry.verified===true?"verificado":"sin verificar")),commitLink(entry.sha),element("span",entry.created?localDate(entry.created):"Sin verificar","note"));
      if(validSha(entry.rollback_of)){const rollbackFrom=element("span","reversión de");entryLine.append(rollbackFrom,commitLink(entry.rollback_of));}
      if(Number.isSafeInteger(entry.run_id)&&entry.run_id>0)entryLine.append(link("Ver ejecución #"+entry.run_id+(Number.isSafeInteger(entry.run_attempt)?" · intento "+entry.run_attempt:""),"https://github.com/donardi-1997/bakata/actions/runs/"+entry.run_id));
      opsBox.append(entryLine);
    }
  }else opsBox.append(element("p","Ledger de releases: sin verificar todavía (no disponible aún); este estado no prueba ausencia de despachos.","note"));
  opsBox.append(element("p","La correlación del despacho se recalcula desde idénticas referencias fijadas (misma fórmula que el CID de la solicitud); el run_id del latch enlazado es el ancla de la ejecución.","note"));
  panel.append(opsBox);
  if(!gh||gh.state!=="available"){
    panel.append(element("p","Inventario GitHub no disponible en este momento; se reintenta en la próxima actualización. No se infiere el estado de los commits ni de los ambientes.","note"));
    const hostCommit=freshEvidence(data.p0,300000)&&data.p0?.production?.commit_basis==="mounted-pointer"&&validSha(data.p0?.production?.commit)?data.p0.production.commit:null;
    if(hostCommit){const hostLine=element("div",null,"actions");hostLine.append(element("span","Release instalado en host (según P0):"),commitLink(hostCommit));panel.append(hostLine);}
    return;
  }
  const ciStates={success:"CI exitoso",succeeded:"CI exitoso",failed:"CI fallido",running:"CI en ejecución",queued:"CI en cola",none:"Sin CI",unknown:"CI sin verificar"};
  const artifactStates={listed:"Artefacto listado",missing:"Artefacto ausente",expired:"Artefacto caducado",unknown:"Artefacto sin verificar"};
  const deployed=gh.deployed||{}, targets=gh.targets||{}, installed=gh.installed||{}, delta=gh.release_delta||{};
  const p0Fresh=freshEvidence(data.p0,300000);
  const grid=element("div",null,"grid");grid.id="release-environments";
  for(const id of ["production","qa"]){
    const target=targets[id]||{}, row=deployed[id]||{}, live=installed[id]||{}, diff=delta[id]||{};
    const card=element("article",null,"card");card.dataset.releaseTarget=id;
    const activation={active:"activa",paused:"pausada","blocked":"bloqueada","not-configured":"no configurada","not-provisioned":"no aprovisionado"}[target.activation]||"sin verificar";
    card.append(element("h3",id==="production"?"Producción (PROD)":"Pruebas (TEST)"),
      element("p","Activación: "+activation+(target.workflow?" · workflow "+target.workflow:" · sin workflow de despliegue"),"note"));
    const dl=element("dl");
    dl.append(element("dt","Registro GitHub observado"),element("dd",validSha(row.sha)?row.sha.slice(0,12):"Sin verificar"));
    dl.append(element("dt","Estado del registro"),element("dd",row.state||"sin verificar"));
    dl.append(element("dt","Registrada"),element("dd",row.created_at?localDate(row.created_at):"Sin verificar"));
    const liveSha=id==="production"&&!p0Fresh?null:(validSha(live.sha)?live.sha:null);
    dl.append(element("dt","Release instalado en host"),element("dd",liveSha?liveSha.slice(0,12)+" ("+live.state+")":live.state==="not-provisioned"?"No aprovisionado":live.state==="stale"||(id==="production"&&!p0Fresh&&validSha(live.sha))?"Evidencia vencida":"Sin verificar"));
    if(liveSha)dl.append(element("dt","Observado en host"),element("dd",live.observed_at?localDate(live.observed_at):"Sin verificar"));
    const shortSha=value=>validSha(value)?value.slice(0,12):"sin verificar";
    let diffText="Sin verificar";
    if(id!=="production"||p0Fresh)diffText=diff.relation==="same"?"Igual a main":diff.relation==="different"?"Difiere · instalado "+shortSha(diff.installed_sha)+" · main "+shortSha(validSha(gh.main_sha)?gh.main_sha:diff.main_sha)+(Number.isInteger(diff.ahead_by)?(" · "+diff.ahead_by+" pendientes, "+(Number.isInteger(diff.behind_by)?diff.behind_by+" no en main":"conteo no disponible")):" · conteo no disponible ("+({"compare-unavailable":"comparación no disponible","installed-sha-unverified":"SHA instalado sin verificar","main-head-unavailable":"main sin verificar"}[diff.reason]||"motivo sin verificar")+")"):"Sin verificar";
    dl.append(element("dt","Diferencia con main"),element("dd",diffText));
    card.append(dl);grid.append(card);
  }
  panel.append(grid);
  const prodInstalled=p0Fresh&&validSha(installed.production?.sha)?installed.production.sha:null;
  const installedInPage=Array.isArray(gh.commits)&&gh.commits.some(x=>x&&x.sha===prodInstalled);
  const prodDelta=delta.production||{};
  const pendingBox=element("section",null,"card");pendingBox.id="pending-releases";
  pendingBox.append(element("h3","Pendientes de desplegar"));
  if(validSha(gh.main_sha))pendingBox.append(element("p","Main según GitHub: "+gh.main_sha.slice(0,12)+".","note"));
  if(!prodInstalled){
    pendingBox.append(element("p","Release instalado sin verificar; pendientes sin verificar.","note"));
  }else if(prodDelta.relation==="same"){
    pendingBox.append(element("p","Instalado coincide con main; sin pendientes.","note"));
  }else{
    if(Number.isInteger(prodDelta.ahead_by))pendingBox.append(element("p",prodDelta.ahead_by+" pendientes según comparación con main (esta página puede mostrar un subconjunto).","note"));
    else pendingBox.append(element("p","Conteo de pendientes no disponible: "+({"compare-unavailable":"comparación no disponible","installed-sha-unverified":"SHA instalado sin verificar","main-head-unavailable":"main sin verificar"}[prodDelta.reason]||"motivo sin verificar")+". No se muestra un número.","note"));
    let pending=null;
    const pageRows=Array.isArray(gh.commits)?gh.commits:[];
    if(installedInPage){const idx=pageRows.findIndex(x=>x&&x.sha===prodInstalled);pending=idx>0?pageRows.slice(0,idx):[];}
    else if(prodDelta.relation==="different"&&prodDelta.behind_by===0)pending=pageRows;
    if(pending===null){
      pendingBox.append(element("p","Instalado no está en esta página y la lista no puede acotarse; no se infiere un conteo.","note"));
    }else if(!pending.length){
      pendingBox.append(element("p","Sin pendientes en esta página.","note"));
    }else{
      for(const c of pending){
        if(!c||!validSha(c.sha))continue;
        const line=element("div",null,"actions");
        line.append(commitLink(c.sha),element("span",c.message||"Sin mensaje"),element("span",ciStates[c.ci?.state]||"CI sin verificar","note"),element("span",artifactStates[c.artifact]||"Artefacto sin verificar","note"));
        pendingBox.append(line);
      }
      if(!pendingBox.querySelector("a"))pendingBox.append(element("p","Sin pendientes en esta página.","note"));
    }
  }
  panel.append(pendingBox);
  const list=element("div",null,"commit-list");list.id="release-commits";
  let installedSeen=false;
  for(const c of Array.isArray(gh.commits)?gh.commits:[]){
    if(!c||!validSha(c.sha))continue;
    const row=element("article",null,"commit");
    const top=element("div",null,"toolbar");
    top.append(commitLink(c.sha),element("span",ciStates[c.ci?.state]||"CI sin verificar","note"));
    row.append(top,element("p",c.message||"Sin mensaje"));
    const meta=[c.author||"Autor sin verificar",c.date?localDate(c.date):"Fecha sin verificar"];
    meta.push(Array.isArray(c.deployed_to)&&c.deployed_to.length?"Desplegado en: "+c.deployed_to.map(t=>t==="production"?"PROD":"TEST").join(", "):"Sin despliegue observado");
    meta.push(Array.isArray(c.installed_to)&&c.installed_to.length?"Instalado en host: "+c.installed_to.map(t=>t==="production"?"PROD":"TEST").join(", "):"Sin release instalado observado");
    meta.push(artifactStates[c.artifact]||"Artefacto sin verificar");
    if(prodInstalled){
      if(c.sha===prodInstalled)meta.push("Instalado en host");
      else if(installedSeen)meta.push("Anterior a lo instalado");
      else if(installedInPage||(prodDelta.relation==="different"&&prodDelta.behind_by===0))meta.push("Disponible \u00b7 posterior a lo instalado");
      else meta.push("En main \u00b7 no instalado");
    }
    meta.push(c.full_ci_verified===true?"Full CI verificado":"Full CI no verificado en esta vista");
    if(c.sha===prodInstalled)installedSeen=true;
    row.append(element("p",meta.join(" · "),"note"));
    list.append(row);
  }
  panel.append(list.childElementCount?list:element("p","Sin commits en esta página.","note"));
  const actions=element("div",null,"actions");
  if(Number.isSafeInteger(gh.page)&&gh.page>1){
    const back=element("button","Volver a los más recientes","secondary");back.type="button";
    back.addEventListener("click",()=>{if(!access||Date.now()>=expires){expireIfNeeded();return;}releasePage=1;back.disabled=true;back.textContent="Consultando inventario…";refresh();});
    actions.append(back);
  }
  if(Number.isSafeInteger(gh.next_page_estimate)&&gh.next_page_estimate>1){
    const more=element("button","Ver commits anteriores","secondary");more.type="button";
    more.addEventListener("click",()=>{if(!access||Date.now()>=expires){expireIfNeeded();return;}releasePage=gh.next_page_estimate;more.disabled=true;more.textContent="Consultando inventario…";refresh();});
    actions.append(more);
  }
  if(actions.childElementCount)panel.append(actions);
  panel.append(element("p","Inventario de solo lectura con caché de diez minutos. El estado de CI no certifica el artefacto y ningún botón autoriza una instalación.","note"));
  const auth={app:"GitHub: autenticación temporal de la App verificada.",public:"GitHub: acceso público sin credencial (solo lectura anónima).",failed:"GitHub: falló la autenticación de la App ("+(typeof gh.auth_error==="string"&&/^[a-z0-9-]{3,40}$/.test(gh.auth_error)?gh.auth_error:"sin código")+"); no se muestran datos públicos como autenticados."}[gh.auth];
  panel.append(element("p",auth||"GitHub: modo de acceso sin verificar.","note"));
}
// BCO-08: request intake only. Both server flags must be explicit.
// A UI flag is not an authorization boundary; API Gateway and the handler
// must independently verify the operator token and exact owner.
const REQUEST_PINS=["sha","target","ci_run","ci_attempt","publisher_run","publisher_attempt","artifact_id","github_digest"];
const REQUEST_CONFIRMATION="AUTORIZO DESPLEGAR EN PRODUCCION";
function requestsAvailable(data){
  return config?.releaseRequests===true&&data?.release_requests?.state==="enabled"
    &&data.release_requests.execution_enabled===false&&data.deploy_enabled===false
    &&data.github?.auth==="app";
}
function validRequestPins(p){
  return p&&validSha(p.sha)&&p.target==="production"
    &&REQUEST_PINS.slice(2,7).every(k=>Number.isSafeInteger(p[k])&&p[k]>0)
    &&typeof p.github_digest==="string"&&/^sha256:[a-f0-9]{64}$/.test(p.github_digest);
}
function samePins(a,b){return validRequestPins(a)&&validRequestPins(b)&&REQUEST_PINS.every(k=>a[k]===b[k]);}
function pickPins(chosen,ci,pinned){
  if(!chosen||ci?.status!=="completed"||ci.conclusion!=="success"||!pinned)return null;
  const p={sha:chosen,target:"production",ci_run:ci.run_id,ci_attempt:ci.run_attempt,
    publisher_run:pinned.run_id,publisher_attempt:pinned.attempt,artifact_id:pinned.artifact_id,github_digest:pinned.github_digest};
  return validRequestPins(p)?p:null;
}
async function requestCorrelation(p){
  // Keys sorted identically to Python correlation_id; ASCII and safe integers only.
  const raw=JSON.stringify({artifact_id:p.artifact_id,ci_attempt:p.ci_attempt,ci_run:p.ci_run,sha:p.sha,target:p.target});
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(raw))),v=>v.toString(16).padStart(2,"0")).join("");
}
function validReservation(row,cid,pins){
  return validRequestPins(row)&&row.schema==="bakata-control-request-reservation-v1"
    &&row.correlation_id===cid&&(!pins||samePins(row,pins))
    &&row.state==="blocked"&&row.reason==="execution-not-enabled"
    &&row.deployment_authorized===false&&row.deployment_performed===false
    &&typeof row.created==="string"&&Number.isFinite(Date.parse(row.created));
}
async function requestFetch(path,method,body,token){
  const headers={Authorization:"Bearer "+token};
  const options={method,headers,credentials:"omit",cache:"no-store",redirect:"error"};
  if(body!==undefined){headers["Content-Type"]="application/json";options.body=JSON.stringify(body);}
  const r=await fetch(path,options);
  if(!r.ok){
    let error=null;
    try{const raw=await r.text();if(raw.length<=8192)error=JSON.parse(raw)?.error;}catch{}
    return {status:r.status,row:null,error:typeof error==="string"?error:null};
  }
  const raw=await r.text();
  if(raw.length>8192)throw Error("response too large");
  return {status:r.status,row:JSON.parse(raw)};
}
function validEligibility(value){
  return value&&typeof value.eligible==="boolean"&&Array.isArray(value.reasons)
    &&value.reasons.length<=10&&value.reasons.every(r=>typeof r==="string"&&/^[a-z0-9-]{1,64}$/.test(r));
}
function eligibilityReasonLabel(code){
  // Fixed Spanish copy only: backend codes are mapped, never rendered raw.
  const labels={
    "invalid-sha":"SHA inválido.",
    "unsupported-target":"Destino no soportado.",
    "not-on-main":"El SHA no pertenece a main.",
    "target-not-provisioned":"El destino no está aprovisionado.",
    "environment-paused":"El entorno está pausado.",
    "operator-approval-required":"Requiere aprobación del operador; la ejecución permanece bloqueada.",
    "deploy-adapter-not-configured":"Adaptador de despliegue no configurado.",
    "already-deployed":"Este SHA ya figura como desplegado en producción.",
    "eligibility-unverified":"Elegibilidad sin verificar.",
    "full-ci-none":"Full CI sin verificar: sin ejecuciones para el SHA exacto.",
    "full-ci-failed":"Full CI sin verificar: la ejecución más reciente falló.",
    "full-ci-incomplete":"Full CI incompleto para el SHA exacto.",
    "full-ci-unknown":"Full CI sin verificar: estado desconocido.",
    "full-ci-queued":"Full CI sin verificar: ejecución en cola.",
    "full-ci-running":"Full CI sin verificar: ejecución en curso.",
    "full-ci-succeeded":"Full CI sin verificar.",
    "artifact-missing":"Artefacto BPR ausente para el SHA exacto.",
    "artifact-expired":"Artefacto BPR caducado para el SHA exacto.",
    "artifact-unknown":"Artefacto BPR sin verificar para el SHA exacto."
  };
  if(Object.hasOwn(labels,code))return labels[code];
  if(code.startsWith("full-ci-"))return "Full CI sin verificar para el SHA exacto.";
  if(code.startsWith("artifact-"))return "Artefacto BPR sin verificar para el SHA exacto.";
  return "Motivo de elegibilidad sin especificar.";
}
function prepareFailure(status,error){
  // Fixed messages only: never display arbitrary backend error strings.
  const messages={
    "not-on-main":"El SHA ya no pertenece a main.",
    "full-ci-not-verified":"No se pudo verificar el Full CI exacto.",
    "artifact-not-listed":"El artefacto BPR no está disponible.",
    "release-pin-unavailable":"Las referencias del paquete no pudieron verificarse.",
    "request_storage_unverified":"No se pudieron verificar las protecciones del almacenamiento.",
    "github_auth_unavailable":"No se pudo autenticar la App de GitHub.",
    "request_unavailable":"El servicio de solicitudes no está disponible.",
    "invalid_request":"El backend rechazó la preparación.",
    "release-pin-changed":"Las referencias cambiaron; vuelve a revalidar la solicitud.",
    "already-deployed":"Este SHA ya figura como desplegado en producción.",
    "operator-approval-required":"Se requiere aprobación del operador; la ejecución permanece bloqueada."
  };
  if(status===401||status===403)return "Acceso a solicitudes denegado. Renueva la sesión.";
  return Object.hasOwn(messages,error)?messages[error]+" (HTTP "+status+").":"No se pudo preparar la solicitud (HTTP "+status+").";
}
function redrawRequests(){if(evidence&&access&&Date.now()<expires)renderReleases(evidence);}
async function releaseRequestAction(action,selection,confirmation){
  const state=requestState,token=access;
  if(state.busy||!token||Date.now()>=expires||!requestsAvailable(evidence))return;
  if(action==="prepare"&&(!validRequestPins(selection)||state.uncertain))return;
  if(action==="create"&&(!samePins(selection,state.pins)||confirmation!==REQUEST_CONFIRMATION||state.uncertain||state.cid))return;
  if(action==="read"&&!/^[a-f0-9]{64}$/.test(state.cid||""))return;
  const alive=()=>requestState===state&&access===token&&Date.now()<expires;
  state.busy=true;state.confirmation="";state.message="Consultando…";redrawRequests();
  try{
    if(action==="prepare"){
      state.pins=null;state.eligibility=null;state.cid=null;state.row=null;
      const {status,row,error}=await requestFetch("/api/releases/prepare","POST",{sha:selection.sha,target:"production"},token);
      if(!alive())return;
      if(status!==200){state.message=prepareFailure(status,error);return;}
      if(!samePins(row,selection)||row.deployment_authorized!==false
          ||row.artifact_bytes_verified!==false||row.execution_enabled!==false
          ||!validEligibility(row.eligibility)){
        state.message="Preparación no verificada o referencias cambiaron. Actualiza el inventario.";return;
      }
      state.pins=Object.fromEntries(REQUEST_PINS.map(k=>[k,row[k]]));
      state.eligibility={eligible:row.eligibility.eligible,reasons:[...row.eligibility.reasons]};
      state.message="Referencias revalidadas. Falta confirmar la solicitud; no autoriza instalación.";
    }else if(action==="create"){
      const pins=state.pins,cid=await requestCorrelation(pins);
      if(!alive()||!requestsAvailable(evidence))return;
      state.cid=cid;state.uncertain=true;state.row=null;
      const {status,row}=await requestFetch("/api/releases/requests","POST",{...pins,authorization:confirmation},token);
      if(!alive())return;
      if([200,201].includes(status)&&validReservation(row,cid,pins)){
        state.row=row;state.uncertain=false;
        state.message="Solicitud registrada · ejecución bloqueada.";
      }else{
        state.message="Registro sin confirmar. Consulta el identificador antes de repetir.";
      }
    }else{
      const cid=state.cid;
      const {status,row}=await requestFetch("/api/releases/requests/"+cid,"GET",undefined,token);
      if(!alive())return;
      if(status===200&&validReservation(row,cid,state.pins)){
        state.row=row;state.uncertain=false;state.message="Solicitud consultada · ejecución bloqueada.";
      }else{
        state.row=null;state.uncertain=true;state.message="Registro no verificable. No se repetirá el envío automáticamente.";
      }
    }
  }catch{
    if(alive()){state.message=action==="create"||action==="read"?"Resultado incierto. Consulta el identificador; no se reenvía automáticamente.":"No se pudo preparar la solicitud.";}
  }finally{if(alive()){state.busy=false;redrawRequests();}}
}
function renderRequestIntake(panel,data,selection){
  const box=element("section",null,"card request-intake");box.id="release-request-intake";
  box.append(element("h3","Solicitud de producción"));
  if(!requestsAvailable(data)){
    box.append(element("p","API de solicitudes aún no habilitada. Continúa con la preparación manual; no se enviarán solicitudes desde esta vista.","note"));
    panel.append(box);return;
  }
  const state=requestState;
  const ready=samePins(selection,state.pins)&&!state.cid&&!state.uncertain&&!state.busy;
  const prepare=element("button","Revalidar solicitud","secondary");prepare.type="button";
  prepare.disabled=!selection||state.busy||state.uncertain;
  prepare.addEventListener("click",()=>void releaseRequestAction("prepare",selection));
  const detail=element("dl");
  detail.append(element("dt","SHA seleccionado"),element("dd",selection?.sha||"Sin selección"),
    element("dt","Artefacto"),element("dd",selection?String(selection.artifact_id):"Sin verificar"),
    element("dt","Autorización de ejecución"),element("dd","NO-GO"));
  box.append(detail,prepare);
  if(validEligibility(state.eligibility)&&samePins(selection,state.pins)){
    const reasons=state.eligibility.reasons.map(eligibilityReasonLabel).join(" ");
    box.append(element("p",state.eligibility.eligible?"Elegible según la revalidación; sin autorización de ejecución.":"Elegibilidad en la revalidación: "+reasons,"note"));
  }
  if(ready){
    const label=element("label","Confirmación de solicitud");label.htmlFor="release-confirmation";
    const input=element("input");input.id="release-confirmation";input.type="text";input.autocomplete="off";input.maxLength=64;
    input.value=state.confirmation;
    const create=element("button","Registrar solicitud (sin desplegar)");create.type="button";
    create.disabled=input.value!==REQUEST_CONFIRMATION;
    input.addEventListener("input",()=>{state.confirmation=input.value;create.disabled=input.value!==REQUEST_CONFIRMATION;});
    create.addEventListener("click",()=>void releaseRequestAction("create",selection,input.value));
    box.append(element("p","Escribe exactamente: "+REQUEST_CONFIRMATION,"note"),label,input,create);
  }
  const cidLabel=element("label","Identificador de solicitud");cidLabel.htmlFor="release-cid-query";
  const cidInput=element("input");cidInput.id="release-cid-query";cidInput.type="text";cidInput.autocomplete="off";cidInput.maxLength=64;cidInput.spellcheck=false;
  cidInput.value=typeof state.cidQuery==="string"&&state.cidQuery?state.cidQuery:(state.cid||"");
  const cidButton=element("button","Consultar","secondary");cidButton.type="button";
  const cidError=element("p","","note");cidError.id="release-cid-error";cidError.setAttribute("aria-live","polite");cidError.hidden=true;
  const cidValid=value=>/^[a-f0-9]{64}$/.test(value||"");
  const syncCidFeedback=()=>{
    const invalid=cidInput.value.length>0&&!cidValid(cidInput.value);
    cidError.textContent=invalid?"El identificador debe tener 64 caracteres hexadecimales en minúsculas.":"";
    cidError.hidden=!invalid;
    cidInput.setAttribute("aria-describedby","release-cid-error");
    cidInput.setAttribute("aria-invalid",String(invalid));
    cidButton.disabled=state.busy||!cidValid(cidInput.value);
  };
  syncCidFeedback();
  cidInput.addEventListener("input",()=>{state.cidQuery=cidInput.value;syncCidFeedback();});
  cidButton.addEventListener("click",()=>{
    if(!cidValid(state.cidQuery||cidInput.value))return;
    state.cid=state.cidQuery||cidInput.value;
    void releaseRequestAction("read",null);
  });
  box.append(element("p","Consulta una solicitud existente tras recargar la página (64 caracteres hexadecimales en minúsculas); no crea una solicitud nueva.","note"),cidLabel,cidInput,cidError,cidButton);
  if(state.cid){
    box.append(element("p","Identificador de solicitud: "+state.cid,"note"));
    const check=element("button","Consultar solicitud","secondary");check.type="button";check.disabled=state.busy;
    check.addEventListener("click",()=>void releaseRequestAction("read",null));box.append(check);
    if(state.row)box.append(element("p","SHA registrado: "+state.row.sha+" · estado: bloqueada · "+localDate(state.row.created),"note"));
    box.append(element("p","El CID de la solicitud y la correlación del workflow se recalculan desde idénticas referencias fijadas (misma fórmula); el run_id del latch de despacho es el ancla de la ejecución.","note"));
  }
  const reservedPins=state.row&&validReservation(state.row,state.cid,state.pins)?state.row:(samePins(selection,state.pins)?state.pins:null);
  if(reservedPins){
    const execLabel=element("label","Ejecución manual en GitHub (copiar comando)");execLabel.htmlFor="execute-production";
    const execCommand=element("textarea");execCommand.id="execute-production";execCommand.readOnly=true;execCommand.rows=4;
    execCommand.value="gh workflow run ops-deploy.yml --repo donardi-1997/bakata --ref main -f source="+reservedPins.sha+" -f target="+reservedPins.target+" -f publisher_run="+reservedPins.publisher_run+" -f publisher_attempt="+reservedPins.publisher_attempt+" -f expected_artifact_id="+reservedPins.artifact_id+" -f expected_github_digest="+reservedPins.github_digest;
    box.append(execLabel,execCommand,element("p","Requiere aprobación del entorno production y doble opt-in (dispatch=true y BCO_DISPATCH_ENABLED=true). Control no ejecuta nada; el comando omite deliberadamente la frase de autorización y owner_sub, que el operador aporta directamente en GitHub.","note"));
  }
  const message=element("p",state.message||"El registro no ejecuta un despliegue.","note");
  message.id="release-request-message";message.setAttribute("aria-live","polite");box.append(message);
  box.append(element("p","Backup, instalación, smoke y rollback siguen pendientes de evidencia del ejecutor.","note"));
  panel.append(box);
}

// BCO-09a: observation only. Each environment is an independent destination.
function renderReleases(data){
  const panel=$("releases");panel.replaceChildren();
  panel.append(element("h2","Centro de despliegues"),element("p","Producción (PROD) y QA (TEST) son destinos independientes. El modelo objetivo no exige pasar primero por QA.","note"));
  renderReleaseCenter(panel,data);
  const repo=freshEvidence(data.p1,3600000)?data.p1.repository:null;
  const repoAge=Date.now()-Date.parse(repo?.captured||"");
  const repoMain=Number.isFinite(repoAge)&&repoAge>=-30000&&repoAge<=3600000&&validSha(repo?.main?.sha)?repo.main.sha:null;
  const githubMain=data.github?.state==="available"&&validSha(data.github.main_sha)?data.github.main_sha:null;
  const main=githubMain||repoMain;
  const mainSource=githubMain?"GitHub":repoMain?"inventario P1":"sin verificar";
  const p0=freshEvidence(data.p0,300000)?data.p0:null;
  const prod=p0?.production;
  const host=prod&&prod.commit_basis==="mounted-pointer"&&validSha(prod.commit)?prod.commit:null;
  const ci=Array.isArray(p0?.workflows)?p0.workflows.find(r=>r.workflow==="foundation"):null;
  // Bounded observed history, not a complete main ancestry or eligibility check.
  const observedRuns=Array.isArray(ci?.history)?[ci,...ci.history]:ci?[ci]:[];
  const candidates=new Map();
  if(main)candidates.set(main,null);
  if(main){
    for(const run of observedRuns){
      if(run?.workflow!=="foundation"||!validSha(run.head_sha)||!["push","workflow_dispatch"].includes(run.event)
          ||!Number.isSafeInteger(run.run_id)||run.run_id<=0||!Number.isSafeInteger(run.run_attempt)||run.run_attempt<=0)continue;
      const existing=candidates.get(run.head_sha);
      if(!existing||run.run_id>existing.run_id||(run.run_id===existing.run_id&&run.run_attempt>existing.run_attempt))
        candidates.set(run.head_sha,run);
    }
  }
  if(selectedRelease===null)selectedRelease=main||"";
  if(!candidates.has(selectedRelease))selectedRelease="";
  const chosen=selectedRelease||null, selected=chosen?candidates.get(chosen):null;
  const summary=element("div",null,"metric");summary.append(element("div","Último main observado","label"));
  summary.append(main?commitLink(main):element("strong","Sin verificar"));
  summary.append(element("p","Fuente de main: "+mainSource+".","note"));
  const exact=main?candidates.get(main):null;
  summary.append(element("p",exact?"CI inventario exacto observado: "+(exact.status==="completed"?(exact.conclusion||"sin conclusión"):exact.status):"CI inventario exacto de main: sin verificar","note"));
  if(exact)summary.append(link("Consultar CI","https://github.com/donardi-1997/bakata/actions/runs/"+exact.run_id));
  summary.append(element("p","El resultado de CI no certifica el artefacto ni autoriza una instalación.","note"));
  const label=element("label","Versión candidata");label.htmlFor="release-version";
  const picker=element("select");picker.id="release-version";picker.disabled=candidates.size===0;
  const placeholder=element("option","Selecciona un SHA observado");placeholder.value="";picker.append(placeholder);
  for(const [sha,run] of candidates){
    const state=run?(run.status==="completed"?(run.conclusion||"sin conclusión"):run.status):"sin verificar";
    const option=element("option",sha.slice(0,12)+(sha===main?" · main actual":" · historial")+" · CI inventario: "+state);
    option.value=sha;picker.append(option);
  }
  picker.value=selectedRelease;
  picker.addEventListener("change",()=>{
    if(!access||Date.now()>=expires){expireIfNeeded();return;}
    selectedRelease=candidates.has(picker.value)?picker.value:"";selectedArtifact=null;requestState.confirmation="";
    renderReleases(data);
    $("release-version").focus();
  });
  summary.append(label,picker,element("p","Muestra acotada de ejecuciones observadas de main. La conclusión «CI inventario» del selector no certifica el Full CI estricto: este se verifica solo al pulsar «Revalidar solicitud», con ancestry y CI exacto del SHA en el preparador autenticado.","note"));
  let pinned=null;
  if(chosen){
    summary.append(element("p","SHA seleccionado: "+chosen,"note"));
    if(selected&&selected!==exact)summary.append(link("CI de la versión seleccionada","https://github.com/donardi-1997/bakata/actions/runs/"+selected.run_id));
    const store=Array.isArray(repo?.store_artifacts)?repo.store_artifacts.filter(r=>r?.scope==="inventory-only"&&r.sha===chosen&&Number.isSafeInteger(r.run_id)&&r.run_id>0&&Number.isSafeInteger(r.attempt)&&r.attempt>0):[];
    const states={listed:"Listado",missing:"Ausente",expired:"Caducado",unknown:"Sin verificar"};
    const selectable=new Map();
    if(store.length){
      for(const r of store){
        const expiry=Date.parse(r.expires_at);
        const state=r.artifact_state==="listed"?(!Number.isFinite(expiry)?"unknown":expiry<=Date.now()?"expired":"listed"):r.artifact_state;
        summary.append(element("p","Artefacto tienda (BPR): "+(states[state]||"Sin verificar")+" · publisher "+r.publisher_state+" · intento "+r.attempt,"note"),
          link("Ejecución BPR #"+r.run_id,"https://github.com/donardi-1997/bakata/actions/runs/"+r.run_id));
        if(state==="listed"&&Number.isSafeInteger(r.artifact_id)&&r.artifact_id>0&&/^sha256:[a-f0-9]{64}$/.test(r.github_digest||"")){
          if(r.publisher_state==="success"&&selected?.status==="completed"&&selected.conclusion==="success"){
            const key=[chosen,r.run_id,r.attempt,r.artifact_id,r.github_digest].join(":");
            selectable.set(key,r);
          }
          summary.append(element("p","ID "+r.artifact_id+" · SHA-256 contenedor GitHub: "+r.github_digest+" · vence "+localDate(r.expires_at),"note"));
        }
      }
    }else summary.append(element("p","Artefacto tienda (BPR): sin inventario para el SHA seleccionado; no implica ausencia.","note"));
    summary.append(element("p","Inventario únicamente: no verifica bytes internos, procedencia ni autorización de instalación.","note"),
      link("Consultar empaquetado BPR","https://github.com/donardi-1997/bakata/actions/workflows/bpr-release-artifact.yml"));
    if(selectedArtifact===null&&selectable.size===1)selectedArtifact=selectable.keys().next().value;
    if(!selectable.has(selectedArtifact))selectedArtifact="";
    pinned=selectable.get(selectedArtifact)||null;
    if(selectable.size){
      const artifactLabel=element("label","Paquete BPR para preparar");artifactLabel.htmlFor="release-artifact";
      const artifactPicker=element("select");artifactPicker.id="release-artifact";
      const blank=element("option","Selecciona el paquete exacto");blank.value="";artifactPicker.append(blank);
      for(const [key,r] of selectable){
        const option=element("option","Run #"+r.run_id+" · intento "+r.attempt+" · artefacto "+r.artifact_id);
        option.value=key;artifactPicker.append(option);
      }
      artifactPicker.value=selectedArtifact;
      artifactPicker.addEventListener("change",()=>{
        if(!access||Date.now()>=expires){expireIfNeeded();return;}
        selectedArtifact=selectable.has(artifactPicker.value)?artifactPicker.value:"";requestState.confirmation="";
        renderReleases(data);$("release-artifact")?.focus();
      });
      summary.append(artifactLabel,artifactPicker);
    }
    const census=repo?.census_artifact;
    const labels={listed:"Listado",missing:"Ausente",expired:"Caducado",unknown:"Sin verificar"};
    if(census?.scope==="inventory-only"&&census.sha===chosen&&Object.hasOwn(labels,census.artifact_state)
        &&Number.isSafeInteger(census.run_id)&&census.run_id>0){
      summary.append(element("p","Intelligence census: "+labels[census.artifact_state]+" · inventario, no verificación de bytes","note"),
        link("Ejecución del censo","https://github.com/donardi-1997/bakata/actions/runs/"+census.run_id));
    }else summary.append(element("p","Intelligence census: sin inventario para el SHA seleccionado.","note"));
  }
  if(!chosen)selectedArtifact=null;
  panel.append(summary);
  renderRequestIntake(panel,data,pickPins(chosen,selected,pinned));
  const destinations=element("div",null,"grid");
  for(const [id,name,observed,policy] of [["production","Producción",host,"Destino independiente · ejecución aún no habilitada."],["qa","TEST",null,"No aprovisionado: sin instancia Lightsail ni nodo SSM. No se habilita despliegue."]]){
    const card=element("article",null,"card");card.dataset.target=id;
    card.append(element("h3",name),element("p",policy,"note"));
    const dl=element("dl");const dd=element("dd");
    dd.append(observed?commitLink(observed):element("span","Sin verificar"));
    dl.append(element("dt","Checkout observado"),dd);
    const candidate=element("dd");candidate.append(chosen?commitLink(chosen):element("span","Sin verificar"));
    dl.append(element("dt","Candidato seleccionado"),candidate);
    dl.append(element("dt","Comparación"),element("dd",chosen&&observed?(chosen===observed?"SHA coincidente":"SHA distinto; no certifica instalación"):"Sin evidencia suficiente"));
    dl.append(element("dt","Autorización"),element("dd","NO-GO · adaptador y gates pendientes"));
    card.append(dl);
    if(pinned && id==="production"){
      const commandLabel=element("label","Preparar plan para "+name+" (manual)");commandLabel.htmlFor="prepare-"+id;
      const command=element("textarea");command.id="prepare-"+id;command.readOnly=true;command.rows=4;
      command.value="gh workflow run ops-release-plan.yml --repo donardi-1997/bakata --ref main -f source="+chosen+
        " -f target="+id+" -f component=store -f publisher_run="+pinned.run_id+" -f publisher_attempt="+pinned.attempt+
        " -f expected_artifact_id="+pinned.artifact_id+" -f expected_github_digest="+pinned.github_digest;
      card.append(commandLabel,command,element("p","Solo prepara y revalida el paquete en GitHub Actions. No despliega. El comando requiere sesión GitHub autorizada.","note"));
    }
    if(id==="production"){
      const actions=element("div",null,"actions");
      for(const label of ["Desplegar a "+name,"Rollback "+name]){
        const button=element("button",label,"secondary");button.type="button";button.disabled=true;actions.append(button);
      }
      card.append(actions);
    }
    destinations.append(card);
  }
  panel.append(destinations,element("p","No existe un tercer destino Dev seleccionable; no se reutiliza la ruta Dev histórica.","note"),element("p","Preparación pendiente: procedencia del artefacto, destino, backup/restore, lock, aprobación y smoke/rollback.","note"));
}

function renderBackup(container,b,envelopeStale){
  container.append(element("h3","Respaldos de producción"));
  if(!b){container.append(element("p","Sin inventario de respaldos verificado.","note"));return;}
  if(b.state==="missing"){
    const dl=element("dl");
    for(const [label,value] of [["Conjuntos encontrados",0],["Estado","Sin copias encontradas"],["Última copia completa","Sin copias encontradas"],["Fuente",b.source?b.source.bucket+(b.source.prefix?"/"+b.source.prefix:""):"Sin declarar"],["Disponibilidad del recibo",backupAvailabilityLabel(b)],["Integridad (recibo remoto)",backupIntegrityLabel(b)],["Restauración (ensayo desechable)",backupRestoreLabel(b)],["Commit fuente del respaldo","Sin verificar"]])dl.append(element("dt",label),element("dd",value));
    container.append(dl,element("p","Sin copias encontradas en el inventario: es un resultado distinto de «sin verificar» y de «incompleto».","note"));
    return;
  }
  const attempt=b.latest_attempt||b.latest;
  const dl=element("dl");
  for(const [label,value] of [["Conjuntos encontrados",b.count],["Última captura",localDate(b.latest)],["Antigüedad",backupAgeLabel(b.latest)],["Último intento",attempt?localDate(attempt)+" · "+backupAgeLabel(attempt):"Sin verificar"],["Última copia completa",b.latest_complete?localDate(b.latest_complete)+" · "+backupAgeLabel(b.latest_complete):"Sin copia completa en el inventario"],["Frescura",backupFreshnessLabel(b,envelopeStale)],["Fuente",b.source?b.source.bucket+(b.source.prefix?"/"+b.source.prefix:""):"Sin declarar"],["Archivos esperados",b.files+" / "+(Number.isSafeInteger(b.expected)?b.expected:6)],["Tamaño",Number.isSafeInteger(b.bytes)?(b.bytes/1000000).toFixed(2)+" MB":"Sin verificar"],["Inventario",b.state==="inventory-complete"?"Completo":"Incompleto"],["Disponibilidad del recibo",backupAvailabilityLabel(b)],["Integridad (recibo remoto)",backupIntegrityLabel(b)],["Restauración (ensayo desechable)",backupRestoreLabel(b)],["Commit fuente del respaldo",backupSourceCommitLabel(b)]])dl.append(element("dt",label),element("dd",value));
  container.append(dl);
  if(b.state!=="missing"&&!b.verification)container.append(element("p","Sin salida de verificación del colector en esta captura: el inventario no acredita integridad ni restauración.","note"));
  if(attempt&&b.latest_complete&&attempt===b.latest_complete)container.append(element("p","El último intento y la última copia completa son el mismo grupo: el intento más reciente está completo.","note"));
  if(b.freshness==="stale")container.append(element("p","La última copia remota observada está vencida; no se presenta como respaldo actual. La reconciliación con A3 está pendiente.","note"));
  if(envelopeStale)container.append(element("p","Respaldos: captura del colector vencida (última captura P1 obsoleta); los valores son de esa captura y no se presentan como actuales, aunque la copia sea menor de 24 h.","note"));
}
function renderP1(data){
  const container=$("p1");container.replaceChildren();
  const e=data.p1, age=Date.now()-Date.parse(e?.captured||"");
  container.append(element("h2","Releases y respaldos"));
  if(e?.state==="missing"){
    container.append(element("p","Sin publicar: P1 aún no se ha publicado. Despliegues bloqueados.","note"));
    renderBackup(container,e.backup,false);return;
  }
  if(e?.state!=="fresh"||!Number.isFinite(age)||age< -30000||age>3600000){
    container.append(element("p",Number.isFinite(Date.parse(e?.captured||""))?"Evidencia P1 obsoleta: capturada hace "+durationAgo(e.captured)+" · "+localDate(e.captured)+". Despliegues bloqueados.":"Sin evidencia P1 reciente. Despliegues bloqueados.","note"));
    if(e?.backup)renderBackup(container,e.backup,true);
    return;
  }
  container.append(element("p","Captura: "+localDate(e.captured),"note"));
  container.append(element("h3","Control de despliegues"));
  const release=e.release||{};
  container.append(element("p",release.decision==="review-required"?"Manifiesto estructuralmente válido; requiere verificación y aprobación humana.":"Despliegue bloqueado: sin manifiesto elegible."));
  if(release.decision==="review-required"&&/^[a-f0-9]{40}$/.test(release.commit||""))container.append(element("p","Candidato: "+release.commit,"note"));
  container.append(link("Revisar GitHub Actions","https://github.com/donardi-1997/bakata/actions"));
  const marker=freshEvidence(data.p0,300000)?data.p0.production?.release_marker:null;
  container.append(element("p",marker==="clear"?"Marcador histórico de release: libre (no certifica ausencia de otros bloqueos).":marker==="present"?"Marcador histórico de release: presente; requiere reconciliación.":"Marcador histórico de release: sin verificar.","note"));
  container.append(element("p","Instalación Intelligence y rollback: sin recibo operativo verificado. No se infieren del CI.","note"));
  renderRepository(container,data);
  renderBackup(container,e.backup,false);

}

// BCO-12g: FinOps and alerts are independent modules, not nested panels.
function renderFinopsPanel(data){
  const container=$("finops");container.replaceChildren();
  container.append(element("h2","Costos AWS · cuenta completa"));
  const e=data.p1, age=Date.now()-Date.parse(e?.captured||"");
  if(e?.state!=="fresh"||!Number.isFinite(age)||age< -30000||age>3600000){
    container.append(element("p",e?.state==="missing"?"Sin publicar: facturación P1 aún no publicada.":Number.isFinite(Date.parse(e?.captured||""))?"Evidencia P1 obsoleta: capturada hace "+durationAgo(e.captured)+". Sin datos de facturación recientes.":"Sin datos de facturación recientes.","note"));return;
  }
  renderFinops(container,e.costs);
}

function renderAlertsPanel(data){
  const container=$("alerts");container.replaceChildren();
  container.append(element("h2","Centro de alertas"));
  const center=element("section");center.id="alert-center";container.append(center);renderAlerts(data);
}


const usd=new Intl.NumberFormat("es-CO",{style:"currency",currency:"USD",currencyDisplay:"code",minimumFractionDigits:2,maximumFractionDigits:4});
function cash(micros){return usd.format(micros/1000000);}
function costBar(label,value,max){
  const item=element("div",null,"cost-row"),line=element("div",null,"cost-line");
  line.append(element("span",label),element("strong",cash(value)));
  const bar=element("progress");
  bar.max=Math.max(1,max);bar.value=Math.abs(value);
  bar.setAttribute("aria-label",label+" · magnitud del costo "+cash(value));
  item.append(line,bar);return item;
}
function billingFresh(cost){
  const age=Date.now()-Date.parse(cost?.billing_captured||"");
  return Number.isFinite(age)&&age>=0&&age<=108000000;
}
function monthlyForecast(cost){
  const daily=billingFresh(cost)&&Array.isArray(cost.daily)?cost.daily:[];
  const start=new Date(cost.start+"T00:00:00Z");
  const monthDays=new Date(Date.UTC(start.getUTCFullYear(),start.getUTCMonth()+1,0)).getUTCDate();
  return daily.length>=3&&daily.length<=monthDays&&Number.isSafeInteger(cost.usd_micros)&&cost.usd_micros>=0&&daily.every(r=>Number.isSafeInteger(r.usd_micros)&&r.usd_micros>=0)?Math.round(cost.usd_micros/daily.length*monthDays):null;
}
function costIncrease(cost){
  const daily=billingFresh(cost)&&Array.isArray(cost.daily)?cost.daily:[];
  const prior=daily.slice(-4,-1),last=daily.at(-1);
  const average=prior.length===3?prior.reduce((sum,r)=>sum+r.usd_micros,0)/3:0;
  return prior.length===3&&prior.every(r=>Number.isSafeInteger(r.usd_micros)&&r.usd_micros>=0)&&average>0&&Number.isSafeInteger(last?.usd_micros)&&last.usd_micros>=average*2&&last.usd_micros-average>=1000000;
}
function renderFinops(container,cost){
  if(!cost||!Number.isSafeInteger(cost.usd_micros)||!Array.isArray(cost.services)){
    container.append(element("p","Sin datos de facturación recientes.","note"));return;
  }
  const recent=billingFresh(cost);
  if(cost.billing_captured&&!recent){container.append(element("p","Facturación vencida; sin datos recientes.","note"));return;}
  const daily=recent&&Array.isArray(cost.daily)?cost.daily:[];
  const days=daily.length;
  const forecast=monthlyForecast(cost);
  const cards=element("div",null,"metrics");
  cards.append(metric("Acumulado del mes",cash(cost.usd_micros),cost.start+" a "+cost.end_exclusive+" (fin exclusivo)"+(cost.estimated?" · Estimado":"")),
    metric("Promedio diario",days?cash(cost.usd_micros/days):"Sin verificar",days+" días con facturación"),
    metric("Proyección de cierre",forecast===null?"Sin verificar":cash(forecast),"Extrapolación lineal; no es un pronóstico de AWS"));
  container.append(cards,element("p",recent?"Captura de facturación: "+localDate(cost.billing_captured):"Fuente histórica sin fecha de captura de facturación independiente.","note"));
  const names={lightsail:"Lightsail",route53:"Route 53",ssm:"Systems Manager",bedrock:"Bedrock",secrets:"Secrets Manager",cost_explorer:"Cost Explorer",s3:"S3",lambda:"Lambda",other:"Otros"};
  const rows=cost.services.filter(r=>Object.hasOwn(names,r.service)&&Number.isSafeInteger(r.usd_micros)).sort((a,b)=>Math.abs(b.usd_micros)-Math.abs(a.usd_micros));
  container.append(element("h3","Distribución por servicio"));
  const max=Math.max(1,...rows.map(r=>Math.abs(r.usd_micros)));
  for(const row of rows)container.append(costBar(names[row.service],row.usd_micros,max));
  container.append(element("p","Las barras muestran magnitudes; los créditos conservan su signo. UnblendedCost de toda la cuenta, no atribuido exclusivamente a Bakatá ni a agentes individuales.","note"));
  container.append(element("h3","Evolución diaria"));
  if(days){
    const maxDay=Math.max(1,...daily.map(r=>Math.abs(r.usd_micros)));
    for(const row of daily)container.append(costBar(row.date+(row.estimated?" · estimado":""),row.usd_micros,maxDay));
    const prior=daily.slice(-4,-1),last=daily.at(-1);
    const average=prior.length===3?prior.reduce((sum,r)=>sum+r.usd_micros,0)/3:0;
    if(costIncrease(cost))
      container.append(element("p","Aviso orientativo: el último día supera el doble del promedio de los tres anteriores y aumenta al menos USD 1."));
    else container.append(element("p",prior.length!==3||!prior.every(r=>r.usd_micros>=0)||average<=0?"Datos insuficientes para evaluar incrementos con la regla orientativa.":"Sin señal de incremento según la regla orientativa (no sustituye AWS Cost Anomaly Detection).","note"));
  }else container.append(element("p","Sin histórico diario reconciliado.","note"));
  const budget=element("section",null,"card");
  budget.append(element("h3","Referencia de presupuesto mensual"));
  const label=element("label","Presupuesto de planificación (USD)");label.htmlFor="planning-budget";
  const input=element("input");input.id="planning-budget";input.type="number";input.min="0.01";input.max="1000000";input.step="0.01";input.value=planningBudget;
  const result=element("p",null,"note");
  const update=()=>{
    const value=Number(input.value);
    if(input.value===""||!input.validity.valid||!Number.isFinite(value)||value<=0){planningBudget="";result.textContent="Introduce una referencia válida; no modifica AWS Budgets.";return;}
    planningBudget=input.value;
    const limit=Math.round(value*1000000),remaining=limit-cost.usd_micros;
    result.textContent="Consumido: "+(cost.usd_micros/limit*100).toFixed(1)+" % · "+(remaining>=0?"Disponible: "+cash(remaining):"Excedido: "+cash(-remaining))+(forecast===null?"":forecast>limit?" · Proyección supera la referencia":" · Proyección dentro de la referencia");
  };
  input.addEventListener("input",()=>{update();if(evidence)renderAlerts(evidence);});update();
  budget.append(label,input,result,element("p","Referencia local, no persistente y no vinculada a AWS Budgets.","note"));container.append(budget);
}

function currentCatalog(data){
  const c=freshEvidence(data.p0,300000)?data.p0.production?.catalog:null;
  const age=Date.now()-Date.parse(c?.captured||"");
  if(c?.source!=="wp-visible-catalog"||c.scope!=="production"||c.mode!=="observed-visible"
    ||!Number.isFinite(age)||age < -30000||age>300000||!Number.isSafeInteger(c.products)
    ||!Number.isSafeInteger(c.observations)||c.products<0||c.observations<c.products
    ||c.observations>1000000000||Boolean(c.products)!==Boolean(c.observations))return null;
  const latest=Date.parse(c.latest_observation||"");
  if(c.observations?(!Number.isFinite(latest)||latest>Date.parse(c.captured)+30000):c.latest_observation!==null)return null;
  return c;
}

function alertRows(data){
  const rows=[];
  const add=(level,scope,text,target)=>rows.push({level,scope,text,target});
  const p0=freshEvidence(data.p0,300000),p1=freshEvidence(data.p1,3600000),p2=freshEvidence(data.p2,300000);
  if(!p0)add("unknown","Producción","P0: "+envelopeLabel(data.p0,300000)+".","#p0");
  else {
    const host=data.p0.production;
    for(const [key,label] of Object.entries({wordpress:"WordPress",database:"MariaDB",storefront:"Tienda HTTPS",woo_store_api:"WooCommerce API"})){
      if(host?.[key]==="unhealthy")add("critical","Producción",label+": incidencia observada.","#p0");
      else if(host?.[key]!=="healthy")add("unknown","Producción",label+": sin verificar.","#p0");
    }
    const workflows=Array.isArray(data.p0.workflows)?data.p0.workflows:[];
    if(workflows.length<3)add("unknown","DevOps","Cobertura parcial de workflows objetivo.","#p0");
    for(const w of workflows){
      const labels={foundation:"Foundation",portal:"Portal",preflight:"Preflight"};
      if(!Object.hasOwn(labels,w.workflow))continue;
      if(w.status==="completed"&&["failure","timed_out","startup_failure","action_required"].includes(w.conclusion))
        add("warning","DevOps",labels[w.workflow]+": ejecución completada sin éxito.","#p0");
      else if(w.status==="completed"&&w.conclusion!=="success")
        add("info","DevOps",labels[w.workflow]+": "+String(w.conclusion||"sin conclusión")+".","#p0");
    }
    const r=host?.resources,age=Date.now()-Date.parse(r?.captured||"");
    if(Number.isFinite(age)&&age>=-30000&&age<=300000){
      for(const [key,label] of [["cpu_pct","CPU"],["memory_pct","RAM"],["root_disk_pct","Disco raíz"]]){
        const value=r[key];
        if(Number.isInteger(value)&&value>=90&&value<=100)add("warning","Producción",label+": "+value+" % en una muestra (umbral orientativo 90 %).","#p0");
      }
    }
  }
  if(!p1)add("unknown","Operaciones","P1: "+envelopeLabel(data.p1,3600000)+".","#p1");
  else {
    const cost=data.p1.costs;
    if(!billingFresh(cost)||!Number.isSafeInteger(cost?.usd_micros))add("unknown","FinOps","Facturación: captura independiente no disponible o vencida.","#finops");
    else {
      const limit=planningBudget===""?0:Math.round(Number(planningBudget)*1000000);
      if(Number.isSafeInteger(limit)&&limit>0){
        if(cost.usd_micros>=limit)add("warning","FinOps","Presupuesto local: referencia alcanzada o superada.","#finops");
        else if(cost.usd_micros>=limit*.8)add("warning","FinOps","Presupuesto local: consumo de al menos 80 %.","#finops");
        const forecast=monthlyForecast(cost);
        if(forecast!==null&&forecast>limit)add("warning","FinOps","Proyección supera la referencia local de presupuesto.","#finops");
      }else add("info","FinOps","Sin referencia local de presupuesto configurada.","#finops");
      if(costIncrease(cost))add("warning","FinOps","Incremento diario de costos según regla orientativa.","#finops");
    }
  }
  const backupAlert=data.p1?.backup,backupAge=Date.now()-Date.parse(backupAlert?.latest_complete||backupAlert?.latest||"");
  if(backupAlert?.state==="missing")add("warning","Operaciones","Respaldos: sin copias encontradas en el inventario.","#p1");
  else if(p1&&backupAlert?.state!=="inventory-complete")add("warning","Operaciones","Respaldos: inventario incompleto o no verificado.","#p1");
  else if(p1&&(!Number.isFinite(backupAge)||backupAge < -30000))add("unknown","Operaciones","Respaldos: antigüedad sin verificar.","#p1");
  else if(p1&&backupAge>86400000)add("warning","Operaciones","Respaldos: última copia completa mayor de 24 horas.","#p1");
  else if(!p1&&backupAlert)add("unknown","Operaciones","Respaldos: captura del colector vencida (última captura P1 obsoleta); valores vencidos.","#p1");
  if(!p2)add("unknown","BBA QA","P2: "+envelopeLabel(data.p2,300000)+".","#p2");
  else {
    const a=data.p2.agents;
    const alarms={"blocked-agents":"Agentes bloqueados","runtime-errors":"Errores de runtime","dropped-invocations":"Invocaciones descartadas","schedule-target-errors":"Errores del programador"};
    for(const [k,label] of Object.entries(alarms)){
      const state=a?.alarms?.[k];
      if(state==="ALARM")add("warning","BBA QA",label+": Alarma activa","#p2");
      else if(state!=="OK")add("unknown","BBA QA",label+": "+(state==="INSUFFICIENT_DATA"?"Datos insuficientes":"Sin verificar"),"#p2");
    }
    if(a?.schedule==="DISABLED")add("info","BBA QA","Programación deshabilitada (informativo).","#p2");
    else if(a?.schedule!=="ENABLED")add("unknown","BBA QA","Programación sin verificar.","#p2");
    if(!a?.executions)add("unknown","BBA QA","Muestra de ejecuciones sin verificar.","#p2");
    else if(["FAILED","ABORTED","TIMED_OUT"].some(k=>a.executions.counts?.[k]>0))
      add("warning","BBA QA","La muestra contiene ejecuciones fallidas, abortadas o vencidas.","#p2");
  }
  const catalog=currentCatalog(data);
  if(!catalog)add("unknown","Comercial","Catálogo local: sin evidencia reciente.","#p2");
  else if(catalog.products===0)add("info","Comercial","Catálogo local consultado sin identidades observadas.","#p2");
  else if(Date.now()-Date.parse(catalog.latest_observation)>86400000)
    add("warning","Comercial","Última observación de catálogo mayor de 24 horas (umbral orientativo).","#p2");
  const ops=data.release_operations||{};
  if(ops.dispatch?.phase==="reconciliation-required")
    add("critical","Despliegues","Despacho en reconciliación requerida; no se reintenta automáticamente.","#releases");
  const ledgerEntries=Array.isArray(ops.ledger?.latest)?ops.ledger.latest:[];
  for(const entry of ledgerEntries){
    if(!validSha(entry?.sha))continue;
    if(entry.state==="failed")add("warning","Despliegues","Ledger: entrada fallida registrada.","#releases");
    else if(entry.state==="rolled-back")add("warning","Despliegues","Ledger: entrada revertida registrada.","#releases");
  }
  if(data.github?.state!=="available")
    add("unknown","Despliegues","GitHub: inventario no disponible; estado sin verificar.","#releases");
  return rows;
}
let alertFilter="all";
function renderAlerts(data){
  const panel=$("alert-center");if(!panel)return;
  panel.replaceChildren();
  const labels={critical:"Crítica",warning:"Advertencia",unknown:"Sin verificar",info:"Informativa"};
  const rows=alertRows(data),levels=Object.keys(labels);
  const grid=element("div",null,"metrics");grid.id="alert-metrics";
  for(const level of levels)grid.append(metric(labels[level],rows.filter(r=>r.level===level).length,"Señales actuales"));
  panel.append(grid);
  const label=element("label","Filtrar por severidad");label.htmlFor="alert-filter";
  const filter=element("select");filter.id="alert-filter";
  for(const [value,name] of [["all","Todas"],...levels.map(k=>[k,labels[k]])]){
    const option=element("option",name);option.value=value;filter.append(option);
  }
  filter.value=alertFilter;
  const list=element("div",null,"alert-list");list.id="alert-list";
  const draw=()=>{
    list.replaceChildren();
    const shown=rows.filter(r=>alertFilter==="all"||r.level===alertFilter).sort((a,b)=>levels.indexOf(a.level)-levels.indexOf(b.level));
    if(!shown.length)list.append(element("p","Sin señales en esta selección; no certifica ausencia de incidentes.","note"));
    for(const row of shown){
      const item=element("article",null,"alert-item");item.dataset.level=row.level;
      item.append(element("span",labels[row.level]+" · "+row.scope,"alert-level"),element("p",row.text),link("Ver fuente",row.target));
      list.append(item);
    }
  };
  filter.addEventListener("change",()=>{alertFilter=filter.value;draw();});
  panel.append(label,filter,list);draw();
  panel.append(element("p","Señales de la captura actual, no historial de incidentes. Los umbrales son orientativos; las alertas QA no representan producción. No se envían notificaciones ni se ejecutan acciones automáticamente.","note"));
}
function renderP2(data){
  const container=$("p2");container.replaceChildren();
  const fresh=(e,limit)=>e?.state==="fresh"&&Number.isFinite(Date.parse(e.captured))&&Date.now()-Date.parse(e.captured)>=-30000&&Date.now()-Date.parse(e.captured)<=limit;
  container.append(element("h2","Inteligencia comercial y alertas"));
  const e=data.p2, ok=fresh(e,300000), a=ok?e.agents:null;
  container.append(element("h3","Agentes BBA · TEST"));
  container.append(element("p",ok?"Captura: "+localDate(e.captured):e?.state==="missing"?"Sin publicar: P2 aún no se ha publicado.":Number.isFinite(Date.parse(e?.captured||""))?"Evidencia obsoleta (sin evidencia reciente de agentes): capturada hace "+durationAgo(e.captured)+".":"Sin evidencia reciente de agentes.","note"));
  if(a?.availability==="not-provisioned")container.append(element("p","TEST NO APROVISIONADO: no existe instancia Lightsail ni nodo SSM. Los valores siguientes son históricos y no representan un ambiente activo.","note"));
  const dl=element("dl");
  const schedule={ENABLED:"Habilitada",DISABLED:"Deshabilitada",unknown:"Sin verificar"};
  dl.append(element("dt",a?.availability==="not-provisioned"?"Programación histórica":"Programación diaria"),element("dd",schedule[a?.schedule]||"Sin verificar"));
  if(a?.executions){
    const x=a.executions;
    const cnt=v=>Number.isSafeInteger(v)?v:"Sin verificar";
    const failedAll=["FAILED","ABORTED","TIMED_OUT"].every(k=>Number.isSafeInteger(x.counts?.[k]));
    dl.append(element("dt","Ejecuciones observadas (máximo 10)"),element("dd",cnt(x.sample_count)),
      element("dt","Finalizadas con éxito"),element("dd",cnt(x.counts?.SUCCEEDED)),
      element("dt","Fallidas, abortadas o vencidas"),element("dd",failedAll?x.counts.FAILED+x.counts.ABORTED+x.counts.TIMED_OUT:"Sin verificar"),
      element("dt","Último inicio"),element("dd",x.latest_start?localDate(x.latest_start):"Sin ejecuciones observadas"));
  }else dl.append(element("dt","Ejecuciones"),element("dd","Sin verificar"));
  container.append(dl,element("p",a?.availability==="not-provisioned"?"Sin host TEST: no hay observación viva de agentes. Los registros históricos no se presentan como estado actual.":"Sintética: la observación de BBA en TEST corresponde a validaciones de prueba, no a resultados comerciales de producción. Un flujo exitoso no certifica la ejecución de todos los agentes.","note"));
  container.append(element("h3","Inventario local e Intelligence"));
  const catalog=currentCatalog(data),valid=Boolean(catalog);
  const stats=element("div",null,"metrics");stats.id="catalog-metrics";
  stats.append(metric("Identidades observadas",valid?String(catalog.products):"Sin evidencia","Catálogo local de producción; no cobertura global"),
    metric("Observaciones acumuladas",valid?String(catalog.observations):"Sin evidencia","Incluye observaciones repetidas"),
    metric("Última observación",valid?(catalog.latest_observation?localDate(catalog.latest_observation):"Catálogo vacío"):"Sin evidencia","Fecha de origen; distinta de la captura del inventario"));
  container.append(stats,element("p",valid?"Inventario consultado: "+localDate(catalog.captured):"Sin lectura reciente y verificable del catálogo local.","note"));
  container.append(element("p","Intelligence es el propietario del embudo, motivos de retención, investigación y rentabilidad. Control supervisa el catálogo local y los agentes; no calcula reglas comerciales.","note"));
  const links=element("div",null,"actions");
  links.append(link("Catálogo Dropi","https://bakata.store/wp-admin/admin.php?page=bakata-visible-catalog"),
    link("Embudo de inteligencia","https://bakata.store/wp-admin/admin.php?page=bakata-funnel"),
    link("Centro comercial","https://bakata.store/wp-admin/admin.php?page=bakata-commercial-center"));
  container.append(links,element("p","Los enlaces requieren acceso WordPress independiente. Sin autorización de gasto, pruebas comerciales ni ejecución de agentes desde el portal.","note"));
}

// BCO-12f: configuration module. Only observed or contract values; no secrets.
function renderConfig(data){
  const container=$("config");container.replaceChildren();
  container.append(element("h2","Configuración del portal"));
  const dl=element("dl");
  dl.append(element("dt","Modo"),element("dd","Solo lectura"+(data.deploy_enabled===false?" · despliegues deshabilitados":"")));
  dl.append(element("dt","Alcance del inventario"),element("dd",typeof data.scope==="string"?data.scope:"Sin verificar"));
  dl.append(element("dt","Captura"),element("dd",localDate(data.captured)));
  // Environment inventory lives in the Infraestructura module; no duplication here.
  container.append(dl,link("Ver ambientes observados","#environments"),heading("Destinos de despliegue","config-targets"));
  const targets=element("dl"),gh=data.github;
  if(gh?.state==="available"&&gh.targets){
    for(const id of ["production","qa"]){
      const t=gh.targets[id]||{};
      const activation={active:"activa",paused:"pausada","blocked":"bloqueada","not-configured":"no configurada","not-provisioned":"no aprovisionado"}[t.activation]||"sin verificar";
      targets.append(element("dt",t.label||id),element("dd","Activación: "+activation+(t.workflow?" · "+t.workflow:" · sin workflow")));
    }
    targets.append(element("dt","Autenticación GitHub"),element("dd",{app:"App (token temporal)",public:"Público (sin credencial)",failed:"Fallo de autenticación"}[gh.auth]||"Sin verificar"));
  }else targets.append(element("dt","Destinos"),element("dd","Inventario GitHub no disponible"));
  container.append(targets,element("p","Solo valores observados o contractuales; este módulo no edita configuración ni contiene credenciales.","note"));
}

// BCO-BCS: Customer Service module. Aggregates only; simulated fixtures never
// count as production evidence and an absent projection is shown as unavailable.
function renderBcs(data){
  const container=$("bcs");container.replaceChildren();
  container.append(element("h2","Customer Service (BCS)"));
  const b=data.bcs;
  if(!b||b.state==="unavailable"){
    container.append(element("p","Proyección no disponible: el transporte autorizado aún no está instalado en producción. No se muestran datos simulados como reales.","note"));
    return;
  }
  const doc=b.document||{},health=doc.health||{},c=doc.conversations||{},m=doc.messages||{},
    q=doc.quality||{},commerce=doc.commerce||{},activation=doc.activation||{};
  const count=v=>Number.isSafeInteger(v)?v:"Sin verificar";
  const grid=element("div",null,"metrics");
  grid.append(metric("Estado WhatsApp",health.ok===true?"Operativo":health.ok===false?"Con incidencia":"Sin verificar","Agregado BCS, no prueba de entrega"),
    metric("Conversaciones abiertas",count(c.open),"Total "+count(c.total)),
    metric("Atención humana",count(c.human),"Handoffs "+count(c.handoffs)),
    metric("Mensajes registrados",count(m.recorded),"Fallidos "+count(m.failed)+" · ambiguos "+count(m.ambiguous)),
    metric("Fallbacks IA",count(q.ai_fallbacks),"Automatización/Bedrock"),
    metric("Costo BCS",Number.isSafeInteger(commerce.cost_minor)?commerce.cost_minor+" minor":"Sin verificar",commerce.profitability_minor==null?"Beneficio: sin COGS":"Beneficio disponible"));
  container.append(grid);
  const flags=Object.entries(activation).filter(([,v])=>v===true).map(([k])=>k);
  container.append(element("p","Activación observada: "+(flags.length?flags.join(", "):"ninguna bandera activa")+".","note"));
  const stamp=Number.isSafeInteger(doc.generated_at)&&doc.generated_at>0?localDate(new Date(doc.generated_at*1000).toISOString()):"Sin verificar";
  container.append(element("p","Proyección agregada de BCS (sin PII) generada "+stamp+" · estado: "+(b.state||"sin verificar")+".","note"));
}

// BCO-AS: Action Scheduler module. Read-only aggregate; the runner is never activated.
function renderActionScheduler(data){
  const container=$("action-scheduler");container.replaceChildren();
  container.append(element("h2","Action Scheduler"));
  const a=data.action_scheduler;
  const count=v=>Number.isSafeInteger(v)?v:"Sin verificar";
  if(!a||a.state==="unknown"){
    container.append(element("p","No disponible: sin agregado verificado del productor. No se muestran ceros simulados.","note"));
    return;
  }
  const grid=element("div",null,"metrics");
  grid.append(metric("Pendientes",count(a.pending),"Tareas en cola"),
    metric("Vencidas",count(a.past_due),"Pendientes con hora pasada"),
    metric("Fallidas",count(a.failed),"No se reintentan desde Control"),
    metric("Runner",{active:"Activo",disabled:"Deshabilitado",unknown:"Sin verificar"}[a.runner]||"Sin verificar","Estado observado, nunca activado"),
    metric("Policy hold",count(a.policy_hold),"Retenidas por política"),
    metric("Última ejecución",Number.isSafeInteger(a.last_execution)?localDate(new Date(a.last_execution*1000).toISOString()):"Sin verificar","Agregado, no historial"));
  container.append(grid);
  if(a.state==="stale")container.append(element("p","Agregado vencido: se muestra con la marca de antigüedad, sin ocultarlo.","note"));
  const alerts=Array.isArray(a.alerts)?a.alerts.filter(x=>x&&typeof x.code==="string").slice(0,6):[];
  if(alerts.length){
    const list=element("div",null,"alert-list");
    for(const alert of alerts)list.append(element("article",alert.code+" (señal read-only)","alert-item"));
    container.append(list);
  }
  container.append(element("p","Solo lectura: Control no activa el runner ni ejecuta tareas.","note"));
}

// BAB: Agents module. Registered is not active; absent aggregate is unavailable.
// Freshness label derives solely from the consumer state field
// (bab_aggregate.aggregate: fresh iff age <= MAX_AGE_SECONDS = 900 s, portal
// passes that state through unchanged); JS never recomputes its own threshold.
function babFreshnessLabel(state){return state==="fresh"?"Reciente":state==="stale"?"Vencido":"Sin verificar";}
function renderAgents(data){
  const container=$("agents");container.replaceChildren();
  container.append(element("h2","Agents (BAB)"));
  const a=data.agents;
  const capturedIso=Number.isSafeInteger(a?.captured)?new Date(a.captured*1000).toISOString():(typeof a?.captured==="string"?a.captured:"");
  if(!a||a.state==="unknown"||a.state==="missing"){
    container.append(element("p",a?.state==="missing"?"Sin publicar: no hay agregado BAB publicado.":Number.isFinite(Date.parse(capturedIso||""))?"No disponible: agregado BAB vencido (capturado hace "+durationAgo(capturedIso)+"); sin conteos vigentes.":"No disponible: sin agregado verificado de BAB. No se muestran datos simulados.","note"));
    return;
  }
  const counts=a.counts||{},count=v=>Number.isSafeInteger(v)?v:"Sin verificar";
  const stale=a.state!=="fresh";
  const unknownSessions=Number.isSafeInteger(a.sessions?.unknown)?a.sessions.unknown:(Array.isArray(a.agents)?a.agents.filter(r=>r?.active_session==="unknown").length:null);
  const confirmedActive=Number.isSafeInteger(a.sessions?.active)?a.sessions.active:counts.active;
  let activeValue;
  if(Number.isSafeInteger(unknownSessions)&&unknownSessions>0)
    activeValue=(Number.isSafeInteger(confirmedActive)?confirmedActive:"Sin verificar")+" confirmadas · "+unknownSessions+" sin verificar";
  else activeValue=String(count(confirmedActive));
  const suffixed=v=>Number.isSafeInteger(v)?v+(stale?" vencido":""):count(v);
  if(stale)activeValue+=" vencido";
  const totalRows=Array.isArray(a.agents)?a.agents.filter(r=>r&&typeof r.id==="string"&&/^A[1-9][0-9]?$/.test(r.id)).length:null;
  const registeredShown=Number.isSafeInteger(counts.registered)?counts.registered:null;
  const grid=element("div",null,"metrics");
  if(stale)grid.className+=" note";
  grid.append(metric("Agentes registrados",suffixed(counts.registered),(registeredShown!==null&&totalRows!==null?"Presencia declarada · "+registeredShown+" de "+totalRows+" filas":"Presencia declarada")+(stale?" · vencido":"")),
    metric("Sesiones activas",activeValue,(totalRows!==null?"Distinto de registrado · sobre "+totalRows+" filas":"Distinto de registrado")+(stale?" · vencido":"")),
    metric("Bloqueos",suffixed(counts.blockers),"Abiertos reportados"+(stale?" · vencido":"")),
    metric("Mensajes pendientes",suffixed(counts.pending_messages),"Sin cuerpos ni PII"+(stale?" · vencido":"")),
    metric("Frescura",babFreshnessLabel(a.state),capturedIso?localDate(capturedIso)+" · capturada hace "+durationAgo(capturedIso)+" · ventana de frescura del consumidor: 15 min (900 s)":"Sin verificar"));
  container.append(grid);
  if(stale)container.append(element("p","Captura BAB vencida hace "+durationAgo(capturedIso)+": los conteos son de la última captura y pueden estar vencidos.","note"));
  if(registeredShown!==null&&totalRows!==null)container.append(element("p","Registrados: "+registeredShown+" de "+totalRows+" filas; las sesiones se cuentan sobre las "+totalRows+" filas. «Sin verificar» no significa inactivo.","note"));
  const list=element("dl");
  for(const row of Array.isArray(a.agents)?a.agents:[]){
    if(!row||typeof row.id!=="string"||!/^A[1-9][0-9]?$/.test(row.id))continue;
    const session=row.active_session===true?"Sesión activa":row.active_session==="unknown"?"Sesión sin verificar":row.registered===true?"Solo registrado":"Ausente";
    const activity=row.last_activity?"última actividad hace "+durationAgo(row.last_activity):"última actividad: Sin verificar";
    list.append(element("dt",row.id),element("dd",session+" · tarea: "+(row.task||"sin declarar")+" · bloqueos "+count(row.blockers)+" · pendientes "+count(row.pending_messages)+" · "+activity));
  }
  container.append(list,element("p","Un agente registrado no implica una sesión activa. Solo se muestran metadatos agregados: sin secretos, PII ni comandos.","note"));
}

function render(data){
  const environments=$("environments");environments.replaceChildren();
  $("capture").textContent="Consulta del portal: "+portalQueryLabel()+" · Captura del inventario: "+localDate(data.captured)+" · Instancias en la región: "+data.instance_count;
  const states={running:"Encendida",stopped:"Detenida",pending:"Pendiente",stopping:"Deteniéndose",unknown:"Sin verificar","not-provisioned":"No aprovisionado"};
  const availability={available:"Disponible",degraded:"Degradado",stopped:"Detenido",unknown:"Desconocido","not-provisioned":"No aprovisionado"};
  for(const item of data.environments){
    const url=typeof item.url==="string"&&/^https:\/\/[a-z0-9.-]+$/.test(item.url)?item.url:null;
    const card=element("article",null,"card");card.dataset.environment=item.environment;
    card.append(element("div",item.label,"label"),element("h2",item.desired),
      element("p","Disponibilidad: "+(availability[item.availability]||"Desconocido")+" · Host: "+(states[item.state]||"Sin verificar")));
    const dl=element("dl");
    const isProd=item.environment==="production";
    const observedValue=isProd?(item.host_observed_at||null):(item.state==="not-provisioned"||item.availability==="not-provisioned"?null:item.observed_at);
    const p0ProdCommit=isProd&&data.p0?.production?.commit_basis==="mounted-pointer"&&validSha(data.p0.production.commit)?data.p0.production.commit:null;
    const installedSha=p0ProdCommit&&freshEvidence(data.p0,300000)?p0ProdCommit:null;
    const commitLabel=isProd?(installedSha?"":p0ProdCommit?"Evidencia vencida":"Sin verificar"):"Sin observación de host";
    for(const [label,value] of [["Nombre físico",item.actual],["Etiqueta",item.tag],
      ["IP estática",item.network==="verified"?"Asociación verificada":item.network==="not-provisioned"?"No aplica (sin host)":"Sin verificar"],
      ["Snapshots disponibles",item.snapshots],["Observado",observedValue?localDate(observedValue):"Sin verificar"],
      ["Commit observado",commitLabel],
      ["Motivo",item.reason]]){
      const dd=element("dd");
      if(label==="Commit observado"&&installedSha)dd.append(link(installedSha.slice(0,12),"#p0"));
      else if(label==="Commit observado")dd.append(element("span",value??"Sin verificar"));
      else dd.textContent=value??"Sin verificar";
      dl.append(element("dt",label),dd);
    }
    if(isProd){
      dl.append(element("dt","Hostname del host"),element("dd",typeof item.hostname==="string"&&/^ip-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}$/.test(item.hostname)?item.hostname:"Sin verificar"));
      dl.append(element("dt","Nodo administrado"),element("dd",typeof item.node_id==="string"&&/^mi-[0-9a-f]{17}$/.test(item.node_id)?item.node_id:"Sin verificar"));
    }
    card.append(dl);
    if(url){const actions=element("div",null,"actions");actions.append(link("Abrir tienda",url+"/"),link("Administración",url+"/wp-admin/"));card.append(actions);}
    environments.append(card);
  }
  renderSummary(data);renderP0(data);renderReleases(data);renderP1(data);renderP2(data);renderFinopsPanel(data);renderAlertsPanel(data);renderConfig(data);renderBcs(data);renderActionScheduler(data);renderAgents(data);$("overview").hidden=false;status("Inventario actualizado.");
}
async function refresh(){
  const g=++generation;
  if(!access||Date.now()>=expires){clearSession();status("Sesión vencida. Inicia sesión nuevamente.");return;}
  $("refresh").disabled=true;status("Consultando inventario…");
  try{
    const url="/api/overview"+(releasePage>1?"?page="+releasePage:"");
    const r=await fetch(url,{headers:{Authorization:"Bearer "+access},credentials:"omit",cache:"no-store",redirect:"error"});
    if(g!==generation)return;
    if(!access||Date.now()>=expires){expireIfNeeded();return;}
    if(r.status===401||r.status===403){clearSession();status("Acceso no autorizado o sesión vencida.");return;}
    if(!r.ok)throw Error("inventory");
    const data=await r.json();
    if(g!==generation)return;
    if(!access||Date.now()>=expires){expireIfNeeded();return;}
    if(!validInventory(data))throw Error("data");
    evidence=data;overviewLoadedAt=Date.now();render(data);
  }catch{if(g===generation){evidence=null;overviewLoadedAt=null;selectedRelease="";selectedArtifact=null;releasePage=1;$("metrics").replaceChildren();$("environments").replaceChildren();$("p0").replaceChildren();$("p1").replaceChildren();$("releases").replaceChildren();$("p2").replaceChildren();$("finops").replaceChildren();$("alerts").replaceChildren();$("config").replaceChildren();$("bcs").replaceChildren();$("action-scheduler").replaceChildren();$("agents").replaceChildren();$("capture").textContent="";$("overview").hidden=false;status("Inventario no disponible. Puedes actualizar.");}}
  finally{$("refresh").disabled=false;}
}
// Poll cadence is the client consultation cadence only: refresh() re-fetches
// /api/overview with cache:"no-store" every 60 s while visible, but evidence
// advances on collector cadences (fast/P0+host every 2 min, slow/P1 every
// 30 min in collectors-template.json), so a capture may not change each poll.
function schedulePoll(){
  clearTimeout(pollTimer);pollTimer=null;
  if(!access)return;
  pollTimer=setTimeout(async()=>{
    expireIfNeeded();if(!access)return;
    if(!document.hidden){
      if(evidence){renderSummary(evidence);renderP0(evidence);renderReleases(evidence);renderP1(evidence);renderP2(evidence);}
      if(!$("refresh").disabled)await refresh();
    }
    schedulePoll();
  },60000);
}
function onVisible(){
  expireIfNeeded();
  if(access&&!document.hidden){
    if(evidence){renderSummary(evidence);renderP0(evidence);renderReleases(evidence);renderP1(evidence);renderP2(evidence);}
    if(!$("refresh").disabled)void refresh();
  }
}
function expireIfNeeded(){if(access&&Date.now()>=expires){clearSession();status("Sesión vencida. Inicia sesión nuevamente.");}}
document.addEventListener("visibilitychange",onVisible);
window.addEventListener("pageshow",expireIfNeeded);
function logout(){clearSession();sessionStorage.removeItem(STORE);const url=new URL("/logout",config.authOrigin);url.search=new URLSearchParams({client_id:config.clientId,logout_uri:config.origin+"/"});location.assign(url.href);}
$("theme").addEventListener("click",toggleTheme);$("login").addEventListener("click",login);$("refresh").addEventListener("click",refresh);$("logout").addEventListener("click",logout);
(async()=>{try{const r=await fetch("/config.json",{cache:"no-store",credentials:"omit",redirect:"error"});if(!r.ok)throw Error("config");const c=await r.json();if(!validConfig(c))throw Error("config");config=c;$("login").disabled=false;if(!await callback()){if(sessionRestoreMarked()){$("access").hidden=true;status("Restableciendo sesión…");await login();}else status("Acceso requerido.");}}catch{clearSession();status("No fue posible completar el acceso.");}})();
