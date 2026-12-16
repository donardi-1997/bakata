# Bakatá Intelligence — Auditoría UI/UX en vivo (línea base v1)

Fecha: 2026-12-15 · Auditor: A3 · Método: navegador real (Browse/CDP) con la sesión
autenticada `bakata_admin` en PROD, navegación y filtros no destructivos.
Rama de trabajo: `feat/intelligence-ux-redesign` (desde `origin/main` `ba548fb6`).
Capturas antes: `docs/ux-audit-2026-12-15/*.jpg` (01–13; artefactos locales de
auditoría, no versionar datos comerciales reales en Git).

## Referencias visuales adoptadas como inspiración (no copia literal)

| Referencia | Patrón reutilizable | Adaptación Bakatá (solo datos reales) |
|---|---|---|
| Everbée (Product Analytics) | KPI strip superior, pestañas, tabla densa con checkbox, conteo "Showing X of Y", paginación | KPIs reales del catálogo observado + conteo/paginación explícitos en todas las tablas-series |
| Products (grid Shopify-like) | Sidebar de filtros agrupados con conteos, tarjetas de producto, ordenamiento visible | Filtros server-side sobre el catálogo guardado con conteos reales por faceta; vista tabla densa prioritaria (análisis), sin llamadas nuevas a Dropi |
| Mettra | KPIs densos por métrica, fila expandible con detalle, panel lateral de ficha con campos financieros | Ficha/drawer de producto con historial de observaciones; margen/costos solo si existen revisados, si no "No disponible" |
| VUSSENS (Category Analysis) | Gráfico por categoría + panel "insights" lateral + tarjetas de detalle por categoría | Distribución real por categoría/bodega (SVG server-rendered, sin dependencias); agregados derivados etiquetados como derivados |

## Hallazgos transversales (todas las pantallas)

1. **Aviso global roto visible:** en cada pantalla de Intelligence se muestra el
   aviso de Action Scheduler con el literal sin formatear `%1$d past-due actions
   found…`. Ruido técnico permanente que degrada la confianza. Origen: aviso de
   WooCommerce/Action Scheduler renderizado en wp-admin; corrección segura en
   nuestras pantallas (suprimir/filtro acotado a Intelligence) a coordinar en el Bloque 1.
2. **Consola:** errores repetidos ajenos a Intelligence — WooCommerce pide
   `mixins.scss` como stylesheet (MIME text/html) y `favicon.ico` responde 503.
   Preexistentes; se registran, no se atribuyen al rediseño.
3. **Cabecera pesada repetida:** banda verde de título (~180 px) + pestañas de
   módulo + pestañas de sección en cada pantalla. En portátil (1366×768) empuja
   los datos bajo el pliegue. Compactar en el sistema visual común.
4. **KPIs duplicados:** el trío «Productos observados / Observaciones guardadas /
   Última captura» se repite idéntico en Resumen y en Catálogo Dropi.
5. **Formato numérico inconsistente:** `9.957` y `10.240` con punto, pero
   `2358` y `7599` sin separador en la misma pantalla (Prioridades comerciales).

## Por módulo (evidencia: captura)

