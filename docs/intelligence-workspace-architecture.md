# Bakatá Intelligence — arquitectura de navegación consolidada

Estado: candidato de auditoría final, sin despliegue ni activación. Las etapas anteriores se integraron mediante #588, #592, #594, #599, #601, #602 y #603.

## Navegación

`AdminNavigation.php` es el registro de presentación compartido por el menú, las pestañas, el resumen y la pertenencia a la hoja de estilos. Conservamos las 14 rutas de WordPress, agrupadas en siete entradas visibles del menú para administradores con las capacidades correspondientes.

| Módulo | Sección | Slug | Capacidad |
| --- | --- | --- | --- |
| Resumen | Resumen | bakata-intelligence | manage_options |
| Productos | Catálogo | bakata-visible-catalog | manage_options |
| Productos | Captura | bakata-catalog-capture | manage_options |
| Productos | Evaluación | bakata-catalog-review | manage_options |
| Productos | Embudo / expediente | bakata-funnel | manage_options |
| Mercado | Competencia y precios | bakata-market | manage_options |
| Mercado | Alertas | bakata-alert-dashboard | manage_options |
| Marketing | Campañas y creatividades | bakata-marketing-center | manage_options |
| Marketing | Portafolio | bakata-marketing-portfolio | manage_options |
| Comercio | Decisiones | bakata-commercial-center | manage_options |
| Comercio | Operaciones | bakata-operational-center | manage_options |
| Comercio | WhatsApp | bakata-bcc-inbox | manage_woocommerce |
| Analítica | Medición y atribución | bakata-analytics | manage_options |
| Configuración | Integraciones | bakata-dropi-connection | manage_options |

El registro no autoriza acciones: cada callback conserva su guardia, sus handlers y sus nonces. El menú del operador WooCommerce permanece independiente de la compactación del administrador. Las rutas ajenas al registro (incluido BBA) no se eliminan.

## Responsabilidades y límites

- Productos: observaciones persistidas, captura y evaluación de archivo independiente. El expediente vincula evidencia a una observación identificada; una búsqueda no acredita equivalencia.
- Mercado: comparables publicados y alertas históricas tienen fuentes distintas. Los recuentos no se suman; los filtros afectan listas, no los KPI globales de publicación. Stock vencido/desconocido no equivale a cero.
- Marketing: evaluación publicada y portafolio; el enlace exige coincidencia de referencia de producto, experimento y SHA-256 de evaluación. CPA y ROAS excluyen pedidos no atribuidos a publicidad. No hay totales globales ni autorización de gasto.
- Comercio: recomendaciones históricas, escenarios presupuestarios y seguimiento de exportaciones del ledger; no son una reconciliación en vivo. Las búsquedas por referencia no prueban identidad. WhatsApp mantiene sus controles y privacidad.
- Analítica: agregados de eventos locales en ventanas de 7, 30 o 90 días; error de lectura no es cero. No se calcula conversión por cohorte, atribución global ni rentabilidad sin datos conciliados. WooCommerce sigue siendo fuente comercial. Configuración no acredita conexión.
- Configuración: integración Dropi y controles existentes; no amplía acceso ni habilita capturas.

## Componentes de presentación

Usar AdminCharts para cabecera, navegación, KPI, badges, colas y gráficos. Los formularios de filtros usan bk-filters y estilos responsivos compartidos; conservar los nombres de clase por módulo, los IDs, los parámetros GET y el alcance de cada filtro. Los formularios de mutación conservan POST y nonce. Usar details/summary nativos para información secundaria; las advertencias y decisiones críticas permanecen visibles. Las tablas anchas tienen contenedores de desplazamiento.

## Evidencia y aceptación

Los PR anteriores cuentan con Full CI exitoso antes de fusión. Este candidato añade pruebas de cabecera/hoja de estilos única, destino activo único, ajuste de navegación y objetivos táctiles móviles para las 14 rutas, y denegación a suscriptor para todas ellas. Los recorridos y aserciones preexistentes se conservan. Ejecutar Full CI sobre el SHA exacto de este PR antes de fusionar. La prueba automatizada no sustituye inspección visual de todas las pantallas en producción.

Pendientes fuera del alcance de reorganización: ingesta de navegador incompleta, atribución y rentabilidad global no conciliadas, habilitaciones y pruebas reales de integraciones, revisión de accesibilidad exhaustiva y despliegue autorizado. No se eliminan funcionalidades, no se modifican contratos de seguridad ni se habilitan proveedores.
