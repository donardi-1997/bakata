import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join, delimiter, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium } from 'playwright';

const root=await mkdtemp(join(tmpdir(),'bakata-blind-review-'));
const python=process.env.BAKATA_QA_PYTHON || 'python3';
const packet=join(root,'pool.json');
const html=join(root,'review.html');
const judgments=join(root,'judgments.json');
const env={...process.env,PYTHONDONTWRITEBYTECODE:'1',
  PYTHONPATH:[resolve('services/intelligence'),resolve('services/intelligence/tests')].join(delimiter)};
function py(code,...args){
  const p=spawnSync(python,['-c',code,...args],{env,encoding:'utf8',timeout:60000});
  assert.equal(p.status,0,'Synthetic Python contract failed: '+(p.stderr||p.error||''));
}
let browser;
try {
  py(`
import json,sys
from pathlib import Path
from intelligence.semantic_relevance_review import encode, case_input
from intelligence.semantic_review_ui import render
from test_semantic_relevance_review import RelevanceReviewTests
from collections import Counter
cases=case_input(Path("services/intelligence/examples/semantic-review-exploratory-queries.json").read_bytes())
assert Counter(c["language"] for c in cases)=={"es":15,"en":15,"pt":10,"de":10}
_, packet=RelevanceReviewTests().fixture()
packet["cases"][0]["pool"][0]["title"]='</script><img src=x onerror=alert(1)>'
raw=encode(packet)
Path(sys.argv[1]).write_bytes(raw)
Path(sys.argv[2]).write_text(render(raw),encoding="utf-8")
`,packet,html);
  const raw=JSON.parse(await readFile(packet,'utf8'));
  const expected=raw.cases[0].pool.slice().sort((a,b)=>a.identity.localeCompare(b.identity));
  assert.equal(expected.length,2);
  browser=await chromium.launch();
  const context=await browser.newContext({offline:true,acceptDownloads:true,serviceWorkers:'block'});
  const outbound=[];
  await context.route(/^https?:\/\//,r=>{outbound.push(r.request().url());return r.abort();});
  const errors=[];
  async function open(){
    const page=await context.newPage();
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(pathToFileURL(html).href);
    await page.locator('#progress').waitFor();
    assert.equal(await page.locator('#progress').innerText(),'0 / 2 revisados');
    const data=JSON.parse(await page.locator('#review-data').textContent());
    assert.deepEqual(Object.keys(data).sort(),['packet_sha256','pairs']);
    for(const p of data.pairs){
      assert(!Object.hasOwn(p,'rankings'));
      assert(!Object.hasOwn(p,'cosine'));
    }
    assert.equal(await page.locator('img').count(),0,'injected title remains text');
    return page;
  }
  let page=await open();
  assert.equal(await page.locator('#candidate').innerText(),expected[0].title);
  await page.getByRole('button',{name:'Pertinente',exact:true}).click();
  assert.equal(await page.locator('#selection').innerText(),'relevant');
  assert.equal(await page.locator('#progress').innerText(),'1 / 2 revisados');
  const [download]=await Promise.all([page.waitForEvent('download'),
    page.getByRole('button',{name:'Descargar etiquetas JSON'}).click()]);
  await download.saveAs(judgments);
  const saved=JSON.parse(await readFile(judgments,'utf8'));
  assert.equal(saved.judgments.length,1,'Unreviewed pair is not exported as negative');
  assert.deepEqual(saved.judgments[0],{query_ref:raw.cases[0].query.query_ref,
    identity:expected[0].identity,label:'relevant'});
  await page.close();
  page=await open();
  await page.locator('#resume').setInputFiles(judgments);
  await page.waitForFunction(()=>document.getElementById('status').textContent==='Etiquetas importadas.');
  assert.equal(await page.locator('#progress').innerText(),'1 / 2 revisados');
  assert.equal(await page.locator('#selection').innerText(),'relevant');
  for(const invalid of [{...saved,packet_sha256:'0'.repeat(64)},
    {...saved,judgments:[saved.judgments[0],saved.judgments[0]]}]){
    await page.locator('#resume').setInputFiles({name:'invalid.json',mimeType:'application/json',
      buffer:Buffer.from(JSON.stringify(invalid))});
    await page.waitForFunction(()=>document.getElementById('status').textContent==='Importación rechazada. Las etiquetas actuales se conservaron.');
    assert.equal(await page.locator('#progress').innerText(),'1 / 2 revisados');
    assert.equal(await page.locator('#selection').innerText(),'relevant');
  }
  await page.getByRole('button',{name:'Próximo sin revisar',exact:true}).click();
  assert.equal(await page.locator('#candidate').innerText(),expected[1].title);
  await page.getByRole('button',{name:'Incierto',exact:true}).click();
  assert.equal(await page.locator('#progress').innerText(),'2 / 2 revisados');
  assert(await page.getByRole('button',{name:'Próximo sin revisar',exact:true}).isDisabled());
  const [final]=await Promise.all([page.waitForEvent('download'),
    page.getByRole('button',{name:'Descargar etiquetas JSON'}).click()]);
  await final.saveAs(join(root,'complete.json'));
  py(`
import sys
from pathlib import Path
from intelligence.semantic_relevance_review import score
r=score(Path(sys.argv[1]).read_bytes(),Path(sys.argv[2]).read_bytes())
g=r["groups"]["all"]
assert (g["relevant"],g["irrelevant"],g["unknown"])==(1,0,1)
assert r["threshold_selected"] is None and not r["commercial_authorized"]
`,packet,join(root,'complete.json'));
  assert.equal(await page.evaluate(async()=>{
    try{await fetch('https://example.invalid/blocked');return false;}catch{return true;}
  }),true);
  assert.deepEqual(outbound,[],'No external HTTP request may leave the page');
  assert.deepEqual(errors,[],'No uncaught page error');
  await context.close();
  console.log('SEMANTIC_BLIND_REVIEW_BROWSER_PASS');
} finally {
  if(browser)await browser.close();
  await rm(root,{recursive:true,force:true});
}