| # | Módulo | Estado real observado | Hallazgo UX principal |
|---|---|---|---|
| 01 | Resumen (`bakata-intelligence`) | KPIs reales: 9.957 productos, 10.240 observaciones, última captura 15/12/2026 11:45; Prioridades: 2358 por investigar / 7599 retenidos; Espacios de trabajo por grupo | Tarjetas de grupo (Mercado/Marketing) muy altas y vacías; Analítica huérfana en segunda fila; diagnóstico Dropify y laboratorio sintético visibles en portada (deben bajar a Configuración); sin cobertura del catálogo (995/1000 págs., 5 bloqueadas) pese a ser el dato del día |
| 02 | Catálogo Dropi (`bakata-visible-catalog`) | Filtros GET server-side (q, categoría exacta, bodega exacta, disponibilidad, orden) que funcionan (verificado: `bk_q=Perfume` → 50 filas); tabla 50/pág. con precio mostrado/sugerido, stock, diferencia, variación, captura; export hasta 10.000/8 MiB | Sin texto de conteo total ni «Mostrando X de Y»; categoría vacía en filas observadas se muestra como `/ / DIANA` sin explicación; «Ver historial» no abre ficha: filtra la misma tabla a 1 fila; botón de exportación protagonista antes que los filtros; sin limpiar filtros visible en la evidencia |
| 03 | Captura (`bakata-catalog-capture`) | Avance 99,58 % vs referencia; última observación 16:45:42Z; telemetría del coordinador vacía; bloque «Solicitud activa…» con Pausar/Cancelar | Confuso tras el cierre real (estado `done`, 995 págs.): sugiere actividad en curso. Debe mostrar terminado/faltantes (5 bloqueadas) en lenguaje claro, coordinado con A1 sin tocar lógica/grants/checkpoints |
| 04 | Revisión (`bakata-catalog-review`) | Flujo offline: exportar JSON (256 KiB) / cargar catálogo; estado vacío «Sin catálogo cargado» | Callejón sin salida para el propietario: ida y vuelta de archivos sin guía de origen |
| 05 | Embudo (`bakata-funnel`) | El más completo: resumen, motivos, investigación, ranking, política, filtros (texto/categoría/bodega/estado/stock/orden/motivo), tabla con selección y detalle expandible | Densidad alta sin jerarquía clara; headers de sección repetidos; falta conteo total visible en la evidencia |
| 06 | Mercado (`bakata-market`) | Una línea: «Publicación privada no habilitada.» | Página muerta |
| 07 | Alertas (`bakata-alert-dashboard`) | Flujo offline JSON; «Sin alertas cargadas» | Mismo callejón offline que Revisión |
| 08 | Marketing (`bakata-marketing-center`) | Solo lectura, evaluaciones históricas | Sin datos: estado vacío pobre |
| 09 | Portafolio (`bakata-marketing-portfolio`) | Una línea: «Publicación del portafolio no habilitada.» | Página muerta |
| 10 | Comercial (`bakata-commercial-center`) | Carga offline de vista JSON 15 min; «Sin vista comercial cargada» | Callejón offline |
| 11 | Operativo (`bakata-operational-center`) | Carga offline ICO JSON; «Sin vista operativa cargada» | Callejón offline |
| 12 | Conexión Dropi (`bakata-dropi-connection`) | Formulario de credencial deshabilitado por condiciones (HTTPS/errores/Secrets Manager) con campos visibles; «Probar conexión» deshabilitado | Estados deshabilitados sin explicación accionable en el propio control |
| 13 | Detalle de producto | Misma tabla filtrada a 1 producto, sin imagen ni atributos | No existe ficha de producto como tal (ver patrón Mettra) |

## Plan por bloques (cada uno: implementación → Playwright antes/después → `bci fast` → Full CI al cierre → merge)

1. **Sistema visual común + portada:** compactar cabecera/pestañas, corregir aviso
   global en nuestras pantallas, unificar formato numérico es-CO, KPIs reales en
   Resumen incluyendo cobertura de captura (958? no: 995/1000 págs. acreditadas =
   99,5 %, 5 bloqueadas etiquetadas), mover diagnóstico/laboratorio bajo
   Configuración, densificar tarjetas de Espacios de trabajo.
2. **Explorador de catálogo:** conteo «Mostrando X de Y», limpiar filtros, filtros
   con conteos reales por faceta (solo catálogo guardado), categoría vacía
   etiquetada honestamente, jerarquía: buscar/filtrar primero, exportar secundario.
3. **Ficha de producto (drawer):** historial y campos reales de la observación;
   derivados etiquetados; «no disponible» donde falte dato revisado.
4. **Experiencia de captura:** estado terminal claro, bloqueadas en lenguaje
   llano, progreso del rango vs cobertura global (solo presentación; A1 dueño de la lógica).
