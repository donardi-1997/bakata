# Política E aprobada y piloto F autorizado condicionalmente

Fecha: 2026-12-09. Estado: **E aprobada por el operador; F autorizado con condiciones
que aún no se cumplen**. `activation=false`; no se ejecuta ninguna captura.

## 1. Política E aprobada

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

La aprobación es de **diseño**. La política del host sigue `approved=false` hasta
que se cumplan las condiciones de F y se registre con la referencia real.

## 2. Piloto F autorizado condicionalmente

Límites efectivos autorizados:

- **Una sola ventana.**
- Máximo **10 páginas**.
- Máximo **10 solicitudes totales, incluidos reintentos**.
- Inicio en la página 14, conservando el checkpoint de 13 páginas / 130 identidades.

Reglas: detenerse ante bloqueo, rate limiting, error de autenticación o
incumplimiento de integridad. Al finalizar se revoca la activación, se conservan
las evidencias y se presentan resultados. El censo recurrente G **no está
autorizado**.

## 3. Condiciones de la autorización

| Condición | Evidencia actual | Estado |
|---|---|---|
| Intervención técnica de A3 completada | No confirmada en este checkout | **Pendiente** |
| Identidad efectiva del runtime verificada | Manifiesto `80a3c10a…73bc`, `source_commit ee6bccc`; host `d92e0afb…` | Verificada |
| Aceptación formal y readmisión boot-install | Evidencia boot-install ligada al host anterior; sin regenerar | **Pendiente** |
| PKI | CA controlador hasta 2027-12-09; cliente hasta 2027-03-09; helper con hash exacto | Verificada |
| Aislamiento | WP monta el runtime compuesto en solo lectura; sin socket Docker ni volúmenes compartidos con el lector | Verificado por inspección |
| Proxy | Contratos y pruebas offline; sin verificación en vivo | Parcial |
| Watchdog | Contratos offline; sin ejecución en vivo | Parcial |
| Revocación | Perfil/ancla del lector y del controlador `enabled=false`; 0 schedules | Verificada |
| Política E registrada en el host | `approved=false`; falta la solicitud WP y las condiciones | **Pendiente** |
| Controles efectivos | Admisión del lector instalada; sin ventana ejecutada | Parcial |

## 4. Plan de ejecución cuando se cumplan las condiciones

1. Verificar de nuevo identidad de host, manifiesto, admisión y checkpoint.
2. Registrar la política E aprobada con `approval_ref` de la solicitud WP y
   `valid_until` ≤ 7 días.
3. Arrancar el servicio una vez y capturar la ventana autorizada (máximo 10 páginas).
4. Detenerse por cualquier regla de parada; no reintentar una página incierta.
5. Cerrar y verificar lector y egreso; revocar la activación.
6. Recolectar evidencias: estado JSON, auditoría, publicación WP, hashes, cero
   mutaciones WooCommerce, watchdog, y checkpoint final ≥ 13/130.

## 5. GO/NO-GO

| Fase | Estado | Motivo |
|---|---|---|
| E (registro en host) | NO-GO | Faltan condiciones de F y solicitud WP |
| F | **NO-GO** | A3, boot-install y registro de E pendientes |
| G | NO-GO | No autorizado |

`activation=false`; TEST intacto; sin solicitudes al proveedor; PROD sin cambios
fuera de las lecturas de verificación.
