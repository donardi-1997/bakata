# Ventana mínima de activación técnica del runtime de Control

Estado: **SOLICITUD NO-GO por ahora**. No autoriza ejecutar nada. Separada de la
activación comercial (Mercado Pago, Dropi, WhatsApp, catálogo o primera venta):
esos gates no son dependencias de esta ventana. TEST queda fuera. Mantener
`deploy_enabled=false` e Intelligence `activation=false` hasta superar los
controles.

## 0. Consolidación verificada (2026-12-09)

Esta es la solicitud única vigente para la ventana técnica. `main` en la última
revisión: `f7836c27a816442ec1b76bad948b01a20718da8f`.

| Artefacto | Estado verificado |
|---|---|
| Adaptador de runtime, consumo de `current`, boot/upstream | #427 integrado `35e42554a2624edc05c79a6f28adef4367f900c5` |
| Runner de Action Scheduler con política default-deny | #430 integrado `f1c87b271a18899648f2a4b64ab87054ff3b5eeb` |
| Insumos reproducibles y daemon compartido | #434 integrado `f7836c27a816442ec1b76bad948b01a20718da8f` |

Evidencia local reciente: ensayo real WP/Woo/DB con el adaptador aprobado
1/1 en 86.690 s (tres contenedores canónicos distintos, MP oficial → candidato
→ oficial, WooCommerce activo antes/después, marcador comercial preservado,
MariaDB no reemplazada, interrupción recuperada). Fast del manifiesto:
38 pass, 3 skip, 0 fail. No es RTO de PROD ni certifica pagos reales.

**Nada de esto está instalado en PROD.** La última lectura autorizada
(SSM `cf5be4cf-10e4-4778-895c-275b194f422d`, Success/0) muestra el ejecutor
antiguo `e40a35e455f237120a574909115248ec5bbdda2140fcd7259615e043dd5e687a`,
sin `runtime_apply`, latch ni política de migraciones; `/srv/bakata/current`,
`/etc/bakata/runtime-consumes-current` y el journal ausentes; WordPress con
binds directos a `ee6bccce…-80a3c10a…`. El wrapper existe. No se afirma
consumo efectivo de `current` en PROD.

Aceptación de los propietarios: **0 reviews** en #427, #430 y #434; A1/A2 no
han aceptado el conjunto. El runner del scheduler está integrado como código
pero no instalado ni ejecutado, y su política mantiene en revisión los hooks que
mutan pedidos o precios. Se requiere autorización explícita del operador para
instalar el paquete, crear el puntero, probar la transición/rollback y, después,
crear el marcador.

## 1. Objetivo y límites

Conseguir que WordPress consuma la release seleccionada por
`/srv/bakata/current`, con identidad de manifiesto y mounts verificados,
despliegue y rollback efectivos, y recuperación durable ante interrupción.
No se habilita ningún gateway, no se publica ningún producto y no se abre la
tienda.

La rama de esta solicitud corrige el consumo fijo:

- `bakata_prod_upstream.py` resuelve `current` y valida: symlink absoluto,
  target real dentro de `/srv/bakata/releases`, nombre `<40-hex>-<64-hex>`,
  custodia root no escribible por grupo/otros, `runtime-manifest.json` regular
  del mismo dueño, JSON sin claves duplicadas, schema
  `bakata-composite-runtime-v1`, `source_commit` igual al prefijo del
  directorio y SHA-256 del manifiesto igual al sufijo.
- Los binds de core/tema (y MP si está presente) deben apuntar exactamente
  bajo esa release y ser read-only. El volumen y la red mantienen sus
  invariantes.
- `bakata_prod_boot.py` deja de comparar IDs históricos de contenedor y valida
  nombre, imagen, label, red, volumen, mounts y unicidad. La recreación
  aprobada de WordPress deja de romper el arranque, sin aceptar un contenedor
  ajeno: un mount de otra release se rechaza.

`scripts/bakata_prod_runtime_adapter.py` implementa el callback
`runtime_apply` reutilizando la misma transacción, lock y journal:

- Lee la plantilla del contenedor canónico y rechaza cualquier perfil fuera de
  imagen, red, volumen, sin puertos, sin privilegios, propósito y límites
  revisados.
- Conserva el entorno mediante archivo temporal root 0600, borrado en
  `finally`; jamás lo imprime ni lo pasa como argumentos. Conserva volumen,
  alias de red, labels, entrypoint, comando, usuario y directorio de trabajo.
- Crea y verifica un contenedor de staging antes de tocar el canónico; monta
  los tres árboles read-only de la release resuelta y compara el inventario
  efectivo completo, HTTP interno y conexión DB.
- En fallo, restaura la plantilla anterior y la verifica. Si no puede,
  responde `runtime-rollback-unverified` y el ejecutor conserva el latch. Ante
  muerte del proceso no declara rollback: `recover` debe reconciliarlo.
