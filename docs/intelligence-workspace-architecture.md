# Bakatá Intelligence — arquitectura de navegación consolidada

Estado: candidato de auditoría final, sin despliegue ni activación. Las etapas anteriores se integraron mediante #588, #592, #594, #599, #601, #602 y #603.

## Navegación

`AdminNavigation.php` es el registro de presentación compartido por el menú, las pestañas, el resumen y la pertenencia a la hoja de estilos. Conservamos las 14 rutas de WordPress, agrupadas en siete destinos visibles del menú: Resumen, Catálogo, Análisis y oportunidades, Mercado y proveedores, Datos y calidad, Configuración y Conversaciones. El primer destino de cada grupo es la entrada visible del menú; el orden del registro determina ese destino.

| Módulo | Sección | Slug | Capacidad |
| --- | --- | --- | --- |
| Resumen | Resumen | bakata-intelligence | manage_options |
| Catálogo | Catálogo Dropi | bakata-visible-catalog | manage_options |
| Catálogo | Captura de productos | bakata-catalog-capture | manage_options |
| Catálogo | Revisión de catálogo | bakata-catalog-review | manage_options |
| Análisis y oportunidades | Embudo de inteligencia | bakata-funnel | manage_options |
| Análisis y oportunidades | Decisiones comerciales | bakata-commercial-center | manage_options |
| Análisis y oportunidades | Operaciones comerciales | bakata-operational-center | manage_options |
| Análisis y oportunidades | Portafolio de marketing | bakata-marketing-portfolio | manage_options |
| Análisis y oportunidades | Campañas y creatividades | bakata-marketing-center | manage_options |
| Mercado y proveedores | Competencia y precios | bakata-market | manage_options |
| Mercado y proveedores | Alertas de mercado | bakata-alert-dashboard | manage_options |
| Datos y calidad | Analítica avanzada | bakata-analytics | manage_options |
| Configuración | Conexión Dropi | bakata-dropi-connection | manage_options |
| Conversaciones | WhatsApp | bakata-bcc-inbox | manage_woocommerce |

Detrás de cada destino del menú están las rutas de su grupo, en este orden: Catálogo abre `bakata-visible-catalog`; Análisis y oportunidades abre primero el embudo (`bakata-funnel`) y reúne además decisiones, operaciones, portafolio y campañas; Mercado y proveedores abre `bakata-market`; Datos y calidad contiene la analítica; Configuración contiene la conexión Dropi; y Conversaciones contiene WhatsApp. En la página de inicio, las tarjetas de espacios de trabajo excluyen Resumen y Configuración (workspace null) y aparecen en el orden Catálogo, Análisis, Mercado, Datos y calidad y Conversaciones.

Esta reorganización es solo de presentación: cambian el grupo visible, la etiqueta y el espacio de trabajo de cada ruta y el orden de las entradas. No cambian slugs, callbacks, registro de menús, capabilities, guardias, handlers `admin_post`/AJAX/REST ni la lógica de datos de ninguna página.

El registro no autoriza acciones: cada callback conserva su guardia, sus handlers y sus nonces. El menú del operador WooCommerce (`manage_woocommerce`) sigue viendo únicamente Conversaciones en la navegación de cabecera. Las rutas ajenas al registro (incluido BBA) no se eliminan.

## Responsabilidades y límites

- Resumen: resumen ejecutivo y prioridades sobre el catálogo local observado, con accesos a los módulos existentes; no es una medición de ventas ni de rentabilidad.
- Catálogo: observaciones persistidas, captura de productos y revisión de catálogo; la revisión presenta la captura archivada y la rentabilidad vinculada.
- Análisis y oportunidades: el embudo vincula evidencia a una observación identificada en candidatos y expedientes reales; una búsqueda no acredita equivalencia. Decisiones comerciales y operaciones comerciales presentan recomendaciones históricas, escenarios presupuestarios y seguimiento de exportaciones del ledger; no son una reconciliación en vivo y las búsquedas por referencia no prueban identidad. La evaluación de marketing publicada y el portafolio exigen coincidencia de referencia de producto, experimento y SHA-256 de evaluación; CPA y ROAS excluyen pedidos no atribuidos a publicidad. No hay totales globales ni autorización de gasto.
- Mercado y proveedores: comparables publicados y alertas históricas tienen fuentes distintas. Los recuentos no se suman; los filtros afectan listas, no los KPI globales de publicación. Stock vencido/desconocido no equivale a cero.
- Datos y calidad: agregados de eventos locales en ventanas de 7, 30 o 90 días; error de lectura no es cero. No se calcula conversión por cohorte, atribución global ni rentabilidad sin datos conciliados. WooCommerce sigue siendo fuente comercial. Configuración no acredita conexión.
- Configuración: integración Dropi y controles existentes; no amplía acceso ni habilita capturas.
- Conversaciones: WhatsApp mantiene sus controles y privacidad.

## Componentes de presentación

Usar AdminCharts para cabecera, navegación, KPI, badges, colas y gráficos. Los formularios de filtros usan bk-filters y estilos responsivos compartidos; conservar los nombres de clase por módulo, los IDs, los parámetros GET y el alcance de cada filtro. Los formularios de mutación conservan POST y nonce. Usar details/summary nativos para información secundaria; las advertencias y decisiones críticas permanecen visibles. Las tablas anchas tienen contenedores de desplazamiento.

## Evidencia y aceptación

Los PR anteriores cuentan con Full CI exitoso antes de fusión. Este candidato añade pruebas de cabecera/hoja de estilos única, destino activo único, ajuste de navegación y objetivos táctiles móviles para las 14 rutas, y denegación a suscriptor para todas ellas. Los recorridos y aserciones preexistentes se conservan. Ejecutar Full CI sobre el SHA exacto de este PR antes de fusionar. La prueba automatizada no sustituye inspección visual de todas las pantallas en producción.

Pendientes fuera del alcance de reorganización: ingesta de navegador incompleta, atribución y rentabilidad global no conciliadas, habilitaciones y pruebas reales de integraciones, revisión de accesibilidad exhaustiva y despliegue autorizado. No se eliminan funcionalidades, no se modifican contratos de seguridad ni se habilitan proveedores.
