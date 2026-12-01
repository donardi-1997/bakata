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
- `assets/intelligence-admin.css`: estilos acotados a `.bk-intel`, colores de la identidad Bakatá (verde #1F3A37, terracota #B86842, marfil), foco visible, `prefers-reduced-motion` y `forced-colors`. Se carga solo en las páginas de `AdminPanel::PAGES`, con versión por fecha de modificación.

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