- No restaura la base de datos y no toca TEST.

Evidencia aislada real: `test_runtime_adapter_docker.py`, opt-in bajo cupo
compartido, aprobó 1/1 en 58.403 s con tres IDs canónicos distintos
(`50aee1f6…`, `dee57653…`, `ee48958c…`), MP oficial → candidato → oficial por
hash de `Seller.php`, marcador de datos comerciales preservado, contenedor
MariaDB no reemplazado e interrupción recuperada exactamente. Es un sandbox con
Docker Desktop, no PROD; el ensayo completo WP/Woo/DB con este adaptador sigue
siendo un gate antes de la ventana.

## 2. Evidencia fresca de solo lectura (2026-12-09)

Autorizada con la sesión SSO renovada. No se modificó PROD.

- SSM `cf5be4cf-10e4-4778-895c-275b194f422d`, Success/0:
  - WP `09bda9ae…` y DB `626623e4…` corriendo; red interna;
    mounts core/tema read-only desde
    `ee6bccce3425ece18f3a9e4f3415e0e05377e47c-80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc`.
  - `/srv/bakata/current` **ausente**;
    `/etc/bakata/runtime-consumes-current` **ausente**;
    marcador de instalación y journal **ausentes**.
  - Wrapper `/usr/local/sbin/bakata-prod-release` root:root 0755, SHA
    `13a9f564372d42ac1095131eaccff110fbd6212c8d18f0d83a03a7acd9cb27c5`.
  - Ejecutor `/usr/local/lib/bakata/release_executor.py` root:root 0644, SHA
    `e40a35e455f237120a574909115248ec5bbdda2140fcd7259615e043dd5e687a`.
    Es anterior al latch; sus argumentos de transacción no incluyen
    `runtime_apply` ni `migration_policy`.
  - Lock compartido root:root 0600.
- SSM `085d0e72-66f4-451a-8d6f-b23859902f48`, Success/0: el contenedor DB de
  recuperación no conserva `MARIADB_DATABASE`; sí la contraseña root. La base se
  obtiene de la variable existente del contenedor WordPress, sin enumerar bases.
- SSM `cf5be4cf…` agregados comerciales: `woocommerce_currency=COP`,
  `default_country=CO:CUN`, impuestos `no`, precios sin impuesto incluido;
  carrito=6, checkout=7, privacidad=3 (no publicada), términos no verificable/
  faltante; **0 zonas de envío**; un producto `auto-draft`; ningún pedido
  consultado por SQL.
- S3 `remote-receipt.json` V1 `YUYgGBQPOXP_i2fdUtmDgv.oBculssxa`: 911 bytes,
  AES256, checksum base64 `xxuo+/VGg1NnjTU/oXYDdPynOoYp2tS1HmtFV9z1ApQ=`
  (= hex `c71ba8fbf5468353678d353fa1760374fca73a8629dad4b51e6b4557dcf50294`),
  modificado `2026-12-09T17:03:07Z`.
- Lifecycle S3 observado: **solo** `AbortIncompleteUploads` a 7 días. No existe
  retención de backups aprobada; versionado y AES256 sí están habilitados.
- Documento SSM `Bakata-Prod-Deploy`: Activo, versión 1, Hash SHA-256
  `5fe93a634504e74681e19afef99518e5ce3c2f78c46d130a152e5ac580922949`.

## 3. Bloqueos imprescindibles vs independientes

| Bloqueo | Clasificación | Dueño / criterio |
|---|---|---|
| Adaptador `runtime_apply` productivo revisado (recrear WP/CLI y verificar) | **IMPRESCINDIBLE** | A1; código + pruebas aisladas + hashes |
| Paquete completo instalado (shim, ejecutor, capa runtime, mounts, gramática Intelligence) | **IMPRESCINDIBLE** | A1; layout/hashes aceptados |
| `migration_policy` del SHA final demostrada (`no-data-change` o compatible) | **IMPRESCINDIBLE** | A1/A3/A5; evidencia por release |
| Backup reciente del runtime exacto + pin independiente | **IMPRESCINDIBLE** | A1/A3; no reutilizar ciegamente el del 09T13:07Z |
| Retención/recurrencia/alertas/RPO-RTO | **NO imprescindible para la primera activación técnica**; sí para operación sostenida | Operador/A1; política aparte |
| Credenciales y pagos sandbox MP | Independiente | No bloquea activar el mecanismo de deploy |
| Dropi, productos, envíos, textos legales, WhatsApp | Independientes | No usar como excusa para no cerrar el runtime; tampoco declarar la tienda lista |
| Aceptación A2 de identidad/readmisión | Independiente de la ventana técnica; obligatoria antes de reabrir comercio | A2 |
| Scheduler past-due | P0 separado, investigación pendiente | No ejecutar cola como parte de esta ventana |

