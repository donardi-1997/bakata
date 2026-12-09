# Lector de censo Dropi - solicitud de instalación y activación

Fecha: 2026-12-09. Estado: **SOLICITUD / NO EJECUTADA**. Este documento pide
autorizaciones concretas; no crea identidades, no instala, no activa y no
consulta a Dropi. Cuenta/región: `765761474007` / `us-east-1`. Host de PROD
según el contrato existente: `ip-172-26-1-7`. TEST no se modifica.

## 1. Independencia de Dropify comercial

El lector aislado de Bakatá Intelligence no depende de la activación comercial
de Dropify:

- Usa su propia identidad de lector (`bakata-prod-dropi-catalog-reader`) y su
  propio secreto `bakata/research/dropify/intelligence-38PitQ`.
- Usa el proxy de egreso aislado, mTLS, watchdog y barreras de parada propias
  del runtime de censo.
- No lee credenciales del plugin comercial, no escribe en WooCommerce y no
  publica productos. Solo proyecta páginas autorizadas hacia el catálogo
  observado de Intelligence.
- La única dependencia compartida es el proveedor Dropi y la cuenta de tienda
  autorizada; no la conectividad del plugin comercial.

Si el lector aislado no puede operar, no se sustituye por el plugin comercial
ni se amplía la red de PROD. Si la conectividad de Dropify comercial cambia,
el lector conserva su contrato independiente.

## 2. Autorizaciones solicitadas

Cada punto requiere aprobación explícita, referencia y ventana. El operador
debe completar `approval_ref`, SHA, ejecución Full CI y fechas exactas antes de
ejecutar. Sin ellas, el estado permanece bloqueado.

### A. Material PKI del controlador

- Procedimiento: `scripts/research_catalog_controller_pki.py` (candidato ya
  revisado).
- Vigencias aprobadas: CA 365 días; certificado cliente 90 días; revisión a 30
  días; renovación manual.
- Custodia: `/etc/bakata/research/catalog-controller-ca` (CA) y
  `/etc/bakata/research/catalog-controller-identity/client` (cliente), en el
  servidor, root:root, 0700/0400, sin exportar claves.
- Recibo administrativo requerido: `bakata-controller-pki-issuance-v1` con
  host, `PKI_ISSUANCE_APPROVED`, `approval_ref`, `source_sha`, `full_ci` y
  `valid_until` (máximo 24 h).
- Lo que se solicita: autorizar la emisión local y la custodia descrita.
  No se solicita publicar claves ni reutilizar CA del lector, broker o pilotos.

### B. Stack IAM del controlador (inactivo)

- Plantilla versionada: `infra/research-worker/catalog-census-controller.template.json`.
- Stack dedicado nuevo (nombre propuesto:
  `bakata-intelligence-catalog-census-controller`).
- Recursos exactos: rol `BakataIntelligenceCatalogCensusController`, perfil
  `bakata-intelligence-catalog-census-controller` (900 s) y anchor
  `bakata-intelligence-catalog-census-controller-ca`. Perfil y anchor nacen
  **deshabilitados**.
- La CA pública se pasa como parámetro. La clave privada nunca se pasa.
- Permisos ya definidos en la plantilla: solo perfil/anchor exactos del lector,
  schedules de watchdog con prefijo exacto, ListSchedules y PassRole al rol
  watchdog de solo apagado. No incluye secretos, escritor, IAM, ECS ni Lambda.
- Lo que se solicita: crear el stack y aceptar sus tres outputs. La creación no
  autoriza activar el lector ni consumir llamadas.

### C. Runtime inmutable e instalación inactiva

- SHA de origen: el SHA revisado de esta rama que supere Full CI.
- Construir el paquete determinista:
  `python scripts/research_census_release_package.py --commit <SHA> --output <ZIP>`.
- Verificar ZIP, manifiesto y SHA-256 contra el árbol Git exacto.
- Instalar con `scripts/research_census_install_transaction.py` solo desde un
  checkout revisado bajo custodia root y con admisión
  `bakata-census-install-admission-v1` (`INACTIVE_INSTALL_APPROVED`, host,
  commit, SHA-256, ejecución Full CI, `approval_ref`, expiración máxima 1 día).
- Rutas: release versionada en `/opt/bakata/research-census/releases/<SHA>`,
  unidades `bakata-catalog-census.service` y `.timer`, hook de cierre de
  arranque y política root inicial **no aprobada**.
- Lo que se solicita: autorizar la instalación inactiva. No se solicita
  `daemon-reload`, habilitar el timer ni reiniciar Docker o el comercio.

### D. Recuperación del checkpoint histórico

Evidencia conocida: el catálogo restaurado tiene 130 identidades y 220
observaciones, pero los directorios del censo anterior están ausentes en el
host. El conteo WordPress **no** es presupuesto ni checkpoint.

