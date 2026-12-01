import { mkdir, writeFile } from 'node:fs/promises';

const generatedAt = '2026-11-26';
const sources = {
  bakata: 'https://bakata.store/collections/all',
  dropi: 'https://app.dropi.co/dashboard/search',
  ecommerce: 'https://ccce.org.co/noticias/informe-trimestral-del-comercio-electronico-en-colombia-2025-i',
  commerce2025: 'https://ccce.org.co/wp-content/uploads/2017/06/V2-1-PUBLICO-INFORME-DE-CIERRE-2025.pdf',
  mercadoTrends: 'https://tendencias.mercadolibre.com.co/',
  mercadoKitchen: 'https://listado.mercadolibre.com.co/hogar-muebles/cocina',
  consumer: 'https://worldpanelbynumerator.com/insights/mas-alla-de-la-compra-nuevas-tendencias-del-consumidor-colombiano'
};

// These are research candidates, not supplier listings. A candidate must pass the
// supplier-validation gates before it becomes a WooCommerce product.
const groups = [
  ['Hogar y decoración','Organización y ambiente',[
    'Organizador modular para cajón','Caja organizadora transparente con tapa','Organizador bajo lavaplatos extensible','Estante esquinero de baño sin perforación','Repisa flotante con toallero','Cesto plegable para ropa','Bolsa de almacenamiento al vacío','Organizador de cables para escritorio','Lámpara de mesa recargable','Difusor de aroma sin agua','Humidificador ultrasónico compacto','Cepillo quitapelusas reutilizable'
  ]],
  ['Tecnología y gadgets','Accesorios cotidianos',[
    'Base plegable para portátil','Soporte magnético para celular de escritorio','Cargador rápido USB-C multipuerto','Cable USB-C trenzado de carga rápida','Organizador de cables magnético','Luz LED con sensor de movimiento','Mini aspiradora de escritorio recargable','Teclado inalámbrico compacto','Mouse inalámbrico silencioso','Soporte ajustable para celular de carro','Localizador Bluetooth para llaves','Cámara deportiva WiFi compacta'
  ]],
  ['Cocina','Preparación y organización',[
    'Dispensador de aceite antigoteo','Set de recipientes herméticos apilables','Organizador extensible para cubiertos','Tabla de picar plegable con colador','Termómetro digital para alimentos','Molde reutilizable para air fryer','Tapete de silicona para air fryer','Dispensador de huevos con rodamiento','Escurridor enrollable para lavaplatos','Cortador multifuncional de vegetales','Báscula digital de cocina','Set de utensilios de silicona'
  ]],
  ['Belleza y cuidado personal','Accesorios y organización',[
    'Organizador giratorio de cosméticos','Espejo de maquillaje con luz LED','Cepillo secador multifunción','Rodillo facial de hielo reutilizable','Vincha para rutina facial','Set de brochas de maquillaje','Neceser de viaje impermeable','Dispensador de jabón espumoso recargable','Cepillo masajeador de cuero cabelludo','Toalla turbante de microfibra','Organizador de maquillaje de viaje','Rizador de pestañas con repuestos'
  ]],
  ['Mascotas','Cuidado y enriquecimiento',[
    'Fuente de agua para mascotas','Tapete absorbente para mascota','Cepillo quitapelo para mascotas','Rodillo quitapelos reutilizable','Comedero lento para perro','Juguete dispensador de premios','Cama plegable para mascota','Arenero plegable para gato','Pala para arena de gato con soporte','Rascador compacto para gato'
  ]],
  ['Moda y accesorios','Uso diario',[
    'Bolso organizador para viaje','Cartera minimalista para tarjetas','Riñonera urbana impermeable','Gorra deportiva ajustable','Bufanda ligera multifunción','Organizador de joyas de viaje','Caja para relojes','Cepillo limpia zapatillas'
  ]],
  ['Deportes y bienestar','Accesorios no médicos',[
    'Botella térmica de acero inoxidable','Banda elástica de resistencia','Rodillo de masaje muscular','Tapete plegable para ejercicio','Toalla deportiva de microfibra','Canguro deportivo para correr','Soporte para celular de bicicleta','Cuerda de salto ajustable','Pelota de pilates','Mini ventilador portátil recargable'
  ]],
  ['Automotriz','Orden y conveniencia',[
    'Organizador de baúl plegable','Soporte magnético de celular para carro','Aspiradora portátil para carro','Compresor de aire portátil','Cargador de carro USB-C','Aromatizador inteligente para carro','Limpiaparabrisas de microfibra','Kit organizador para guantera','Cámara de reversa inalámbrica'
  ]],
  ['Herramientas y bricolaje','Reparación doméstica',[
    'Destornillador eléctrico recargable','Set de destornilladores de precisión','Cinta métrica láser compacta','Nivel láser compacto','Organizador portátil de tornillos','Set de ganchos adhesivos resistentes','Detector de cables y vigas','Linterna recargable impermeable','Kit de reparación doméstica compacto'
  ]]
];

