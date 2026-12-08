# Bakatá Intelligence — sistema visual y diagramas

Fecha: 2026-12-01. Alcance: solo presentación en wp-admin; no cambia contratos, permisos, nonces ni flujos de datos.

## Componentes

- `src/Intelligence/AdminCharts.php`: gráficos generados en el servidor, sin JavaScript ni peticiones externas.
  - `bars()`: barras horizontales como lista HTML (legibles a cualquier ancho).
  - `ranges()`: SVG de rangos mínimo · mediana · máximo con eje en COP compacto.
  - `donut()`: SVG de anillo con leyenda y porcentajes.
  - `flow()`: diagrama de etapas como lista ordenada HTML (se reparte en varias filas).
  - `kpis()`, `badge()`, `header()` (incluye `wp-header-end` para que WordPress ubique los avisos debajo de la cabecera).
  Todo el texto se escapa dentro de la clase. Los SVG llevan `role="img"`, `<title>`, `<desc>` y una tabla oculta para lectores de pantalla; los gráficos HTML son legibles de forma nativa.
- `assets/intelligence-admin.css`: estilos acotados a `.bk-intel`, colores de la identidad Bakatá (verde #1F3A37, terracota #B86842, marfil), foco visible, `prefers-reduced-motion` y `forced-colors`. Se carga solo en las páginas de `AdminNavigation::contains()`, con versión por fecha de modificación.

## Diagramas por panel

| Panel | Visualización |
|---|---|
| Portada (Bakatá Intelligence) | Tarjetas de módulo con estado real de cada publicación; diagrama del flujo de inteligencia comercial (fuentes → emparejamiento → precio → costos Dropi → margen/CPA → paneles) que marca en rojo lo bloqueado; anillo de estados y barras de puntos de la vista previa. |
| Radar de mercado | KPIs (candidatos, con precio, fuentes, coincidencias, con costos), barras de estado de decisión, anillo de competencia, rangos de precio por candidato; tabla limitada a candidatos con evidencia y lista desplegable del resto; fuentes no utilizadas con motivo. |
| Revisión de catálogo | Anillo de stock reportado. |
| Radar comercial | Anillo por estado y barras por prioridad (de la página cargada). |
| Centro comercial | Barras de recomendaciones por acción y del presupuesto experimental modelado. |
| Centro operativo | Diagrama del ciclo de vida con productos por etapa, barras por estado y gasto experimental. |
| Marketing (centro y portafolio) | Cabecera y estilo común. |

## Verificación

- `scripts/test-admin-charts.php` (en CI): escape de HTML hostil, proporciones, descarte de datos inválidos, accesibilidad SVG, marcado bien formado e IDs únicos.
- Cadenas de contrato de todos los paneles y lint PHP sin cambios de comportamiento.
- Revisión en navegador local (8081) con datos reales del radar de mercado y fixtures de CI en los demás paneles: 0 errores de consola; la QA conserva `table.widefat` y los encabezados que verifica.

## Workspace UX (2026-12-06)

La navegación compartida agrupa los 11 paneles por flujo: descubrir, decidir y operar, crecer y medir. La página activa se identifica por texto y `aria-current="page"`; no requiere JavaScript. Se mantiene el menú de WordPress y las URLs existentes. La portada incorpora el embudo y analítica, y diferencia explícitamente la vista previa simulada de los candidatos reales.

Los tokens de marca permanecen; se ajustan jerarquía, densidad, grids adaptables, formularios, foco, tablas, gráficos, estados vacíos y controles de conversación. La hoja se carga solo en las páginas existentes. Las tablas con contenedor conservan desplazamiento horizontal en pantallas pequeñas; no se ocultan columnas. Los gráficos de rangos conservan ancho mínimo para no reducir las etiquetas a tamaños ilegibles.

Validación propuesta: test PHP de navegación y escape; prueba Playwright de 11 enlaces, estado activo y ancho móvil a 390 px; capturas en el reporte de CI. Revisar visualmente todos los módulos con datos representativos antes de promover. No cambia permisos, nonces, contratos, datos, ni operaciones comerciales.

### Resumen ejecutivo y catálogo (BIUX-03/04)

La portada presenta tres KPIs del archivo local (identidades distintas, observaciones y última captura en Colombia). Un fallo de lectura no se representa como cero. Se prioriza un enlace a catálogo o embudo según existan observaciones, sin consultas externas. La vista de catálogo permite elegir tabla o tarjetas, conserva filtros y paginación de 50 registros y ofrece acceso a investigación e historial. No hay imágenes en el contrato visible-v1; no se inventan ni se cargan recursos remotos. Se mantienen precio y stock como observaciones, no costos, disponibilidad garantizada ni moneda certificada. El embudo añade conteos de la página separados del total filtrado. Validación visual y de tarjetas con datos representativos pendiente.

### Expediente de producto (BIUX-06)

La vista de investigación existente concentra el producto, proveedor, categoría, bodega, precios observados, stock, captura colombiana, historial, bloqueos legibles, referencias manuales e investigación IA. Los conteos distinguen la observación actual (fecha y digest exactos) de otras observaciones. Los costos, margen, CPA y demanda permanecen sin verificar; no se generan estimaciones ni se modifican las autorizaciones. Se mantienen los formularios, nonces, rutas y contratos. Se añade prueba de escape, vínculo exacto de evidencia y ausencia de aprobación comercial en la prueba de persistencia desechable.

### Decisiones y alertas (BIUX-07)

Radar comercial: accesos por prioridad y estado, conteos limitados a la página archivada y resultados filtrados, badges semánticos y limpieza de filtros. Centro comercial: accesos por recomendación histórica, cola explícita de conflictos, filtro combinable y aviso de no proceder. Las colas son enlaces GET de solo lectura, no autorizaciones. Se mantienen procedencia, motivos, presupuesto modelado, restricciones y formularios existentes. Pruebas de escape/semántica y navegación de filtros en CI; revisión visual pendiente.

### Marketing y experimentación (BIUX-08)

El centro de marketing muestra gasto, contribución total, CPA y ROAS retenidos (estos dos últimos calculados únicamente con atribución pagada), desglose de resultados de pedidos y costos, y filtros de campañas/creatividades. El portafolio muestra cobertura y distribución de recomendaciones, con filtros por canal y recomendación sin agregar costos entre experimentos. El centro operativo destaca capacidad de gasto y pérdida e incidentes del presupuesto histórico. No se declaran ganadores, no se activan campañas ni se aprueban presupuestos. Pruebas de contratos y filtros añadidas; la revisión visual de publicaciones activas queda pendiente.

### Conversaciones IA (BIUX-09)

Bandeja BCC con lista de conversaciones y expediente seleccionado, filtros conservados al abrir chats, navegación por secciones, historial acotado y controles explícitos de modo/asignación. El modo pausado y los estados desconocidos no se presentan como IA. La cola de supervisión indica modo configurado, no actividad confirmada; distingue fallo de lectura de una cola vacía. Se mantienen límites existentes, identidades enmascaradas, nonces, capacidades, políticas de consentimiento y envío. No se incorpora envío manual ni nuevos endpoints. Se añaden contratos para presentación de modos; falta revisión visual con conversaciones representativas.

### Monitor de agentes BBA (BIUX-10, alcance histórico)

Se amplía el plugin independiente BBA con KPIs de informes importados, estados de revisión, última ejecución sintética, solicitudes/tokens, trazas disponibles y tarjetas de los 12 roles. Costos sin conciliar; no se infiere actividad en vivo. Historial filtrable y paginado de 25 registros, con formularios de revisión existentes. Enlace desde Intelligence si el plugin está activo. Sin nuevos endpoints, credenciales, invocaciones AWS ni modificación de autorizaciones. Sigue pendiente una proyección autorizada de ejecución y scheduler en vivo y validación visual.

### Embudo interactivo (BIUX-05, segunda iteración)

Colas por elegibilidad conservan filtros; enlaces al expediente y regreso conservan criterios y página en navegación GET. El listado muestra estados de investigación vinculados al digest y captura exactos, con consultas por lote de hasta 20 candidatos y 20 intentos. Se diferencia solicitud no enviada, intento reservado sin confirmar, finalizado pendiente de revisión, incierto, sin solicitud y lectura no disponible. Conteos exclusivos de la página mostrada. Se valida el digest de observaciones consultadas. Sin dispatch, reintentos ni nuevas acciones comerciales. La conservación de filtros tras POST no forma parte de esta iteración.

### Validación integral (BIUX-11, primera iteración)

El workflow de administración paralelo y su variante serial siembran fixtures exclusivamente en WordPress/MariaDB desechables, con guardas WP-CLI, entorno CI y host local. Playwright comprueba permisos de suscriptor, tabla/tarjetas, historial, filtro de embudo, expediente con solicitud registrada y retorno de filtros, conversación pausada, escape de texto, ausencia de cambios automáticos por onchange, foco y rechazo de POST sin nonce. Capturas móvil de catálogo/expediente/BCC y escritorio BCC se incluyen en el artefacto existente. Sin llamadas externas, mensajes reales ni escrituras WooCommerce. Pendientes: confirmar CI del head, inspeccionar capturas y cubrir publicaciones activas de marketing/BBA.

Primera ejecución de BIUX-11: Dropify panel PASS; Foundation presentó dos fallos: BSUID sintético inválido y digest del workflow no actualizado. Se corrige el fixture al formato permitido y se actualiza exclusivamente el digest del manifiesto BCI después de comprobar que el cambio del workflow se limita a dos comandos de preparación local idénticos en ambas variantes; sin eliminar comprobaciones.

Segunda iteración BIUX-11: CI afcf9e0f verde (8 aprobados, 7 seriales omitidos), revisión de las nueve capturas del artefacto 16001561932; navegación móvil compactada preservando objetivos de 44px. Integración de main a0dc78b7 verificada mediante árbol de tres vías sin archivos compartidos. Pruebas nuevas de marketing y BBA montan proyecciones sintéticas de solo lectura en el Compose desechable del job; se adapta únicamente la fecha de publicación del fixture y se recalcula el hash de portafolio. Informe BBA sintético histórico de aceptación validado mediante contrato existente. No se modifican rutas, flags, datos ni servicios de producción. La nueva ejecución requiere confirmación.

Corrección de CI fa5fa9ff: el fixture original tiene madurez 2026-12-22, posterior al 2026-12-06; reemplazar solo as_of invalidaba la relación mature_on <= as_of. Se trasladan conjuntamente las fechas sintéticas de la proyección y se recalcula el hash de portafolio. Se añade comprobación de ambos lectores bajo UID 33 y captura previa a las aserciones de marketing. Las reglas reales de madurez, frescura y autorización permanecen intactas. No se ejecutó deploy: Foundation falló en browser_admin. Preflight AWS de solo lectura confirmó host productivo saludable, HEAD 49f338d4, checkout limpio y ausencia de marcador de release.

Revisión final c39fcfe7: Foundation y Dropify PASS, 15 capturas disponibles (artefacto 16002337033). La captura BBA móvil excedió 390px (538px reales), aunque las tarjetas cabían. Se encapsulan las cuatro tablas en regiones desplazables y enfocables, se acotan los controles y se añade comprobación de overflow de la página completa. La corrección debe pasar CI antes de promoción; el plugin BBA sigue siendo un panel QA de informes sintéticos, no se activa automáticamente en producción.


### Registro de navegación consolidado

`AdminNavigation.php` contiene una sola tabla de 12 slugs, con grupos y etiquetas de cabecera, metadatos de los 10 destinos comerciales, indicador de consulta directa y lector de publicación cuando aplica. `AdminCharts::navigation()`, `AdminPanel::overview()` y la selección del CSS en bakata-core.php consumen esta tabla; no mantener listas paralelas. El inicio y la conexión Dropi se excluyen del grid comercial, no de la navegación. BCC conserva su excepción de estilos y sus permisos. Se mantienen títulos, orden, URLs, lectores, capacidades, registro de WordPress y acciones POST existentes. No es un router ni una fuente de autorización. Añadir una ruta exige registrar su callback/guard en WordPress y actualizar el contrato de pruebas. Pruebas PHP de conjunto, unicidad, metadata y página activa, y browser de paridad de destinos y estilos.


### Consolidación de lectura de publicaciones privadas

Los ocho lectores de archivos comparten `PrivatePublicationReader` para stat, tipo regular, rechazo de enlaces simbólicos y duros, modo de archivo (máscara 0027), tamaño, mtime, lectura acotada y cierre. Cada wrapper conserva su ruta fija, flag, límite de bytes y edad, decodificador y política de contenido. Mercado/alertas validan fecha de exportación con tolerancia existente de 300 segundos; operaciones/marketing/portafolio requieren día UTC de mtime y consulta; rentabilidad conserva la expiración de dossier; BIF conserva su contrato sintético, OutOfRangeException como stale y respuesta sin published_at. Resto conserva published_at y los cuatro estados. No cambia el límite de ocho días de Mercado, no acredita vigencia de precios individuales. No cambia publicación, mounts, permisos, fallback manual ni transporte HMAC de CommercialCenterIngest. El helper presupone el mismo directorio privado y productor confiable que los wrappers originales; no es una auditoría de carreras filesystem ni una frontera nueva de autorización. Tests existentes se conservan y se agregan límites exactos, fallos sin datos, fecha UTC y compatibilidad de respuesta BIF.
