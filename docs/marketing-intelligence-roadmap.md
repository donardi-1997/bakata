# MKT — Inteligencia de marketing y publicidad

Fecha: 2026-11-29 (Colombia). Estado: diseño inicial para revisión; no habilita ejecución ni gasto.

## Propósito y frontera

Convertir productos priorizados en experimentos publicitarios medibles y reconciliables, manteniendo el control financiero y comercial de IC/ICO. La publicidad es una fuente de evidencia, no la autoridad para determinar utilidades, ventas entregadas, autorización o cambios de estado. No duplicar IC-01 (economía), IC-02 (portafolio), IC-05 (aprendizaje), IC-06 (decisión), ni ICO-02/03/04/05/06/07 (presupuesto, evidencia, ventas, evaluación, ciclo y centro operativo).

Trabajar desde main en feat/marketing-intelligence. No tocar la rama openCode, infra/research-aws, despliegues ni recursos AWS. Sin credenciales, campañas, píxeles, red externa, publicación o gasto en las primeras etapas. No importar PII, identificadores de clic, cookies, direcciones IP, URL completas con query libre ni IDs crudos de compradores. Los identificadores seudónimos se tratan como datos protegidos.

## Alternativas y decisión propuesta

1. Integrar directamente APIs de Meta, TikTok y Google: reduce captura manual pero requiere credenciales, revisión de permisos, costes y contratos que aún no están validados.
2. Usar primero contratos locales de atribución y medición independientes de plataforma, luego adaptadores de solo lectura: mantiene el piloto verificable y desacoplado, con una fase inicial sin datos vivos.
3. Depender exclusivamente de hojas de cálculo/plataformas: es rápido pero pierde reconciliación reproducible con el ledger y facilita la doble contabilización.

Se propone 2. Meta como candidato inicial, sin asumir que es el canal elegido ni abrir una cuenta. El proveedor, la política de atribución, los límites de riesgo y el presupuesto real requieren decisión explícita antes de su uso.

## Flujo previsto

Producto y experimento revisados en ICO -> registro de variante y campaña -> enlace con etiquetas UTM controladas -> estadísticas de plataforma por ventana cerrada -> conciliación de pedidos y costes ICO-04 -> medición de aprendizaje -> recomendación IC-06 y decisión humana ICO-06.

Cada registro une product_ref, experiment_ref y campaign_ref mediante referencias opacas. El ledger ICO conserva la autoridad sobre reservas y liquidaciones. MKT conserva referencias de campaña y evidencias, nunca otro saldo. Un informe MKT no equivale a aprobación de publicación ni prueba de que una venta fue causada por un anuncio.

## Etapas y criterios de aceptación

### MKT-01 — Identidad y atribución de campañas (siguiente implementación)

- Contrato Python puro, determinista, sin SDK, compatible con referencias IC/ICO y datos sintéticos.
- Manifest por experimento: versión de esquema, referencias de producto/experimento/campaña/variante, plataforma explícita, ventana UTC semiabierta, modelo y ventana de atribución revisados. Estado de registro no representa una campaña activa.
- Taxonomía UTM limitada: source, medium, campaign, content; valores ASCII opacos acotados; no PII, no click IDs, sin textos comerciales libres; codificación URL canónica. El enlace de destino se incorpora solo tras validación de host exacto, HTTPS, ausencia de usuario/contraseña, puerto no estándar, fragmentos y query no revisada. No seguir enlaces ni hacer peticiones.
- Rechazar campos desconocidos, duplicados, referencias malformadas, fechas ambiguas, ventanas no positivas, tipos booleanos/nulos inesperados, tamaños excesivos y mezclas de plataforma/modelo. Los identificadores deben poder distinguir variantes y evitar colisión dentro del mismo registro; no garantizar unicidad global sin persistencia.
- Validar ida/vuelta, determinismo, límites, diferencias por variante, intentos de contaminación de URL, y que dos campañas de una misma plataforma no compartan accidentalmente atribución en el manifiesto. Tests unittest, CI de Python existente; salida sin efectos externos y flags explícitos de no autorización.
- No construir un recolector web ni persistencia de visitas en esta etapa. Entregable: módulo, tests y documentación. Sin activar producción.