const observedDropi = new Map([
  ['Repisa flotante con toallero',{ id:'2213796', supplier:'GIZMO COMPANY', original:'Set De 2 Repisas Flotantes Con Toallero' }],
  ['Cámara deportiva WiFi compacta',{ id:'347022', supplier:'JUAN CARLOS', original:'Camara 4k Deportiva Wifi Sumergible Mini' }],
  ['Linterna recargable impermeable',{ id:'1829011', supplier:'BGZ ONLINE', original:'Linterna Sumergible' }],
  ['Cargador de carro USB-C',{ id:'2187425', supplier:'TIENDA IMPOMAJO', original:'Carcador De Bateria 12v' }],
  ['Aromatizador inteligente para carro',{ id:null, supplier:null, original:'Aromatizador Inteligente para Carro con 3 Esencias', existingPrice:129900 }],
  ['Organizador giratorio de cosméticos',{ id:null, supplier:null, original:'Organizador de Cosméticos HX8849', existingPrice:69900 }],
  ['Estante esquinero de baño sin perforación',{ id:null, supplier:null, original:'Organizador Esquinero de Baño 2 Niveles con Ventosa', existingPrice:69900 }],
  ['Mini ventilador portátil recargable',{ id:null, supplier:null, original:'Mini Jet Turbo Portátil Recargable USB-C', existingPrice:89900 }],
  ['Dispensador de huevos con rodamiento',{ id:null, supplier:null, original:'Dúo Cocina Óptima: Dispensador de Huevos + Tabla Plegable', existingPrice:59900 }],
  ['Set de utensilios de silicona',{ id:null, supplier:null, original:'Set Cocina Eco Hogar de 6 Piezas', existingPrice:149900 }]
]);

const sourceFor = (category) => category === 'Cocina' ? sources.mercadoKitchen : sources.mercadoTrends;
const score = (name, category, isObserved) => {
  const visual = /LED|recargable|plegable|magnético|modular|giratorio|difusor|organizador|compacto|inalámbrico/i.test(name) ? 12 : 10;
  const logistics = /láser|compresor|cámara|eléctrico/i.test(name) ? 6 : 9;
  const demand = ['Tecnología y gadgets','Hogar y decoración','Cocina','Belleza y cuidado personal'].includes(category) ? 15 : 12;
  const differentiation = /organizador|plegable|modular|difusor|magnético|reutilizable/i.test(name) ? 8 : 6;
  const value = demand + 0 + visual + 11 + logistics + differentiation + 4;
  return { demand, profitability: 0, advertising: visual, qualityTrust: 11, logistics, differentiation, crossSell: 4, total: value, classification: value >= 75 ? 'Producto prioritario (provisional)' : 'Producto experimental (provisional)', isObserved };
};