## 4. Paquete único propuesto

La release final se construye desde el SHA de main aprobado, no desde un
checkout mutable ni desde esta rama sin CI.

- Código first-party: BPR del SHA final (`bpr_qa_artifact.py`), incluido
  `bakata-core`/tema.
- Vendor: MP oficial y candidato de indisponibilidad, cada uno desde base común
  sin MP, en el **único** `runtime-manifest.json` compuesto
  (`bakata-composite-runtime-v1`) con inventario completo.
- Assets auxiliares: manifiesto auténtico de fonts del operador; no usar el
  auxiliar vacío del ensayo.
- Ejecutor: `bakata_prod_release_executor.py` de main (latch, `runtime_apply`,
  `migration_policy`, journal/rollback) más sus dependencias.
- Arranque: `bakata_prod_boot.py`/`bakata_prod_upstream.py` de esta rama,
  que consumen `current` con verificación.
- Adaptador de runtime: `bakata_prod_runtime_adapter.py`, cableado al ejecutor
  mediante `install_runtime_apply()`; no acepta comandos arbitrarios.
- Paquete Control: layout documentado en
  `docs/composite-vendor-staging-2026-12-09.md`, con shim
  `/usr/local/lib/bakata/release_executor.py` y módulos relativos.
- Manifiesto de paquete externo (fuera de Git): ruta, tamaño, SHA-256 de cada
  archivo instalado, usuario/grupo/modo y SHA de la release compuesta.

No hay un segundo manifiesto de release.

## 5. Comandos revisados

### 5.1 Solo lectura (ya ejecutados; repetir antes de la ventana)

El payload fijado es `scripts/commercial_go_readonly.py` de este PR, enviado
únicamente por `AWS-RunShellScript` al nodo `mi-071156ed6317fad48`, con la
identidad de cuenta comprobada. Lee por AST/hashes, `docker inspect` limitado y
una transacción SQL READ ONLY con ROLLBACK. No arranca WordPress ni muestra
credenciales.

```powershell
aws sts get-caller-identity --query '{Account:Account,Arn:Arn}' --output json
aws ssm get-command-invocation --region us-east-1 `
  --command-id <ID_DE_LA_LECTURA> --instance-id mi-071156ed6317fad48
```

No ejecutar `bakata-prod-release` “para ver qué hace”: puede mutar.

### 5.2 Mutantes: pendientes de aprobación y de completar

**No enviar.** A1 debe rellenar y revisar los pasos exactos. El dispatch existente
es:

```text
aws ssm send-command --region us-east-1
  --document-name Bakata-Prod-Deploy
  --document-version 1
  --instance-ids mi-071156ed6317fad48
  --parameters file://<PARAMETROS.json>