5. **Módulos vacíos/offline:** consolidar explicación y próximo paso útil por
   módulo (sin eliminar funcionalidades ni datos; coordinación A1/A2); eliminar
   páginas de una línea como destino final (que el menú no prometa lo que no hay).

## Validación transversal

Desktop 1920×1080 y 1366×768 (viewport real observado ≈1253×712), tablet/móvil en
bloques con layout, teclado en controles nuevos, estados vacío/error/carga,
filtros y paginación, consola sin errores nuevos introducidos.

## Síntesis de subagentes (inventario + arquitectura de información, 2026-12-15)

Confirmado en código además de en vivo: 14 rutas (`AdminNavigation::ROUTES`),
menú compactado a 7 destinos (primer slug por grupo), switcher de módulos y
pestañas por grupo inyectados por `AdminCharts::header()`; existe ya
`assets/intelligence-admin.css` compartido (con el bloque `.bk-intel` duplicado
en cascada) y charts SVG server-side sin JS. Sin JS en las páginas Intelligence
salvo las dos inyecciones en `dropi-products` (export/guardado y panel lector,
**congelados: no tocar** su lógica, binds, cooldown de 10 s ni polling).

Decisiones de IA adoptadas para el Bloque 1 (solo presentación):

- El **embudo** (trabajo central del propietario) pasa a encabezar el grupo
  visible **«Análisis y oportunidades»** (hoy está oculto como 4.ª pestaña de
  Productos): Embudo → Decisiones → Operaciones → Portafolio → Campañas.
- Grupo **«Catálogo»**: Catálogo Dropi · Captura de productos · Revisión de catálogo.
- Grupo **«Mercado y proveedores»**: Competencia y precios · Alertas de mercado.
- Grupo **«Datos y calidad»**: Analítica avanzada. **Configuración**: Conexión Dropi.
  **Conversaciones**: WhatsApp (capability `manage_woocommerce` intacta, fuera de grupos manage_options).
- Etiquetas de pestaña alineadas con los H1 reales; desaparecen «radar/centro»
  como destinos de navegación. **Ningún slug, callback, guard ni handler cambia.**
- No fusionar pantallas con procedencias distintas (catálogo persistido vs.
  captura vs. archivo offline vs. publicaciones): la simplificación es de
  navegación y jerarquía, no de código de paneles.

Deuda priorizada detectada (post-Bloque 1): paginación con total en Catálogo
(hoy sin conteo), chips de filtros activos + «Mostrando N de M», `scope`/`caption`
en tablas, `for/id` en formularios de costos/TrendRadar, mensajes de upload por
campo, selector de experimento en Campañas, y deduplicar el CSS `.bk-intel`.

## Síntesis de diseño, rendimiento y accesibilidad (tercer informe)

- **Ya existe sistema visual** (tokens `--bk-primary:#1F3A37`, `--bk-accent:#B86842`
  alineados con marca, `assets/intelligence-admin.css`, helpers `AdminCharts::header/navigation/kpis/charts`):
  no se crea identidad nueva; se consolida y se adopta en todas las pantallas.
- **Deuda principal:** el CSS son dos generaciones apiladas (legacy 1–239 y
  workspace 240–498) que se pisan (max-width, thead, header, foco). Bloque futuro:
  fusionar en una sola generación y purgar `.bk-switch*`/`.bk-mode-pill` sin uso.
- **Unificar helpers** en `AdminCharts`: `emptyState()`, `notice()`, estado de
  publicación (hoy repetido en 8 paneles) y `money()` (duplicado ×5). Vacío siempre
  `.bk-empty-state` en tarjeta (hoy hay `<h2>` sueltos y silencios en Mercado/Marketing).
- **Tablas:** sustituir `style="overflow-x:auto"` inline por `.bk-scroll`,
  `scope`/`caption` obligatorios, regiones scrolleables alcanzables por teclado.
- **Accesibilidad:** `<progress>` con `aria-labelledby` (no `<label for>`),
  `aria-label` en selects de TrendRadar, reservar `role="status"` a resultados
  de filtro/POST (no a estados estáticos al cargar). Contrastes actuales AA;
  terracota solo en rellenos/bordes/foco, nunca como texto.