let n = 0;
const candidates = groups.flatMap(([category, subcategory, names]) => names.map((name) => {
  n += 1;
  const observed = observedDropi.get(name);
  const priority = ['Hogar y decoración','Tecnología y gadgets','Cocina','Belleza y cuidado personal'].includes(category) ? 'alta' : ['Mascotas','Moda y accesorios','Deportes y bienestar'].includes(category) ? 'media' : 'secundaria';
  const existingPrice = observed?.existingPrice ?? null;
  const evidence = observed?.id
    ? [{ type:'dropi_catalog_observation', url:sources.dropi, date:generatedAt, detail:`Producto ${observed.id} y proveedor ${observed.supplier} visibles en el catálogo autenticado; precio y stock no expuestos.` }, { type:'market_discovery', url:sourceFor(category), date:generatedAt, detail:'Fuente pública de descubrimiento de categoría.' }]
    : [{ type:'market_discovery', url:sourceFor(category), date:generatedAt, detail:'Fuente pública de descubrimiento; no demuestra disponibilidad de un SKU de proveedor.' }, { type:'market_context', url:sources.ecommerce, date:generatedAt, detail:'La CCCE reporta Tecnología como categoría dinámica del comercio electrónico colombiano en 2025-I; la relevancia por categoría debe validarse por SKU.' }];
  return {
    internal_id:`BK-CAND-${String(n).padStart(3,'0')}`,
    provider_product_id: observed?.id ?? null,
    original_name: observed?.original ?? name,
    suggested_commercial_name:name,
    category, subcategory, commercial_priority:priority,
    supplier: observed?.supplier ?? null,
    supplier_source:'Dropi',
    description:`Candidato para resolver una tarea cotidiana dentro de ${subcategory.toLowerCase()}.`,
    benefits:['Utilidad práctica','Formato apto para contenido demostrativo','Posible venta cruzada dentro de la categoría'],
    technical_characteristics:null, variants:null,
    supplier_cost_cop:null, existing_bakata_price_cop:existingPrice, suggested_sale_price_cop:existingPrice,
    availability:observed?.id ? 'observado en catálogo Dropi; stock y precio pendientes' : 'pendiente de validación en Dropi',
    authorized_image_reference: existingPrice ? `${sources.bakata} (imagen publicada por Bakatá; no reutilizar fuera de su licencia)` : null,
    competitors:[{ marketplace:'Mercado Libre Colombia', search_url:`https://listado.mercadolibre.com.co/${encodeURIComponent(name.toLowerCase().replaceAll(' ','-'))}`, price_cop:null, checked_at:generatedAt, note:'Búsqueda de comparación; precio/SKU no capturados para evitar presentar estimaciones como datos.' }],
    demand_evidence:evidence,
    score:score(name,category,Boolean(observed?.id)),
    risks:[...(category==='Belleza y cuidado personal' ? ['Validar requisitos sanitarios, etiquetado y responsable antes de publicar.'] : []), ...(category==='Tecnología y gadgets' || category==='Automotriz' || category==='Herramientas y bricolaje' ? ['Validar seguridad eléctrica, garantía, compatibilidad y certificaciones aplicables.'] : []), 'No publicar sin costo, stock, fotografías autorizadas y ficha técnica verificadas.'],
    seo_keywords:[name.toLowerCase(), category.toLowerCase(), 'comprar online colombia'],
    complementary_products:[],
    source_urls:[...new Set(evidence.map(e=>e.url))], verified_at:generatedAt,
    validation_status:observed?.id ? 'supplier_listing_observed_pending_price_stock' : 'market_candidate_pending_dropi_match',
    publish_eligible:false
  };
}));

const byName = new Map(candidates.map(c=>[c.suggested_commercial_name,c]));
for (const c of candidates) c.complementary_products = candidates.filter(x=>x.category===c.category && x.internal_id!==c.internal_id).slice(0,3).map(x=>x.internal_id);
const topNames = ['Organizador modular para cajón','Repisa flotante con toallero','Luz LED con sensor de movimiento','Base plegable para portátil','Cámara deportiva WiFi compacta','Dispensador de aceite antigoteo','Molde reutilizable para air fryer','Organizador giratorio de cosméticos','Espejo de maquillaje con luz LED','Fuente de agua para mascotas','Aromatizador inteligente para carro','Organizador de baúl plegable','Set de destornilladores de precisión','Linterna recargable impermeable','Cargador de carro USB-C'];
const launch = topNames.map(name=>byName.get(name)).filter(Boolean).map(c=>({internal_id:c.internal_id,name:c.suggested_commercial_name,category:c.category,validation_status:c.validation_status,launch_gate:['Confirmar SKU y proveedor Dropi','Confirmar costo, stock y SLA','Comparar 3 ofertas vigentes','Validar imágenes/licencia y requisitos regulatorios','Aprobar precio con unit economics'].join('; ')}));

