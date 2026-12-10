# Política E y solicitud del piloto F

Fecha: 2026-12-09. Estado: **límites de diseño aprobados; activación NO aprobada**.
`activation=false`. No se realizan solicitudes al proveedor.

## 1. Registro de diseño de la política E

| Límite | Valor aprobado |
|---|---|
| Modo | `initial` |
| Tienda | `1` |
| Intervalo entre ventanas | `300` s |
| Páginas por ventana | `10` (hasta 100 filas) |
| Solicitudes por día UTC | `300` |
| Presupuesto total de la ronda | `1500` |
| Meta de identidades | `10000` |
| Techo de páginas | `1200` |
| Vigencia máxima | `7` días |
| `approval_ref` | Referencia `catalog-<32 hex>` de la solicitud WP |

Política en `infra/research-worker/catalog-census-policy.census.example.json`
(`approved=false` hasta la aprobación real).

### Requisitos para activar E

1. Aceptación formal del runtime compuesto con A3 e identidad efectiva.
2. Admisión boot-install regenerada para el host vigente.
3. Configuración root del controlador (proveedor `18.119.227.107`, imágenes por digest, octeto de red).
4. Admisión del lector ligada al manifiesto compuesto.
5. Solicitud WP vigente de un actor con capacidad.
6. Archivo de política `approved=true` con `approval_ref` igual a la solicitud y `valid_until` ≤ 7 días.
7. Pruebas de aislamiento, watchdog, revocación, pausa, reanudación, recuperación e idempotencia en verde para el SHA exacto.

### Revocación

Pausa/cancelación desde WP; deshabilitar perfil y trust anchor; schedules del watchdog; intents de parada de emergencia; expiración de la política; parada del servicio y cierre de egreso en `finally`.

## 2. Solicitud del piloto F

**Objetivo:** demostrar una captura real, acotada y verificable reanudando desde la página 14 con el checkpoint de 13 páginas / 130 identidades intacto.

| Parámetro | Solicitud |
|---|---|
| Ventanas | 1 ventana inicial de hasta 10 páginas; tras pausa verificada, opcionalmente 1 segunda ventana |
| Solicitudes máximas | `20` |
| Duración máxima | `2` horas desde la primera reserva |
| Inicio | página 14, continuando el checkpoint adoptado |
| Cancelación | No se ejecuta «Cancelar»: es final para la solicitud y bloquearía G |
| Presupuesto | El cargado por la política E; sin reservas adicionales |

### Evidencias que se recogerán

- Estado JSON del coordinador antes y después: páginas, identidades, siguiente página, stock desconocido, errores, inciertos, duplicados.
- Auditoría del archivo puente y hashes de página.
- Publicación verificada en WordPress con lectura de identidades, tiempos y digests.
- Cero mutaciones en WooCommerce (productos, pedidos, inventario, configuración).
- Cero consultas fuera del endpoint autorizado; watchdog armado y leído antes de habilitar.
- Perfil/ancla deshabilitados y schedules propios eliminados al cierre; egreso cerrado.
- Checkpoint final ≥ 13 páginas / 130 identidades, sin pérdida.

### Reglas de parada

Página terminal observada, meta, techo de página, presupuesto total o diario, expiración, página incierta, error de publicación, deriva de identidad/archivo, fallo de watchdog o cierre de egreso, o pausa/cancelación del operador. Una página incierta se reconcilia; nunca se reintenta ni se salta.

### Rollback

Pausa → reconciliación de la ventana activa → cierre verificado del lector y egreso. El checkpoint y el archivo se conservan; no se reinicia el presupuesto. Los recursos del piloto se retiran en `finally`.

### Autorización solicitada

> «AUTORIZO EL PILOTO F ACOTADO: una ventana inicial de hasta 10 páginas desde la página 14 y, tras pausa verificada, una segunda ventana opcional, con máximo 20 solicitudes, 2 horas, política E aprobada, admisión boot-install vigente y las reglas de parada anteriores.»

## 3. Censo G

Autorización independiente y posterior. Solo si F cierra sin anomalías, con la misma política, hasta página terminal, meta, techo, presupuesto o expiración. No se deriva de este documento.

## 4. Primeros productos

Estado actual sobre las 130 identidades recuperadas: **0 candidatos con evidencia suficiente**. Todas están bloqueadas por stock desconocido (130/130) y por insumos de rentabilidad faltantes (precio de venta, costo de proveedor, envío, comisiones, publicidad). No se fuerza ningún resultado.

Para pasar a 30 candidatos evaluables hace falta, por producto: stock reportado, precio de venta, costo de proveedor, envío, fijos, reserva de devoluciones, comisión, publicidad y los cinco scores revisados (demanda, competencia, proveedor, logística, publicidad). Con esa evidencia, el embudo `bakata-commercial-funnel-v1` produce margen de contribución, CPA máximo, precio de equilibrio, sensibilidad y banda.

## 5. GO/NO-GO

| Fase | Estado | Bloqueo |
|---|---|---|
| E | NO-GO | Bootstrap runtime, política sin aprobar, sin solicitud WP |
| F | NO-GO | E sin aprobar |
| G | NO-GO | F sin ejecutar |
| Primeros 30 productos | 0/30 | Datos comerciales faltantes |