```

`<PARAMETROS.json>` solo contiene `Sha` (40 hex del SHA comercial-final en main
con Full CI) y `CorrelationId` (64 hex emitido una vez por Control). No se
regenera al reintentar ni se aceptan placeholders. No usar `$LATEST`, `--admin`,
`--force` ni el marcador de consumo para saltar gates.

Orden propuesto, cada fase con abort:

1. **Custodia y backup:** bajo lock, comprobar marcador ausente, ejecutar
   backup coherente nuevo, publicarlo con las condiciones existentes, guardar
   pin y verificar restore en clon aislado. Si un timer/escritor no está
   identificado, NO-GO.
2. **Paquete:** instalar el paquete aprobado root-owned y comprobar hashes
   antes de cambiar el wrapper. El wrapper debe seguir invocando
   `/usr/local/lib/bakata/release_executor.py` con dos parámetros fijados.
3. **Puntero inicial:** crear `/srv/bakata/current` hacia la release **actual**
   `ee6bccce…-80a3c10a…` con `ln -s` bajo un staging + rename atómico, y
   verificar que WordPress aún ejecuta esa release antes de cambiarla.
   Sin marcador de consumo todavía.
4. **Prueba de transición:** con `runtime_apply` instalado y lock, desplegar la
   release nueva. El adaptador debe detener/recrear WP y CLI según contrato,
   comprobar imagen, red, volumen, mounts y bytes, y ejecutar smoke.
5. **Smoke técnico:** DB ready; HTTP privado; `current` resuelto; manifiesto;
   plugins/tema/versiones; admin MP sin fatal; cero pedidos nuevos.
6. **Rollback inyectado:** forzar un fallo posterior al smoke para demostrar que
   se recrea la release anterior y se verifican bytes/mounts/HTTP/CLI. Después
   repetir el despliegue bueno.
7. **Marcador:** solo tras éxito y verificación, crear
   `/etc/bakata/runtime-consumes-current` root-only (0444/0400) y confirmar
   `activation_state=active`. El marcador habilita el CLI; no es un recibo de
   que el runtime sea correcto: no crearlo antes de la prueba.
8. **Readmisión Intelligence:** A2/A1 confirman identidad/readmisión antes de
   retirar la contención de Intelligence; permanece `activation=false` hasta
   autorización separada.

La instalación del paquete y la creación del puntero son también cambios de
PROD: necesitan la misma autorización específica.

## 6. Impacto, duración y riesgos

- Impacto: reinicio/recreación de WordPress; interrupción breve de tienda y
  admin. DB no se recrea ni restaura en el camino feliz. CLI se recrea por
  invocación según contrato.
- Duración estimada de la ventana técnica: **60–120 min**, de los cuales
  15–30 min de indisponibilidad de WordPress en transición y rollback
  ensayado; no es un RTO medido. El restore aislado puede añadir 20–40 min.
  La cifra se revisará con A1; no es garantía.
- Riesgos: contenedor no arranca; mounts incorrectos; pérdida de variables de
  configuración al recrear; secreto expuesto en un env-file temporal;
  upstream/nginx no resuelve; doble runner; migración Woo incompatible;
  rollback que deja MP del volumen writable; escritores posteriores al backup.
- Mitigaciones: inspect previo con campos limitados, archivo temporal 0600 y
  borrado con trap, verificación de bytes desde PHP y CLI, DB intacta,
  rollback ensayado, latch durable, mantenimiento/fence, no RESTORE automático.

## 7. Recuperación

- **Código/runtime:** el ejecutor vuelve al puntero previo, invoca `runtime_apply`
  para recrear la release anterior y repite smoke. Si no puede verificar, deja
  `reconciliation-required`, conserva marcador y journal: no declara éxito.
- **Interrupción:** `recover` exige lock, marcador y smoke; nunca repite un
  dispatch ni borra el journal. Ambigüedad = contención manual.
- **Datos:** no restaurar PROD automáticamente. Restaurar el backup en clon
  aislado, reconciliar pedidos/pagos/webhooks/inventario/jobs posteriores y
  preferir corrección idempotente; sustituir datos productivos exige
  autorización aparte.
- **Rollback de vendor:** en la primera activación, la release previa no monta
  MP; volver a ella deja el MP del volumen writable. Por eso la recuperación
  completa exige reconciliar el plugin efectivo, no solo el puntero.
- Restauración de un backup de 72 tablas/10100 archivos probada en clon con red
  none; binds externos no incluidos.

## 8. Smoke y criterios GO/NO-GO

GO técnico solo si: Full CI del SHA exacto aprobado; aceptación A1 del paquete y
adaptador; backup reciente verificable; locks/marcadores sanos; transición y
rollback reales verificados; manifiesto y mounts efectivos iguales desde WP y
CLI; home/admin 200; admin MP sin fatal; cero pedidos nuevos; journal limpio;
recursos exclusivos.

NO-GO si: falta el adaptador o el SHA exacto; hay marcador/journal ambiguo;
backup ausente o no restaurable; alguna escritura no está contenida; se monta
otra release; falla WP/CLI/DB/HTTP; se modifica una credencial; se requiere
desbloquear HTTP globalmente; o no hay rollback probado.

Aceptación A1: **PENDIENTE**. Aceptación A2 para esta fase técnica: no
requerida para el despliegue, sí para readmisión/reapertura comercial.
Comentarios en GitHub no son aceptación. `deploy_enabled=false` e Intelligence
`activation=false` se mantienen hasta el marcador aprobado y autorización
posterior.

## 9. Política propuesta de retención de backups (no aplicada)

Propuesta para aprobación del operador, separada de esta ventana:

```json
{"Rules":[
 {"ID":"AbortIncompleteUploads","Filter":{"Prefix":""},"Status":"Enabled",
  "AbortIncompleteMultipartUpload":{"DaysAfterInitiation":7}},
 {"ID":"ExpireCurrentBackupsAfter30Days","Filter":{"Prefix":"rehearsals/"},
  "Status":"Enabled","Expiration":{"Days":30},
  "NoncurrentVersionExpiration":{"NoncurrentDays":30,
   "NewerNoncurrentVersions":2}},
 {"ID":"KeepOneMonthlyPointPerYear","Filter":{"Prefix":"rehearsals/"},
  "Status":"Enabled","Expiration":{"Days":365}}
]}
```

Las dos reglas de expiración se solapan: S3 aplica la primera expiración; no
usar este ejemplo como diseño final. Propuesta real: **30 días diarios + un
punto mensual retenido 12 meses**, aprobada y probada con listado/restore antes
de aplicarla. Versionado no sustituye retención; las versiones noncurrent deben
revisarse. No se aplicó ningún lifecycle. Retención no es RPO/RTO: RPO 24 h y
RTO 2 h siguen sin garantía operativa hasta timer, alertas y ejercicio medido.