- Si el ledger y archivo originales (BIF-01 y las ventanas 4-13) se recuperan
  con hashes verificables, se solicita autorizar `adopt-pilot`/`adopt-windows`
  en modo lectura, sin reemitir ninguna página consumida.
- Si no se recuperan, se solicita autorizar una identidad de censo nueva desde
  la página 1 con archivo nuevo, sin reconstruir presupuesto desde WordPress y
  conservando el catálogo observado existente como historial separado.
- Lo que se solicita: decisión explícita entre A) adoptar evidencia
  recuperada o B) iniciar censo nuevo. Ambas excluyen reejecutar páginas
  históricas y ambas mantienen `coverage_verified=false`.

### E. Política root del censo

Archivo propuesto (aprobado solo dentro de la ventana autorizada):
`infra/research-worker/catalog-census-policy.census.example.json`.

| Campo | Valor propuesto | Motivo |
|---|---|---|
| `mode` | `initial` | Recorrido único completo. |
| `approved` | `false` en el ejemplo; `true` solo con la aprobación | Ningún default autoriza. |
| `store` | `"1"` | Tienda exacta del contrato. |
| `interval_seconds` | `300` | Cadencia mínima ya revisada. |
| `pages_per_window` | `10` | Contrato vigente del worker. |
| `max_requests_per_day` | `300` | Holgura para 10 páginas/5 min. |
| `total_request_budget` | `1500` | Cubre ~1.000 páginas + margen. |
| `max_catalog_page` | `1200` | Detecta el terminal más allá de 1.000 si hiciera falta. |
| `goal_unique_products` | `10000` | Corta al llegar a la referencia 9.999 + 1. |
| `valid_until` | Operador: máximo 7 días | Requerido. |
| `approval_ref` | Debe ser la referencia `catalog-<32 hex>` de la solicitud WP | Liga la política al botón. |

La política es inmutable para el checkpoint: cambiarla exige conciliación
explícita y no reinicia el presupuesto. El piloto y el censo completo deben
compartir esta misma política.

### F. Ventana del piloto real

Con la política E instalada y el lector admitido:

1. Una sola ejecución del servicio (`systemctl start bakata-catalog-census.service`),
   máximo una ventana de 10 páginas / 100 productos, con pausa mínima de 10 s.
2. Detener al llegar a página terminal, meta, techo, presupuesto o expiración.
3. Pausar desde Intelligence y verificar que no se reserva una nueva ventana.
4. Reanudar y verificar la siguiente ventana; volver a pausar.
5. No ejecutar «Cancelar» en el piloto real: la cancelación es final para la
   solicitud y bloquearía el censo completo. Su contrato ya se prueba offline
   y en la instalación desechable de CI.
6. Recuperación: si una ventana queda incierta, ejecutar solo
   `catalog_census_runtime --reconcile-active` (lectura y conciliación), sin
   reintentar la página. La prueba de interrupción forzada se hace en CI, no en
   PROD.
7. Evidencia: salida JSON del estado, auditoría del archivo, publicación
   verificada en WordPress, `coverage_verified=false` y cero cambios de
   comercio/pedidos.

### G. Censo completo

Tras el piloto y con la misma política:

- Mantener el timer con la cadencia aprobada hasta terminal observado, meta,
  techo de página, presupuesto o expiración.
- Supervisar la telemetría del PR #325: descubiertos, capturados, actualizados,
  pendientes, fallidos, inciertos, duplicados, velocidad, checkpoint y ETA.
- Pausar ante cualquier página incierta, error de publicación o deriva de
  identidad; conciliar antes de continuar.
- No inferir cobertura ni total del proveedor. La referencia 9.999 es del
  operador.
- Cierre: lector deshabilitado y verificado, egreso cerrado, schedules propios
  eliminados, recursos del piloto ausentes, comercio sano y sin reinicio.

## 3. Evidencia previa que ya existe

- Suite Intelligence en Linux: 1086 tests OK, 22 skipped.
- Contratos BCI Fast: 139 tests OK más comprobaciones estáticas y Compose.
- Navegador CI del panel de captura: controles y telemetría validados en la
  instalación desechable.
- Ensayo de instalación/rollback del paquete de censo: en CI, con directorios
  temporales.

Esta evidencia no es una captura real ni una autorización.

## 4. Lo que no se hará

- No modificar TEST, pagos, pedidos, credenciales comerciales ni el plugin
  Dropify comercial.
- No ampliar la red `internal` ni añadir permisos globales de dominio.
- No ejecutar el backlog de cron ni tareas comerciales antiguas.
- No publicar productos ni enviar pedidos al proveedor.
- No declarar cobertura completa sin terminal observado y sin total del
  proveedor.

## 5. Formato de aprobación

El operador puede aprobar por bloques. Cada aprobación debe indicar: bloque
(A-G), `approval_ref`, SHA exacto, ejecución Full CI, fecha de expiración y
responsable. Sin esos datos, el runtime falla cerrado y no reserva ventanas.
