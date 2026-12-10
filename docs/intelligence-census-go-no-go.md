# Censo Dropi - criterios GO/NO-GO para E, F y G

Fecha: 2026-12-09. Estado: preparación. No activa nada; `activation=false`.

## Precondiciones comunes

| Requisito | Evidencia actual | Estado |
|---|---|---|
| Host vigente con registro root-only | `production-host.json` (`ip-172-26-0-229`, `i-04f32e2a1ed50a915`, SSM `mi-071156ed6317fad48`) | Cumplido |
| Runtime inmutable instalado inactivo | `CENSUS_INACTIVE_INSTALL_PASS`, release `787f79d…`, paquete `fac4b82a…76dc` | Cumplido |
| PKI del controlador | CA hasta 2027-12-09; cliente hasta 2027-03-09 | Cumplido |
| Stack IAM del controlador | Perfil y anchor `enabled=false`; política única | Cumplido |
| Imágenes worker/database/proxy | Cargadas por digest (`49e9ca9b…`, `f459edd2…`, `988d5854…`) | Cumplido local; ECR pendiente |
| Configuración root del controlador | Validada: proveedor `18.119.227.107`, octeto 240 | Cumplido |
| Checkpoint histórico | 13 páginas, 130 identidades, siguiente 14, 3 ventanas | Cumplido |
| Admisión del lector (runtime compuesto) | `reader-admission.json` ligada a `80a3c10a…`, 7 días | Cumplido |
| Admisión boot-install del host | Evidencia recuperada ligada al host anterior | **Pendiente** |
| Política E aprobada | `approved=false` | **Pendiente** |
| Solicitud WP vigente | `catalog-<32 hex>` con actor y caducidad | **Pendiente** |
| Piloto/F/G | No ejecutados | **No autorizado** |

## Fase E - activación de la política

### Límites efectivos

- Endpoint único `POST https://api.dropi.co/integrations/products/index`; IP fija `18.119.227.107`; proxy dedicado, sin redirecciones ni otros puertos.
- Ventana: `min(now+270 s, valid_until)`; máximo 10 páginas de 10 filas; pausa mínima 10 s.
- Presupuesto: 300 solicitudes/día UTC, 1500 acumuladas, techo página 1200, meta 10.000 identidades.
- Parada: página terminal, meta, techo, presupuesto, tope diario, expiración, página incierta, error de publicación, deriva de identidad, fallo de watchdog o cierre de egreso, pausa/cancelación desde WP.

### Criterios GO

1. Admisión boot-install regenerada y verificada en PROD con la identidad comercial final.
2. Reconciler del runtime compuesto estable: `reader-admission.json` válida contra el manifiesto activo.
3. Imágenes presentes por digest y, si se exige publicación, disponibles en ECR con escaneo revisado.
4. Política root con `approved=true`, `approval_ref` igual a la solicitud WP, `valid_until` ≤ 7 días.
5. Pruebas de aislamiento, watchdog, revocación, cierre de egreso, idempotencia y rollback en verde para el SHA exacto.
6. Confirmación escrita del operador.

### Estado: **NO-GO**

Faltan boot-install, aprobación de la política y la solicitud WP; la publicación ECR no está disponible.
Revocación: pausa/cancelación WP, deshabilitar perfil/anchor, schedules del watchdog, intents de parada, expiración, parada del servicio y cierre de egreso.

## Fase F - piloto real acotado

### Alcance

Una ventana (máximo 10 páginas), luego pausa, verificación, reanudación de una segunda ventana y pausa de nuevo. No se ejecuta «Cancelar» en el piloto real: es final para la solicitud y bloquearía el censo completo.

### Evidencia a recolectar

- Salida JSON del estado y auditoría del archivo (páginas, identidades, siguiente página, stock desconocido).
- Publicación verificada en WordPress por hash de página e identidades leídas.
- Cero cambios en WooCommerce: productos, pedidos, inventario, configuración.
- Cero consultas fuera del endpoint autorizado; watchdog armado y leído antes de habilitar.
- Perfil/anchor deshabilitados y schedules eliminados al cierre.

### Criterios GO

- Todas las precondiciones de E.
- Presupuesto cargado antes de activar; ninguna página incierta ni error de publicación.
- Cierre limpio del egreso y del lector en `finally`.

### Estado: **NO-GO** (no autorizado; depende de E).

## Fase G - censo completo

### Alcance

Continuar con la misma política hasta página terminal, meta, techo, presupuesto o expiración. Supervisión de telemetría: descubiertos, capturados, actualizados, pendientes, fallidos, inciertos, duplicados, velocidad, checkpoint y ETA.

### Criterios GO

- Piloto F cerrado sin anomalías y con evidencia revisada.
- Presupuesto diario y acumulado compatibles con el tiempo restante de la política.
- Procedimiento de pausa/reconciliación y rollback probado.
- Confirmación escrita del operador.

### Cierre

Página terminal observada o límite autorizado; lector deshabilitado y verificado, egreso cerrado, watchdog retirado, recursos del piloto ausentes, comercio sano sin reinicio y checkpoint preservado.

### Estado: **NO-GO** (no autorizado; depende de F).

## Tabla de decisión

| Fase | Estado | Bloqueo principal | Responsable |
|---|---|---|---|
| E | NO-GO | boot-install + aprobación + solicitud WP | Agentes 1/3 y operador |
| F | NO-GO | E sin aprobar | Operador |
| G | NO-GO | F sin ejecutar | Operador |