### MKT-02 — Evidencia de rendimiento de anuncios

- Importador offline de informes por plataforma/campaña/variante, intervalo cerrado y modelo/ventana conocidos; referencias de fuente y digest canónico. Moneda COP y centavos enteros (si el origen no es COP, bloquear hasta definir política de conversión); impresiones, clics y gasto no negativos; distinguir ausente de cero.
- No sumar ventanas solapadas ni duplicados; comprobar alineación con MKT-01. Totales reconciliables con fuente; rechazar cambios ambiguos y no inventar métricas faltantes.
- Calcular CTR, CPC y CPM como razones exactas o nulo si denominador cero. Conversiones reportadas por plataformas no equivalen a pedidos confirmados; no agregar conversiones multicanal como personas únicas.
- Criterio: fixtures de distintos canales, cero impresiones/clics, gasto sin pedidos, duplicados, solapamiento, revisión y reimportación idempotente. Sin APIs.

### MKT-03 — Cohortes y conciliación con WooCommerce

- Diseñar enlace de atribución de primera parte con consentimiento/política aprobados y privacidad por defecto. No registrar visitantes hasta que se apruebe el diseño, finalidad, retención y mecanismo de consentimiento.
- Exportación de pedidos revisados mediante ICO-04, preservando HMAC y deduplicación de ventas/settlement existentes; ningún identificador de cliente sale del entorno autorizado.
- Atribución determinista explícita, ventana y regla de precedencia; separar tráfico no atribuido, ambiguo, orgánico y pagado. Nunca inferir causalidad. Reconciliar cobertura, pedidos colocados, entregados retenidos, fallidos y devueltos. Mantener incompatibilidades de ICO-04 (40 órdenes, single-unit, parciales no soportados) visibles; no fraccionar cohortes para evadir límites.
- Criterio: pruebas de atribución doble, pedidos fuera de ventana, devoluciones, contraentrega, pendientes, ausencia de consentimiento y gasto con cero órdenes; conservar integridad del ledger.

### MKT-04 — Evaluación de campañas y creatividad

- Medir CPA colocado, CPA retenido, tasa de entrega/retención, ROAS bruto/neto según definición explícita y contribución real tras ad spend, costes y devoluciones; distinguir ingresos atribuidos de ingresos cobrados.
- Reutilizar IC-01/05/06 con evidencia madura, tamaños de muestra y horizonte de devolución; no declarar ganadores con datos incompletos ni comparar cohortes no equivalentes. CPA/ROAS nulos cuando no están definidos. Mostrar incertidumbre, no generar predicciones sin validación.
- Evaluar hipótesis por creatividad/variante; registrar decisiones humanas y referencias de evidencia. No modificar campañas automáticamente.
- Criterio: reconciliación exacta con ICO, falsos ganadores por devoluciones y muestras pequeñas, y ninguna autorización de gasto.

### MKT-05 — Centro de marketing privado

- Vista de administrador integrada en WordPress mediante proyección privada del patrón ICO-07; sin API pública, secretos, PII, links sensibles ni escritura de campañas.
- Vista de campañas/variantes, resultados, cobertura, antigüedad, desviaciones y recomendaciones. Fuente, revisión y fecha visibles; fallo cerrado ante snapshot inválido/obsoleto.
- Criterio: pruebas de capacidades, CSRF donde corresponda, render, contrato Python/PHP y frescura; no activación en producción.

### MKT-06 — Adaptadores publicitarios de solo lectura

- Evaluar plataforma inicial y permisos mínimos, APIs oficiales, límites, paginación, caducidad y aislamiento. Contratos y fixtures primero. No usar scraping ni acceder sin autorización.
- Separar costes de datos y publicidad, mantener secretos fuera de repositorio/logs; importar métricas sin modificar campañas.
- Criterio: simulación, reconciliación, rate limits, paginación, revocación, fallos parciales y revisión de seguridad. Prueba real solo con autorización explícita.