const taxonomy = { version:'1.0', generated_at:generatedAt, currency:'COP', categories:groups.map(([name,sub])=>({name,subcategory:sub,priority:['Hogar y decoración','Tecnología y gadgets','Cocina','Belleza y cuidado personal'].includes(name)?'alta':['Mascotas','Moda y accesorios','Deportes y bienestar'].includes(name)?'media':'secundaria', publication_gate:'supplier and commercial validation required'})) };
const supplierMapping = { generated_at:generatedAt, provider:'Dropi', access_notes:'No integration or credentials are stored in this repository. Observations below were made through the authorized UI and must be refreshed before sourcing.', mappings:[...observedDropi.entries()].filter(([,v])=>v.id).map(([name,v])=>({internal_candidate:byName.get(name).internal_id,dropi_product_id:v.id,supplier_name:v.supplier,original_name:v.original,observed_at:generatedAt,status:'observed_pending_cost_stock_and_media_validation'})) };
const rejected = [
  {name:'Laser Antihongos Para Unas Con Luz Led',provider:'DE COMPRAS',dropi_product_id:'1977564',reason:'Afirmación médica/no verificable; excluido.'},
  {name:'Nebulizador W302',provider:'CUBIMART',dropi_product_id:'1896546',reason:'Dispositivo de salud; excluido por riesgo regulatorio.'},
  {name:'Ritual Del Gel',provider:'FITNESSYBELLEZA',dropi_product_id:'774872',reason:'Descripción insuficiente y posible claim sensible; excluido.'},
  {name:'Gel Caliente De Sabores',provider:'DISTRIBUCIONES SORELL',dropi_product_id:'1863715',reason:'Producto íntimo/claim sensible; fuera del surtido inicial.'},
  {name:'Kit Biqfel 500ml Rino Spray Dorado',provider:'NS NATURALES',dropi_product_id:'2291528',reason:'Producto adulto y claim no verificable; fuera del surtido inicial.'}
];

const financialRows = candidates.map(c=>({internal_id:c.internal_id,name:c.suggested_commercial_name,supplier_cost_cop:'',suggested_sale_price_cop:c.suggested_sale_price_cop ?? '',logistics_cop:'',payment_fee_cop:'',tax_cop:'',returns_reserve_cop:'',estimated_cac_cop:'',gross_margin_cop:'',contribution_margin_cop:'',break_even_cac_cop:'',scenario_conservative:'INSUFFICIENT_DATA',scenario_base:'INSUFFICIENT_DATA',scenario_optimistic:'INSUFFICIENT_DATA',assumption_note:'No supplier cost, shipping quote, payment agreement, tax treatment or return history verified; calculations intentionally withheld.'}));
const cols = Object.keys(financialRows[0]);
const csv = (rows, headers) => [headers.join(','), ...rows.map(row=>headers.map(h=>`"${String(row[h] ?? '').replaceAll('"','""')}"`).join(','))].join('\n')+'\n';
const candidateCsvRows = candidates.map(c=>({internal_id:c.internal_id,provider_product_id:c.provider_product_id ?? '',original_name:c.original_name,suggested_commercial_name:c.suggested_commercial_name,category:c.category,subcategory:c.subcategory,supplier:c.supplier ?? '',availability:c.availability,supplier_cost_cop:'',suggested_sale_price_cop:c.suggested_sale_price_cop ?? '',score_total:c.score.total,classification:c.score.classification,validation_status:c.validation_status,source_urls:c.source_urls.join(' | '),verified_at:c.verified_at}));
const candidateHeaders = Object.keys(candidateCsvRows[0]);
const md = `# Investigación de catálogo Bakatá\n\n**Fecha:** ${generatedAt}. **Cobertura:** ${candidates.length} candidatos; ningún candidato es publicable todavía.\n\n## Resumen ejecutivo\n\n- **Mercado:** la CCCE reportó COP 27,3 billones y 131,6 millones de transacciones en 2025-I; Tecnología fue la categoría más dinámica. El cierre 2025 sitúa Tecnología en 17,3% del valor transado. Fuentes: [CCCE 2025-I](${sources.ecommerce}) y [CCCE cierre 2025](${sources.commerce2025}).\n- **Prioridad:** hogar, tecnología, cocina y belleza concentran 48 de los ${candidates.length} candidatos. La propuesta privilegia organización, conveniencia, demostración visual y bundles, no claims médicos.\n- **Top 15 de investigación:** ver \`launch-assortment.json\`. Son preselecciones, no aprobaciones de compra ni publicación.\n- **Evidencia Dropi:** se observaron 4 listados utilizables por interfaz autenticada: cámara 4K, repisas con toallero, linterna sumergible y cargador 12V. No se capturaron precio, costo ni stock.\n- **Bloqueo:** no hay conector Dropi/WooCommerce en este repositorio y la sesión del catálogo dejó de cargar durante la investigación. Por integridad de datos, el resto queda \`market_candidate_pending_dropi_match\`.\n\n## Puntuación\n\nLa puntuación es **provisional**. Rentabilidad recibe 0/25 hasta conocer costo, flete, comisión, impuesto, devoluciones y CAC; por ello ningún artículo alcanza Producto estrella. La evidencia y cada componente están en \`product-candidates.json\`.\n\n## Finanzas\n\n\`pricing-analysis.csv\` no calcula márgenes cuando faltan insumos verificables. Antes del lanzamiento, completar por SKU: costo Dropi, tarifa logística real, comisión pasarela, tratamiento tributario, reserva de devoluciones y CAC por canal. Luego: \`margen bruto = precio - costo - logística\`; \`margen de contribución = margen bruto - pagos - impuestos - devoluciones - CAC\`; \`CAC máximo de equilibrio = precio - costo - logística - pagos - impuestos - devoluciones\`.\n\n## Riesgos y decisiones\n\n1. No publicar ni sincronizar: esta investigación no cambia WooCommerce, inventario, pedidos ni precios.\n2. Excluir productos con claims médicos, dispositivos de salud y productos adultos/ambiguos: ver \`rejected-products.json\`.\n3. Confirmar derechos de imagen y ficha técnica antes de usar medios de proveedor.\n4. Mantener identificadores internos separados de identificadores de proveedor en \`supplier-mapping.json\`.\n5. Priorizar creativos demostrativos: antes/después funcional sin promesas no comprobadas, organización de espacio, receta corta, instalación o uso cotidiano.\n\n## Estrategia de precio\n\nNo se proponen precios nuevos sin costos. Los precios ya visibles en Bakatá se conservan solo como referencia histórica, no como recomendación. Tras validar costos, fijar precio por escenario conservador/base/optimista y exigir margen de contribución positivo después de CAC.\n`;