- **Rendimiento (4 GB):** cero JS en páginas Intelligence y gráficos SVG
  server-side (correcto, mantener). Riesgos reales: N+1 del Embudo
  (~40 queries extra/render acotado a 20 filas), agregados sin caché de
  `summary()`/`observedOverview()` sobre la tabla del catálogo (con
  `max_statement_time=1` como freno) y la vista de calidad (≤10.001 payloads,
  solo bajo demanda). Sin paginación en snapshots pero con topes pequeños.
- **Piloto lector (`dropi-products`):** paleta paralela propia; **congelado**
  (sus tests fijan colores RGB y animaciones). Su mapeo a tokens exige
  coordinación con A1 y actualizar `qa/session-catalog-pilot.mjs`; no va en bloques tempranos.

> v3: auditoría en vivo + inventario + IA/navegación + diseño/rendimiento.
> Bloque 1 (navegación) en implementación delegada; siguientes bloques:
> sistema CSS/helpers, tablas/filtros del catálogo, ficha de producto,
> experiencia de captura (con A1) y consolidación de módulos vacíos/offline.

## Acreditación post-despliegue Gen3 (2026-12-15, A3)

Release vivo: `ddb7315a…-8a4793b1…` (journal `succeeded` 18:18:34Z; candidato
erróneo `af851a74` cancelado en prepare antes del swap — latch intacto).
Bloques UX desplegados: 1–9 (#709, #710, #711, #712, #715, #717, #719, #721, #723).
El Bloque 10 (#725) quedó mergeado tras el despliegue y viaja en el siguiente compuesto.

- **Infra (una pasada):** `/tmp/post-swap-verify.sh` PASS — `verify()` OK,
  fingerprint `CatalogProxy.php` `c3a53a96…` en host, mounts RO/PKI, redes
  `172.19.0.3`+`172.30.246.3`, servicios activos, gateway dual healthy, sondas
  Dropi 401 / Mercado Pago 403 `errno=0`, credencial errónea con fallo esperado.
- **Visual (Browser, sesión `bakata_admin`, solo lectura):** Resumen con la
  navegación nueva y 4.º KPI «Avance vs referencia 99,60 %»; Catálogo con
  «Mostrando 1–50 de 9.959 productos · Página 1 de 200»; ficha de historial con
  KPIs reales de la observación más reciente; Captura con badge «Solicitud de
  censo: Activa». Consola sin errores nuevos (solo Woo `mixins.scss`/favicon
  preexistentes). Capturas `after-01..04.jpg` locales junto a este informe
  (no versionar: datos comerciales reales).
- **Resto visible en el después** (corregido en el Bloque 10, pendiente de
  desplegar): estiramiento de tarjetas de workspace y aviso literal `%1$d` de
  Action Scheduler en cada pantalla (supresión acotada a Intelligence).

## Acreditación post-despliegue Gen5 (2026-12-15, A3)

Release vivo: `db61e5b0…-93fddb83…` (journal `succeeded` 2026-12-15T22:06:54Z).
Contiene #733 (reescritura HTTP de categorías), #729, Bloques UX 1–13 y
Control #730/#732.

- **Infra (una pasada post-swap, A3 22:17Z):** `verify()` del adapter exit 0;
  fingerprint de `CatalogProxy.php`
  `c3a53a96bf10d8dd3464673759f7613d5aea4995711a9d50873bc3fa46db1ffc` en
  `db61e5b0` y en vivo; hashes en vivo de `CategoryNameMapper.php`
  (`ecf2d4aedfbf3c36fe960b2271d404b966f86e0bc74b9dee6567b64203090994`) y
  `DropifyCategoryNameFilter.php`
  (`bb09bbb820d6c727950974a8bf6e91a855d49169ce49737e44bbf2fa8b243d25`)
  coinciden con `db61e5b0` (reescritura #733 desplegada; vendor
  `hook_count=0` por diseño); mounts RO del release Gen5, redes
  `172.19.0.3`+`172.30.246.3`; servicios nginx/docker/containerd/
  wp-proxy/commerce-proxy activos; HTTP 8080=301, login=200, admin=302;
  gateway dual healthy (dropi+mercadopago ok), sets de nft poblados;
  credencial errónea falla cerrado; sondas en vivo Dropi 401 `errno=0` /
  Mercado Pago 403 `errno=0`. La primera sección `readlink` del script
  imprimió vacía como `ubuntu` (permisos); el fingerprint se confirmó con
  `sudo` y la pasada se completó.
- **Visual (Browser, Chrome real, solo lectura, 5 páginas PASS):** sin
  redirección a login, literal `%1$d` ausente del contenido principal en
  todas, sin errores de consola tras la carga. Dashboard / Resumen
  ejecutivo con KPIs «Productos observados», «Observaciones guardadas»,
  «Última captura 15/12/2026 13:25» y «Avance vs referencia», y
  «Consulta UTC 2026-12-15T22:22:57Z»; Catálogo con «Mostrando 1–50 de
  9.988 productos · Página 1 de 200» y filtros etiquetados; Captura con
  badge «Solicitud de censo: Activa», su frase de no confirmación y
  «Última observación UTC 2026-12-15T18:25:30Z»; Mercado muestra la línea
  de publicación deshabilitada (sin `<h3>`, badge «Automático no
  habilitado»); las tres subsecciones del Embudo («Ranking observado»,
  «Política de recomendación comercial», «Embudo comercial observado»)
  muestran «Publicación automática no habilitada.» — el formato de tarjeta
  tabular llega con el Bloque 14.
- **Contraste de categorías A4 (Chrome, 22:13Z): PASS.** Categorías
  1247/1248, conjuntos ID==nombre idénticos 10/10 filas; incidente cerrado.
  Causa raíz: vendor sin hook → reescritura en capa HTTP (#733).
- **Mergeado, no desplegado:** Bloque 14 (#735, `c804c684`) + fix de stdout
  del wrapper (#736, `801551d9`) en `main`, con despachos Full CI
  autoritativos exitosos (runs 49665750935 SHA `e9fc3892` y 49666415523
  SHA `6d117a26`, intento 1); wrapper del host reinstalado con pin
  `534470592534ae2014d56094572a7a613b9b0bcf530c8e78a86abd8442804601`
  (697B, 0755; staged-hash + rename atómico + guard verificados; backup
  del wrapper anterior conservado). Acreditación en vivo del Bloque 14
  pendiente del despacho Gen6 por A2 desde un SHA definitivo que contenga
  `c804c684`.
- **Capturas:** acreditación solo textual, sin imágenes versionadas (los
  datos comerciales reales quedan fuera de Git), como en Gen3.

## Acreditación post-despliegue Gen6 (2026-12-15, A3)

Release vivo: `c804c684…-5fb07f3f…` (journal `succeeded` 2026-12-15T23:15:21Z,
migración `backward-compatible`, previous Gen5). Despacho ops-deploy
run 49671690177 contra `c804c684` exacto (BPR 49671216050, artefacto
16940974599); staged verificado en solo lectura antes del swap.

- **Infra (una pasada post-swap, A3 23:15Z):** `verify()` del adapter
  exit 0; fingerprint `CatalogProxy.php`
  `c3a53a96bf10d8dd3464673759f7613d5aea4995711a9d50873bc3fa46db1ffc`
  actual = esperado; mounts RO del release Gen6 + PKI commerce, redes
  `172.19.0.3`+`172.30.246.3`; servicios activos; HTTP 8080=301, login=200,
  admin=302; gateway dual healthy con sets poblados; credencial errónea
  falla cerrado; sondas Dropi 401 `errno=0` / Mercado Pago 403 `errno=0`.
  Primera pasada completa sin artefactos de permisos (corrida con
  sudo/env en una sola vez).
- **Visual Bloque 14 (Browser, Chrome real, solo lectura, 10/10 PASS):**
  tarjetas de estado vacío compartidas en vivo con textos exactos —
  Mercado «Publicación privada no habilitada» + «La publicación de
  mercado no está habilitada en esta instalación. No se muestran
  comparables simulados.» y enlace al embudo; Campañas y Portafolio con
  sus variantes de marketing/experimentos; las tres subsecciones del
  Embudo (`#bk-commercial-funnel`, `#bk-recommendation-policy`,
  `#bk-observed-ranking`) con «Publicación automática no habilitada» +
  «Esta publicación automática no está habilitada en esta instalación.
  El catálogo observado de esta página sigue disponible.»; Alertas y
  Operaciones en modo offline en vivo («Sin alertas cargadas» /
  «Sin vista operativa cargada» + frase de exportación temporal) y
  Decisiones («Sin vista comercial cargada» + frase análoga). Las
  variantes automáticas de Alertas/Operaciones no se mostraron en vivo
  (modo offline vigente); quedan cubiertas por QA del merge. Consola
  solo con los preexistentes de WooCommerce (`mixins.scss`) y favicon en
  las páginas capturadas.
- **Regresiones Gen5:** dashboard sin literal `%1$d` y con frescura
  («Última captura 15/12/2026 17:58», «Consulta UTC» dinámica); Catálogo
  «Mostrando 1–50 de 9.988 productos · Página 1 de 200»; Captura con
  badge «Solicitud de censo: Activa» (sin tocar controles).
- **Infra de release:** el swap corrió ya con el wrapper nuevo del host
  (publisher a stderr, pin `53447059…` reconfirmado por A2 al despachar);
  cierre Gen6 + ledger a cargo de A2. Con esto, los Bloques UX 1–14
  están desplegados y acreditados end-to-end en PROD.

## Acreditación etapas 1–2: Gen7–Gen13 (2026-12-16, A3)

- **Etapa 1 persistida y acreditada end-to-end:** tras tres fallos
  discriminados en `prodUpsert` (aborto wpdb por charset `ascii` de tabla
  mixta, bypass `check_current_query` no-op por `wpdb::__set`, y alias de
  fila rechazado por MariaDB 11.4 — `VALUES()` inocente), la tabla se
  migró a utf8mb4 homogéneo con ALTER reversible en vacía (GO expreso
  A2) y la corrida única completó 9.988/9.988 filas: aptos 372,
  en observación 8.876, descartados temporales 740
  (`prequal-1.1.0`, umbrales provisionales). Browser Gen11/Gen12 PASS:
  KPIs y colas exactos, detalle con motivos verificables (fix
  `array_map('strval',…)` del PR #753), paginación, filtro negativo y
  móvil sin overflow; sin regresiones en el resto del embudo.
- **Etapa 2 poblada y auditada (Gen13):** store de A4 (#757) + UI de
  presentación (#755, solo lectura de outputs del store, sin recálculo)
  desplegados; corrida única sobre los 372 aptos: 13 capas Pareto
  (74/87/72/53/37/24/12/4/2/2/1/2/2), BOS disponible 372/372/372,
  gates sin configurar honestos y rentabilidad 0 calculadas / 372 con
  datos insuficientes (sin costes del operador declarados: la UI
  muestra «Pendiente», nunca cifras inventadas). Auditoría Browser
  poblada PASS (KPIs, colas, detalle por escenarios, desglose, calidad
  de datos, consola limpia). La verificación previa en sandbox aislado
  con fixtures sintéticos etiquetados también fue PASS.
- **Portafolio:** sin cambios por estas etapas; sigue en su estado
  deshabilitado verificado en vivo (la lane de publicación no está
  instalada en PROD). Su población requiere la publicación de A2 y,
  para rentabilidad numérica, los parámetros de coste del operador.
- **Fase A:** sigue NO-GO antes de A6.2, con HOLD vigente; la
  acreditación de su ventana queda para la secuencia del bundle
  revisado (transición inerte + corte PKI) cuando A1/A2 la abran.
