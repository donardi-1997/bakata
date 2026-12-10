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

## 10. Solicitud final de autorización técnica (no ejecutada)

### 10.1 Aceptaciones y eliminación de la dependencia circular

- **A1 (Control): ACEPTADO CON EVIDENCIA.** Comentario de A1 en #434 sobre
  #434 `f7836c27…` y #427 `35e42554…`: PASS independiente
  `test_runtime_adapter_docker.py` en **97.844 s**, hashes de entrada
  coincidentes (MP oficial `07e8…`, candidato `789c…`, Woo
  `1502600c…`), rollback exacto, `commercial_data_marker=preserved`,
  `database_container_replaced=false`. Su hallazgo bloqueante sobre la firma
  `cli_install` está resuelto en `main`:
  `cli_install(*, sha, correlation_id, base=None, smoke=None, now=None,
  runtime_apply=None, migration_policy="unknown")` (verificado en el archivo,
  líneas 423-424, no solo por comentario).
- **A2 (runtime/admisión): CONDICIÓN FORMALIZADA, NO ACEPTACIÓN PREVIA.**
  No consta una aceptación escrita de A2 en #427/#430/#434/#436. No se
  atribuye una. Para esta ventana técnica A2 no es precondición: la identidad
  efectiva en PROD y la readmisión de Intelligence se comprueban **después**
  de instalar. A2 debe confirmar readmisión antes de reabrir comercio; sus
  aprobaciones de catálogo, envíos y legal pertenecen al GO comercial.
- Esta separación elimina el ciclo A1/A2/A3: A1 acepta el mecanismo, A3 ejecuta
  la verificación real posterior, A2 valida identidad/readmisión después.

### 10.2 SHA y paquete exactos

Fuente del paquete host: `748594ba7beb350f54cfc5b3a4e2feea4d666326`
(`main` en esta auditoría). Manifiesto versionado:
`infra/ops-control/control-runtime-package-v1.json`, 13 archivos,
132175 bytes, SHA-256 del manifiesto
`acaeb67e32ec6b9458cf21de3b8ffec52b44a2e0d98cb42d724a15236a1e424f`.
Incluye el shim `/usr/local/lib/bakata/release_executor.py`, ejecutor, latch,
adaptador, boot/upstream, verificadores y gramática Intelligence.
Si `main` avanza, regenerar el manifiesto y repetir Full CI: no reutilizar esta
tabla para otro commit.

La **release WordPress** se generó desde el mismo SHA con los builders fijados
(BPR `dbf36cad…` de 159 archivos, fonts y vendor MP). Recibos:
`infra/ops-control/technical-window-release-digests-v1.json`, SHA-256 del
archivo `45c1a0681beb8ca26d017e5a3da9a10a8512a0c7e6bcffd1313b4ce04c3c6223`
(reproducido dos veces con salida idéntica):

| Release compuesta (933 archivos) | Digest del manifiesto |
|---|---|
| Base sin MP | `fdec4ef129d25971ce5986daaa7c817c77a7103710c811fa288688176708b59b` |
| MP oficial 8.11.0 | `a12bc2f78deba2ebe83c42a9d26d0e4a0480bd6e6769c87a0a916c176622c9cb` |
| MP candidato de indisponibilidad | `78d9de7eba52a3dda2457f8a039f9e9702bcf69030bd1bedbc19469a656e2560` |

Cada digest liga `source_commit=748594b…`, BPR `dbf36cad…`, auxiliar
`5e626be6…` y el manifiesto host `acaeb67e…`. La release objetivo técnica es la
del candidato `78d9de7e…`; la oficial `a12bc2f7…` queda como contraste/rollback
de código. El comando reproducible es
`python3 scripts/build_technical_window_release.py` con los ZIP/pin y fonts
indicados en `docs/runtime-adapter-inputs-2026-12-09.md`.

### 10.3 Estado actual de PROD (última lectura autorizada)

SSM `cf5be4cf-10e4-4778-895c-275b194f422d`, Success/0:
ejecutor instalado `e40a35e4…` (antiguo), wrapper
`13a9f564…`, `/srv/bakata/current` y marcador de consumo ausentes, journal
ausente, WP/DB corriendo con binds directos a `ee6bccce…-80a3c10a…`, red
interna, lock root 0600. No se ha vuelto a modificar PROD. Esta lectura debe
repetirse antes de la ventana.

### 10.4 Respaldo fresco exigido

