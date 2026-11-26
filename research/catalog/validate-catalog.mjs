import { readFile, writeFile } from 'node:fs/promises';

const root = new URL('.', import.meta.url);
const readJson = async (name) => JSON.parse(await readFile(new URL(name, root), 'utf8'));
const reportDate = '2026-11-26';
const prohibited = /antihongos|nebulizador|gel caliente|rino spray|sexual|cura|tratamiento/i;

const catalog = await readJson('product-candidates.json');
const taxonomy = await readJson('category-taxonomy.json');
const supplierMapping = await readJson('supplier-mapping.json');
const launch = await readJson('launch-assortment.json');
const required = ['internal_id','original_name','suggested_commercial_name','category','availability','demand_evidence','score','risks','validation_status','source_urls'];
const errors = [];
const ids = new Set();

for (const item of catalog.candidates) {
  for (const key of required) if (item[key] === undefined || item[key] === null || item[key] === '') errors.push(`${item.internal_id}: missing ${key}`);
  if (ids.has(item.internal_id)) errors.push(`${item.internal_id}: duplicate internal ID`);
  ids.add(item.internal_id);
  if (!taxonomy.categories.some(category => category.name === item.category)) errors.push(`${item.internal_id}: category not in taxonomy`);
  if (!Array.isArray(item.source_urls) || item.source_urls.length === 0) errors.push(`${item.internal_id}: missing source URL`);
  if (item.publish_eligible !== false) errors.push(`${item.internal_id}: must not be publishable`);
  if (prohibited.test(item.original_name) || prohibited.test(item.suggested_commercial_name)) errors.push(`${item.internal_id}: prohibited product remained in catalogue`);
}
if (catalog.candidates.length < 80 || catalog.candidates.length > 120) errors.push(`candidate count ${catalog.candidates.length} outside requested range`);
for (const item of launch.candidates) if (!ids.has(item.internal_id)) errors.push(`${item.internal_id}: launch item absent from candidates`);
for (const mapping of supplierMapping.mappings) {
  const item = catalog.candidates.find(candidate => candidate.internal_id === mapping.internal_candidate);
  if (!item || item.provider_product_id !== mapping.dropi_product_id) errors.push(`${mapping.internal_candidate}: invalid supplier mapping`);
}

// Strict shortlist: supplier listing was actually observed in the authorised Dropi UI,
// and the product does not fall into an excluded regulatory/safety class. This is not a
// stock, cost, quality, or publication validation.
const shortlist = catalog.candidates.filter(item =>
  item.provider_product_id &&
  item.validation_status === 'supplier_listing_observed_pending_price_stock' &&
  !prohibited.test(item.original_name) &&
  !prohibited.test(item.suggested_commercial_name)
).map(item => ({
  internal_id: item.internal_id,
  dropi_product_id: item.provider_product_id,
  supplier: item.supplier,
  original_name: item.original_name,
  suggested_commercial_name: item.suggested_commercial_name,
  category: item.category,
  evidence: item.demand_evidence.filter(evidence => evidence.type === 'dropi_catalog_observation'),
  validation_state: 'supplier_listing_observed_only',
  publication_blockers: ['Current Dropi stock not revalidated', 'Supplier cost missing', 'SLA and delivery coverage missing', 'Technical specification and warranty missing', 'Image licence missing', 'Competitive price comparison missing'],
  publish_eligible: false
}));

const result = {
  validated_at: reportDate,
  method: 'Schema, taxonomy, reference integrity, safety exclusion, and strict supplier-observation filtering. No supplier API, price, inventory, or purchase action was performed.',
  totals: { candidates_reviewed: catalog.candidates.length, supplier_mappings_reviewed: supplierMapping.mappings.length, strict_shortlist: shortlist.length, errors: errors.length },
  errors,
  shortlist,
  decision: 'Do not publish. Advance only the strict shortlist to manual supplier, finance, quality, media-rights, and competition validation.'
};

const report = `# Validación y filtrado del catálogo\n\n**Fecha:** ${reportDate}\n\n## Resultado\n\n- Candidatos revisados: **${catalog.candidates.length}**\n- Mapeos de proveedor revisados: **${supplierMapping.mappings.length}**\n- Errores de integridad: **${errors.length}**\n- Lista corta estricta: **${shortlist.length}**\n\nLa lista corta no constituye aprobación de compra ni publicación. Cada producto fue visto anteriormente en el catálogo autenticado de Dropi, pero no se pudo volver a cargar la sesión para refrescar stock, precio o condiciones.\n\n## Productos que pasan el filtro estricto\n\n${shortlist.map(item => `- **${item.suggested_commercial_name}** (${item.internal_id}; Dropi ${item.dropi_product_id}; ${item.supplier}). Bloqueado hasta validar costo, stock, SLA, especificación, garantía, imágenes y competencia.`).join('\n')}\n\n## Resultado del resto\n\nLos demás candidatos quedan en \`market_candidate_pending_dropi_match\`: cuentan con evidencia de descubrimiento de mercado, pero no con una coincidencia verificable con un SKU y proveedor de Dropi. Por ello se eliminan de la lista de lanzamiento y no deben recibir puntuación final de rentabilidad ni precio de venta.\n\n## Comprobaciones ejecutadas\n\n1. Entre 80 y 120 candidatos.\n2. Campos obligatorios, IDs internos únicos, taxonomía y URLs de evidencia.\n3. Integridad de mapeos observados de Dropi.\n4. Ningún candidato habilitado para publicación.\n5. Exclusión de términos de productos médicos, íntimos o de claim sensible.\n\n## Bloqueo\n\nEl catálogo de Dropi no cargó de nuevo durante esta validación. No se eludió el acceso ni se invocaron endpoints no autorizados. Para continuar, abrir Catálogo en la sesión de Dropi y validar cada SKU de la lista corta manualmente.`;

await writeFile(new URL('validated-product-shortlist.json', root), JSON.stringify(result, null, 2) + '\n');
await writeFile(new URL('launch-assortment.json', root), JSON.stringify({
  validated_at: reportDate,
  status: 'strict_supplier_observation_filter_not_publishable',
  notes: 'Replaces the unvalidated research preselection after validation. Supplier observation alone does not validate stock, cost, quality, media rights, or publication eligibility.',
  candidates: shortlist
}, null, 2) + '\n');
await writeFile(new URL('validation-report.md', root), report + '\n');
if (errors.length) {
  console.error(errors.join('\n'));
  process.exitCode = 1;
} else {
  console.log(`Validation passed; strict shortlist: ${shortlist.length}.`);
}
