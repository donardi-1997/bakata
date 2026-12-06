import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {chromium} from 'playwright';
const browser=await chromium.launch();
try {
  const page=await browser.newPage();
  page.setDefaultTimeout(10000);
  const html='<!doctype html><html lang="es"><head><meta charset="utf-8"></head><body><table><thead><tr><th>ID</th><th>SKU</th><th>Nombre</th><th>Precio</th><th>Precio sugerido</th><th>Stock</th><th>Categoría</th><th>Bodega</th><th>Tienda</th><th>Acciones</th></tr></thead><tbody><tr><td>96</td><td>025216</td><td><strong>Producto á</strong><span hidden>secret-canary</span></td><td>7.000</td><td>17.000</td><td>0</td><td>Otro</td><td>Bodega</td><td>Tienda</td><td><a href="https://other.invalid/?token=secret-canary">Importar</a></td></tr></tbody></table></body></html>';
  let posts=0;let captured=null;
  await page.route('**/*',async route=>{
    const req=route.request();
    if(req.url()==='https://fixture.invalid/catalog') return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(req.url()==='https://fixture.invalid/wp-admin/admin-ajax.php' && req.method()==='POST'){
      posts++;
      const data=new URLSearchParams(req.postData());
      assert.equal(data.get('action'),'bakata_visible_catalog_save');
      assert.equal(data.get('nonce'),'fixture');
      const raw=data.get('payload');
      assert(!/canary|https:|Importar/.test(raw));
      if(posts===1){captured=raw;return route.abort();}
      assert.equal(raw,captured);
      const payload=JSON.parse(raw);
      assert.equal(payload.rows.length,1);
      assert.equal(payload.rows[0].sku,'025216');
      return route.fulfill({contentType:'application/json',body:JSON.stringify({success:true,data:{inserted:1,replayed:0}})});
    }
    throw new Error('Unexpected request '+req.url());
  });
  await page.goto('https://fixture.invalid/catalog');
  assert.equal(await page.evaluate(()=>document.characterSet),'UTF-8');
  assert.equal(await page.locator('th').nth(6).innerText(),'Categoría');
  await page.evaluate(()=>{window.bakataVisibleCatalog={url:'/wp-admin/admin-ajax.php',nonce:'fixture',panel:'/wp-admin/admin.php?page=bakata-visible-catalog'};});
  await page.addScriptTag({content:await readFile('wp-content/plugins/bakata-core/assets/dropify-visible-export.js','utf8')});
  assert.equal(await page.getByRole('button',{name:'Exportar página visible a Bakatá Intelligence'}).count(),1,'Visible table recognized');
  const button=page.getByRole('button',{name:'Guardar / actualizar precios y stock visibles'});
  assert.equal(await button.count(),1,'Save button mounted');
  await button.click();
  await page.getByText('Guardado no confirmado:',{exact:false}).waitFor();
  await button.click();
  await page.getByText('Guardado confirmado: 1 observaciones nuevas, 0 ya existentes.',{exact:true}).waitFor();
  assert.equal(posts,2);
  console.log('Visible catalog save, data minimization and retry PASS');
} finally {await browser.close();}