Existe un punto verificado: `backup-20261209T130701Z`, recibo remoto
`YUYgGBQPOXP_i2fdUtmDgv.oBculssxa` (SHA `c71ba8fb…`), pin local
`9039f86c…`, correspondiente a la release actualmente ejecutada
(`runtime_digest 80a3c10a…`, `source_commit ee6bccce…`), restaurado en clon
aislado con 72 tablas/10100 archivos y red none.
**No se considera fresco para la ventana.** Antes de autorizar se debe crear un
punto nuevo bajo lock, custodiar su pin fuera del host/S3 y repetir restore
aislado, siguiendo `docs/prod-remote-backup-runbook.md`; no se inventa aquí una
interfaz CLI. Binds externos siguen requiriendo fuentes independientes.

### 10.5 Comandos

Solo lectura, ya ejecutables y revisados:

```powershell
aws sts get-caller-identity --query '{Account:Account,Arn:Arn}' --output json
aws ssm get-command-invocation --region us-east-1 `
  --command-id <ID_LECTURA_REVISADA> --instance-id mi-071156ed6317fad48
Get-FileHash <ruta>/control-runtime-package-v1.json -Algorithm SHA256
```

### 10.5b Dos autorizaciones separadas (sustituye la referencia ambigua a “fases 1-4”)

**AUTORIZACIÓN A — PREPARACIÓN, sin instalación ni cambio de runtime.**
Incluye únicamente:

- A1. Repetir el preflight de solo lectura y confirmar lock libre, marcador
  ausente, identidad WP/DB y `current` ausente.
- A2. Capturar un backup coherente nuevo de la release y datos ejecutados,
  publicarlo con las condiciones existentes, custodiar el pin fuera del
  host/S3, descargarlo por versiones y restaurarlo en un clon aislado.
- A3. Congelar y verificar: manifiesto host `acaeb67e…`, digests compuestos
  `a12bc2f7…`/`78d9de7e…`, BPR `dbf36cad…` y recibo
  `45c1a068…`; ensamblar el paquete fuera de PROD y registrar rutas/tamaños.
- A4. Completar el registro de autorización con fecha UTC, responsables,
  hash del backup/pin y confirmación de que los artefactos no cambiaron.

No autoriza escribir en el runtime de PROD, instalar archivos, crear el
puntero, reiniciar servicios, ejecutar la transacción, crear el marcador ni
cambiar datos. El backup lee datos de PROD y escribe S3/pin: por eso tiene
autorización propia. El ensayo de mounts/rollback ya acreditado en sandbox no
se repite.

**AUTORIZACIÓN B — INTERVENCIÓN PRODUCTIVA, con checkpoint.**
Incluye:

- B1. Instalar el paquete host exacto root:root y verificar hashes.
- B2. Crear `/srv/bakata/current` apuntando a la release que ya se ejecuta
  (`ee6bccce…-80a3c10a…`) con staging + `mv -T`; reiniciar boot/upstream y
  comprobar readback. **Checkpoint obligatorio:** si algo difiere, retirar el
  puntero y reiniciar la configuración previa; no continuar.
- B3. Ejecutar la transacción efectiva (el antiguo “paso 5”, aquí):
  `/usr/local/sbin/bakata-prod-release <SHA_MAIN_40> <CORRELATION_ID_64>` para
  desplegar `78d9de7e…`. El adaptador recrea WP/CLI, verifica mounts,
  manifiesto, HTTP y DB, y revierte el runtime si falla.
- B4. Smoke técnico básico válido tanto para la release candidata como para la
  previa durante rollback (HTTP home privado, DB, CLI). La pantalla admin de MP
  se comprueba **después** como evidencia; no se incluye en el smoke de
  rollback porque la release previa falla durante una caída del proveedor.
- B5. Readback y registro. Solo si B1-B4 son exitosos:
  `install -o root -g root -m 0400 /dev/null /etc/bakata/runtime-consumes-current`.
- B6. A2 comprueba readmisión de Intelligence; `activation` sigue `false`.
  Control se habilita con un cambio revisado posterior que actualice su
  registro de adaptador: el marcador no cambia `deploy_enabled` por sí solo.

Abortar B ante cualquier drift de identidad/mount/manifiesto/HTTP/DB/latch,
fallo de rollback, migración desconocida o escrituras no contenidas. No
reintentar el dispatch. No restaurar la DB automáticamente.

`<SHA_MAIN_40>` y `<CORRELATION_ID_64>` son campos obligatorios del registro
final; el SHA debe ser el commit comercial-final en `main` con Full CI propio y
el correlation ID lo emite Control una sola vez. No despachar con placeholders.

### 10.6 Impacto, duración y recuperación

Impacto: reinicio/recreación de WordPress y CLI; DB no se recrea en el camino
feliz. Duración estimada 60–120 min; indisponibilidad WP 15–30 min; no es RTO
medido. Riesgos: arranque/upstream, mounts incorrectos, configuración perdida,
secreto temporal, migración incompatible, rollback de vendor incompleto.
Mitigación: plantilla preservada, verificación de bytes por consumidor, DB
intacta, rollback ensayado, latch durable, mantenimiento/fence y backup.

Smoke: DB ready; HTTP privado; `current` resuelto; manifiesto; plugins/tema/
versiones; admin MP sin fatal; carrito/checkout render seguro sin pedido real;
cero pedidos nuevos; logs sin fatal.

Interrumpir: cualquier drift de identidad, mount, manifiesto, HTTP/DB, latch o
lock; no reintentar el dispatch; conservar marcador y journal. Rollback de
código no implica rollback de datos ni recuperación comercial.

### 10.7 Separación y decisión

Esta ventana **no** ejecuta Action Scheduler (`bakata-scheduler-runner` no está
instalado ni se ejecuta aquí), no habilita Mercado Pago, Dropi, WhatsApp ni
publica productos. Esas son puertas P0/P1 independientes.

**Dos decisiones inequívocas que el operador debe responder:**

1. **AUTORIZACIÓN A (preparación):** ¿autoriza el backup fresco, su restauración
   aislada y la congelación del paquete/digests, sin instalar ni cambiar el
   runtime de PROD? Respuesta: `A=SÍ` o `A=NO`.
2. **AUTORIZACIÓN B (intervención productiva):** ¿autoriza instalar el paquete,
   crear y validar `current`, ejecutar la transacción hacia
   `78d9de7e…`/`<SHA_MAIN_40>`, el checkpoint de smoke y, condicionado a su
   éxito, crear el marcador? Respuesta: `B=SÍ` o `B=NO`.

`B=SÍ` solo es válida si A entregó backup/pin registrados y los artefactos
coinciden con `acaeb67e…`/`45c1a068…`; el operador fija fecha y hora UTC. No se
presume ninguna respuesta: los comentarios de coordinación no son aprobación.
Mantener `deploy_enabled=false` e Intelligence `activation=false`, TEST
intacto.

## 13. Corrección del entrypoint y del contrato de activación (2026-12-10)

Esta sección prevalece sobre el orden B3/B5 anterior.

- `infra/ops-control/release_executor.py` ya no usa `runpy`. Importa `main` del
  ejecutor y lo invoca con `RuntimeAdapter().apply` y una política resuelta por
  release. El wrapper existente conserva su interfaz de dos argumentos.
- **Marcador automático:** si no existe `/etc/bakata/runtime-consumes-current`,
  una transacción con `runtime_apply` puede partir de un `current` absoluto que
  resuelve a una release verificable. No se exige el marcador antes de B3.
  Se crea 0400 root-only **solo tras smoke exitoso**. Si B3 falla, no se crea:
  es más estricto que crearlo tras B2 y retirarlo después. El modo pointer-only
  conserva el gate antiguo y `runtime-adapter-required`.
- **Política por release:** `/etc/bakata/migration-policy.json`, root-only,
  schema `bakata-migration-policy-v1`, exige `release_digest` exacto igual al
  SHA-256 del manifiesto compuesto, `policy` en
  (`no-data-change`,`backward-compatible`) y `evidence` no vacío. No hay
  constante arbitraria ni override por variable de entorno. Desconocida o no
  ligada bloquea antes del switch.
- Evidencia de migraciones para `ba9677ab…`: el backup tiene WP DB `61833` y
  Woo DB `11.3.1`, iguales al runtime ya ejecutado; HPOS habilitado; las
  migraciones Bakatá Core observadas son aditivas (`CREATE TABLE IF NOT
  EXISTS`, `ALTER TABLE ... ADD`), sin `DROP`. Es soporte para
  `backward-compatible`, no una prueba completa de semántica.
- Manifiesto host regenerado: `ad379f7fbb4ace6c7890d5e6866f46c44a09b301a112bd28a6bd64d6b78d4282`,
  fuente `3b17b9ad20d2de39ab5330e82c299053edc5b2c7`, 13 archivos, 135371 bytes.
  **La release `ba9677ab…` no cambia**: no se alteró ningún byte de
  `runtime-manifest.json`; el recibo de release anterior sigue siendo válido.
  El paquete host y la release tienen aprobaciones/identidades separadas.
- Pruebas: 23 casos del ejecutor (POSIX/Windows según plataforma), 3 del
  entrypoint real (incluido subprocess bloqueado sin `current`), y
  `42 pass, 3 skip, 0 fail` en Fast.
- Aún pendiente antes de B: revisión independiente A1 de este cambio, archivo
  de política instalado para `ba9677ab…`, preflight final y disponibilidad de
  A1. La hora de preparación registrada es `2026-12-10T01:46:38Z`; la hora
  efectiva de B se fija al pasar los gates.
