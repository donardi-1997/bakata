# Validación y filtrado del catálogo

**Fecha:** 2026-11-26

## Resultado

- Candidatos revisados: **94**
- Mapeos de proveedor revisados: **4**
- Errores de integridad: **0**
- Lista corta estricta: **4**

La lista corta no constituye aprobación de compra ni publicación. Cada producto fue visto anteriormente en el catálogo autenticado de Dropi, pero no se pudo volver a cargar la sesión para refrescar stock, precio o condiciones.

## Productos que pasan el filtro estricto

- **Repisa flotante con toallero** (BK-CAND-005; Dropi 2213796; GIZMO COMPANY). Bloqueado hasta validar costo, stock, SLA, especificación, garantía, imágenes y competencia.
- **Cámara deportiva WiFi compacta** (BK-CAND-024; Dropi 347022; JUAN CARLOS). Bloqueado hasta validar costo, stock, SLA, especificación, garantía, imágenes y competencia.
- **Cargador de carro USB-C** (BK-CAND-081; Dropi 2187425; TIENDA IMPOMAJO). Bloqueado hasta validar costo, stock, SLA, especificación, garantía, imágenes y competencia.
- **Linterna recargable impermeable** (BK-CAND-093; Dropi 1829011; BGZ ONLINE). Bloqueado hasta validar costo, stock, SLA, especificación, garantía, imágenes y competencia.

## Resultado del resto

Los demás candidatos quedan en `market_candidate_pending_dropi_match`: cuentan con evidencia de descubrimiento de mercado, pero no con una coincidencia verificable con un SKU y proveedor de Dropi. Por ello se eliminan de la lista de lanzamiento y no deben recibir puntuación final de rentabilidad ni precio de venta.

## Comprobaciones ejecutadas

1. Entre 80 y 120 candidatos.
2. Campos obligatorios, IDs internos únicos, taxonomía y URLs de evidencia.
3. Integridad de mapeos observados de Dropi.
4. Ningún candidato habilitado para publicación.
5. Exclusión de términos de productos médicos, íntimos o de claim sensible.

## Bloqueo

El catálogo de Dropi no cargó de nuevo durante esta validación. No se eludió el acceso ni se invocaron endpoints no autorizados. Para continuar, abrir Catálogo en la sesión de Dropi y validar cada SKU de la lista corta manualmente.