await mkdir(new URL('.', import.meta.url), { recursive:true });
await Promise.all([
  writeFile(new URL('./category-taxonomy.json', import.meta.url), JSON.stringify(taxonomy,null,2)+'\n'),
  writeFile(new URL('./product-candidates.json', import.meta.url), JSON.stringify({generated_at:generatedAt, currency:'COP', candidates},null,2)+'\n'),
  writeFile(new URL('./product-candidates.csv', import.meta.url), csv(candidateCsvRows,candidateHeaders)),
  writeFile(new URL('./pricing-analysis.csv', import.meta.url), csv(financialRows,cols)),
  writeFile(new URL('./launch-assortment.json', import.meta.url), JSON.stringify({generated_at:generatedAt, status:'research_preselection_not_publishable', candidates:launch},null,2)+'\n'),
  writeFile(new URL('./supplier-mapping.json', import.meta.url), JSON.stringify(supplierMapping,null,2)+'\n'),
  writeFile(new URL('./rejected-products.json', import.meta.url), JSON.stringify({generated_at:generatedAt, rejected},null,2)+'\n'),
  writeFile(new URL('./market-research.md', import.meta.url), md),
  writeFile(new URL('./README.md', import.meta.url), '# Catálogo comercial — investigación\n\nEste directorio contiene una preselección de investigación; no es una fuente de publicación ni de inventario.\n\n- `product-candidates.*`: 96 candidatos y trazabilidad de evidencia.\n- `supplier-mapping.json`: identificadores de proveedor observados, separados del identificador interno.\n- `pricing-analysis.csv`: plantilla financiera deliberadamente sin márgenes cuando faltan costos verificables.\n- `launch-assortment.json`: 15 artículos para validación prioritaria.\n- `rejected-products.json`: exclusiones de riesgo.\n\nRegenerar los archivos: `node research/catalog/build-catalog.mjs`. Antes de publicar un SKU, refrescar la validación de proveedor, costo, stock, logística, requisitos regulatorios y licencia de imágenes.\n')
]);
console.log(`Generated ${candidates.length} candidates.`);