### MKT-07 — Piloto y automatización supervisada

- Primer piloto de hasta cinco productos como propuesta, sujeto a selección, presupuesto, políticas, logística, creatividades y tracking aprobados.
- Reserva ICO previa, límites de campaña y cuenta en proveedor, verificación humana de lanzamiento y cierre. Guardas de frescura, idempotencia, concurrencia, cancelación y alerta. No confundir recomendaciones ni presupuestos locales con capacidad efectiva de parar anuncios.
- No automatizar escalamiento ni publicación antes de una revisión específica de permisos/controles y prueba extremo a extremo. No usar gasto de investigación AWS como presupuesto publicitario.
- Criterio: compra, entrega, madurez, conciliación, gasto real y decisión registrada de principio a fin; evidencia y manual de rollback.

## Definiciones de medición

- CTR = clics / impresiones; CPC = gasto / clics; CPM = 1000 * gasto / impresiones.
- CPA colocado = gasto / pedidos atribuidos colocados; CPA retenido = gasto / pedidos atribuidos retenidos tras ventana madura.
- ROAS bruto = ingreso bruto atribuido / gasto; ROAS retenido = ingreso retenido atribuido / gasto. Identificar qué ingresos y qué periodo se usan. ROAS no es rentabilidad.
- Contribución realizada = ingreso retenido - costes netos por pedido - gasto publicitario - costes fijos de prueba. Los costes de envío fallido y devolución se contabilizan una sola vez.
- Denominadores cero => no definido, no cero ni infinito. No duplicar pedidos entre experimentos. Sin resultados maduros se muestra estado pendiente y no recomendación de escalado.

## Puertas de aceptación global

Tests unitarios, integración y evidencia CI antes de fusión; solo datos sintéticos inicialmente. Ninguna activación de campañas, cambios de presupuesto, compra, producto, captura de tráfico real o cambios de infraestructura en este bloque sin autorización específica. Revisión de privacidad, modelos, autorización de spend y controles de proveedor antes del piloto. Mantener operable el centro IC/ICO actual. Documentar límites, migraciones y rollback antes de activar cada fase.

## Estado

- [ ] MKT-05A flujo sin JSON manual: almacén SQLite de revisiones, publicador directo y timer opt-in implementados; CI, integración de productores y activación pendientes. Ver [flujo](marketing-review-workflow.md).

- [x] Diseño del bloque y mapa de dependencias IC/ICO.
- [x] MKT-01 contrato y seis pruebas unitarias; CI acumulativo superado (46339880861). Ver [contrato](marketing-attribution.md).
- [x] MKT-02 métricas offline y siete pruebas nuevas; CI acumulativo superado (46341313867). Ver [contrato](marketing-metrics.md).
- [x] MKT-03 proyección offline de ventas ICO-04 revisadas; seis pruebas de integración, CI superado (46342355794). Ver [contrato](marketing-reconciliation.md).
- [x] MKT-04 evaluación descriptiva por campaña/variante; cinco pruebas de integración, CI superado (46343370428). Ver [contrato](marketing-evaluation.md).
- [x] MKT-05 centro privado de un experimento, publicador one-shot y contrato Python/PHP; CI superado (46344501159). Ver [contrato](marketing-center.md).
- [ ] MKT-06 adaptadores: implementación inicial Meta fixture-only y siete pruebas, CI superado (46345665287); transporte real y revisión de proveedor pendientes. Ver [contrato](marketing-meta-adapter.md).
- [ ] MKT-07 piloto: puerta de revisión offline y seis pruebas de integración añadidas, CI pendiente. Piloto real NO-GO. Ver [contrato y runbook](marketing-pilot.md).

Referencias internas: docs/campaign-economics.md, docs/experiment-portfolio.md, docs/experiment-learning.md, docs/commercial-action.md, docs/operational-experiment-budget.md, docs/operational-experiment-evidence.md, docs/operational-experiment-sales.md, docs/operational-product-lifecycle.md, docs/operational-publication.md.
