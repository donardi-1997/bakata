# Candidata de producción — evidencia y límites, 2026-12-08

**Estado: NO-GO para cambio de tráfico.** Destino nuevo `bakata-prod-2gb`,
SSM `mi-071156ed6317fad48`, cuenta `765761474007`, región `us-east-1`;
`bakata-dev-2gb` sigue siendo la producción comercial activa. QA no participa.
No mover IP, activar servicios comerciales ni corregir el marcador viejo.

## Restauración aislada P0

- STS: rol asumido en cuenta prevista. Lightsail: candidata `running`,
  privada `172.26.0.229`, sin IP estática, puertos públicos 80/443 cerrados;
  SSM online bajo `BakataProdSSMRole`. Orden de inspección
  `9a64034b-f9d4-42cd-a7fe-0551bcf04bce`: `sha256sum -c` pasó;
  ensayo previo apagado con red `none`, sin puertos, volumen con tablas de
  sistema únicamente. El ensayo previo se conserva sin modificaciones.
- `scripts/bakata_candidate_db_drill.py`: segunda restauración con volumen
  separado, red `none`, contraseña aleatoria creada en la candidata en archivo
  0600, event scheduler OFF; sin contenido SQL ni credenciales en resultados.
  Comando SSM `b2a563b8-d807-4247-af2b-1ae10f3dccca` terminó Success/0:
  importación 0, `mariadb-check` 0, 72 tablas, 14 con nombre WooCommerce,
  dos con patrón HPOS, un esquema de aplicación, lectura tras reinicio 0.
- Comando de verificación y limpieza
  `fa47714b-9dcb-4f22-a678-c973c6b02dea` Success/0: confirmó red `none`,
  imagen pinneada, scheduler OFF, 72 tablas y cuatro nombres de tablas HPOS
  esperados; eliminó *solo* el contenedor y volumen nuevos y escribió recibo
  durable root-only en
  `/var/lib/bakata/restore-staging/rehearsal-20261208/db-v2-restore-receipt.json`,
  SHA-256 `2f9bfa8ae916ff49f130433f6cbdc964f136a7d81753b24bc9ee4088a9358ad2`.
  Ninguna consulta leyó filas de pedidos ni mostró datos personales.
  La presencia de tablas **no acredita** el ajuste funcional HPOS de WC.
- No se concedió permiso IAM temporal nuevo. El contenedor y volumen v2
  quedaron retirados; permanecen el respaldo y los recursos v1 anteriores
  para diagnóstico. No registrar credenciales recuperadas en Git.

## Baseline de código P1

- Artefacto BPR reproducido en local desde el commit histórico
  `ee6bccce3425ece18f3a9e4f3415e0e05377e47c`: 144 archivos, digest
  `e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af`.
  Incluye el plugin de dashboard *sin activarlo*. Su digest no incorpora
  los tres recursos auxiliares.
- Orden SSM `11b5f536-6ae0-475d-92e8-fb96c03db6b6` confirmó los hashes de
  `inter-italic.woff2` (`e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a`),
  `inter.woff2` (`693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3`)
  y `plus-jakarta-sans.woff2` (`49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2`)
  del árbol WordPress extraído; contrato separado y montaje explícito pendiente.
- `scripts/bakata_candidate_historical_stage.py` reconstruye desde dos
  commits fijados, valida hashes de las herramientas y digest del artefacto,
  publica mediante rename en `/srv/bakata/releases/<commit>-<digest>` y
  vuelve a verificar los bytes. No activa puntero, mounts ni servicios.
- Primer intento SSM `b6097261-43f2-42ca-bec6-e338d71436bf` bloqueado
  antes de construir el artefacto: se habían calculado hashes de herramientas
  sobre el checkout Windows CRLF y no sobre blobs Git LF. Inventario read-only
  `7b7a261d-8491-4f16-bb81-b2fb761ba7fe` constató repositorio fuente y
  directorio de herramientas vacío; ningún artefacto ni release publicada.
  Reanudación `166192a8-3ff1-42bc-8c4f-20f8df31974d` Success/0: 144
  archivos, digest esperado, verificación posterior al rename, `activated:false`.
- Orden `7c3a2219-37e6-4627-a04b-825662a84be9` Success/0: assets
  auxiliares publicados por separado, manifest SHA-256
  `5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b`,
  tres archivos con permisos 0444 y directorio 0555, sin activar mounts.
- Inventario `8c3b1e22-a985-4187-b9ee-b669b41587ad`: la extracción
  aislada contiene WordPress completo, `wp-config.php`, directorios de
  plugins, temas y uploads. **No** reutilizar el `wp-config.php` extraído
  sin auditoría: podría contener secretos o endpoints comerciales.
- SSM `c7ee1078-de3c-4b30-94f6-10cac836531c` Success/0: 100 PHP del
  tema y Core sin errores de sintaxis usando la imagen WordPress fijada,
  `--network none`, filesystem read-only y contenedor efímero. No probó
  bootstrap de WP. Inspección `952004d6-7f32-4ff2-8714-c77268548158`:
  `wp-config.php` extraído usa variables Docker y contiene auth keys;
  **no se ha utilizado** para arrancar la candidata.
- Preflight `57e67ee1-9cc4-4ce3-b89b-cc30776f73fb` no concluyente por
  forma de invocar PHP mediante shell; red eliminada. Diagnóstico corregido
  `553221a1-3a3a-482c-b34d-4b26ec4c8668` confirmó red `internal`,
  intento HTTP bloqueado (`php -r` exit 0), sin proxy env, red eliminada.
  Esto no demuestra la ausencia de todos los canales comerciales dentro
  de WordPress: no arrancar la aplicación restaurada sin bloqueo y revisión.
- Ensayo funcional inicial SSM `ffe9f833-6e92-4205-828e-4b4d15aba7b2`
  bloqueado tras restaurar 72 tablas: Docker rechazó el bind anidado de
  cada font bajo el directorio de tema read-only (`docker:125`). Prueba
  separada `6aa55024-790c-454b-a3ac-86dd92970547`: el tema solo y el
  font solo funcionan, juntos fallan por filesystem read-only. Contenedores
  con credenciales retirados; red interna y volúmenes se conservaron para
  diagnóstico.
- `scripts/bakata_candidate_runtime_layer.py` compone **una versión nueva**,
  sin alterar BPR ni el manifest auxiliar: 144 archivos BPR y tres fonts,
  digest canónico de conjunto
  `80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc`.
  SSM `fbe989f5-6e43-4809-872e-9462efc011a5` Success/0 verificó 147
  archivos antes y después de publicar por rename. Docker
  `d0cb965f-1dc9-4147-a4f9-17cb2fe59c03` aceptó los dos binds concretos
  de esta versión compuesta (`exit 0`) sin ejecutar WordPress.
- Ensayo funcional v2 SSM `dd027100-9414-4f02-a2c4-94b17e4c81ef` se
  **bloqueó durante el reinicio**, sin recibo de éxito. Antes del fallo
  confirmó: 72 tablas restauradas, WordPress instalado, tema Bakatá y
  Bakatá Core, WooCommerce, Mercado Pago y Dropi activos, opción HPOS
  `yes`, dos binds absolutos read-only efectivos, sin puertos públicos.
  Todavía no acredita persistencia, medios ni rollback. Retiró contenedores
  y credenciales; conservó solo los volúmenes de diagnóstico v2 y la red
  interna. Investigar el reinicio antes de otra restauración.
- Diagnóstico `8bbdeebb-b728-4383-91b2-95b1199ebfb7`: tanto DB como WP
  reinician con `exit 0` y quedan `running`; el ensayo v2 consultaba WP-CLI
  antes de que MariaDB estuviera listo. V3 añadió esperas acotadas y SSM
  `0bc4df37-2e91-4877-95ee-cf4a52836d58` Success/0: WordPress
  instalado, cuatro plugins activos, tema activo, HPOS `yes`, dos binds
  read-only concretos, 72 tablas y lectura después del reinicio de ambos.
  Recibo inicial root-only:
  `/var/lib/bakata/restore-staging/rehearsal-20261208/wp-functional-receipt.json`
  SHA-256 `fb52c7d3aa6179e13d5a7eec60341e8959006dc2044364e3b740ee7d4c6cc104`.
  **Recibo de ensayo**, no de release comercial ni aprobación de migración.
- Verificación externa `4434fffe-da84-4d6d-a9d3-7eeed7e2070b` confirmó
  fuentes de ambos binds, cinco hashes de bytes *dentro del contenedor*
  (Core, tema y fonts), permisos 0444, imagen, red interna, sin puertos,
  sin restart automático y volumen persistente. Inicialmente `wpdrill`
  tenía únicamente `SELECT`, suficiente para WP-CLI pero no para navegar:
  GET internos inicio/admin/REST devolvieron 500, medio 200. Los directorios
  de tres plugins de terceros copiados tenían modo 0700 y root:root; SSM
  `9954e70d-d4b6-42a5-8978-df49b07a533f` corrigió **solo** 1.045
  directorios del volumen aislado a 0755, sin alterar la release.
- Core histórico ejecuta migraciones BCC durante `plugins_loaded` y REST.
  Los GET siguieron en 500 con usuario SQL read-only; `Store.php:164`
  indicó fallo de escritura. SSM `edceb7eb-dc1c-4af3-a6dd-2c9e4f63d954`
  otorgó al usuario *solo del clon* `SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX`
  sobre `bakata.*`, sin DROP/GRANT OPTION ni cambios de IAM o producción.
  Repetición `99877a4a-68d5-4dc2-8974-36817281406b`: inicio 200,
  REST 200, medio 200 y admin 302 (redirige a login, no se sigue).
  Constantes de runtime comprobadas en
  `f31bdc74-a05c-4238-8829-2ebda33aa6d6`: cron, HTTP externo, cambios
  de archivos y actualizaciones deshabilitados; staging activo.
  `70ca1c77-3c21-4150-89e7-9d0cadabc0d2`: WooCommerce 11.3.1 y Core
  cargados, HPOS habilitado vía `OrderUtil`, lectura CRUD de categorías;
  cero productos publicados en la consulta de muestra. No se leen órdenes.
  SSM `e832b24b-5222-4403-8338-adeb75465c38` retiró exactamente
  las redes y volúmenes de los ensayos fallidos v1/v2; v3 permanece aislado.
  Revalidación completa después de arrancar y reiniciar
  `85d2ca58-87d3-4cc3-af19-4dc82de93b3e` Success/0: los 147 archivos
  de la release compuesta conservan propietario, tipos, modos, conjunto
  exacto y bytes frente al artefacto BPR más el manifest auxiliar.
- Rollback negativo y real **solo de contenedor de ensayo**:
  `scripts/bakata_candidate_rollback_drill.py`, SSM
  `59b39382-0fcf-44d8-8cd2-986da390f2ea` Success/0. Una prueba
  BPR-only reemplazó temporalmente al WP aislado con los mismos volumen,
  imagen y red, pero mounts concretos sin fonts; el gate rechazó la
  ausencia de `inter.woff2`. Se retiró el trial y se restauró el **mismo ID**
  de contenedor original, su font y el HTTP home 200. Journal root-only
  `wp-rollback-journal.json`, estado `rolled-back`, SHA-256
  `0f4933cc3b0d0f2725dc9cedfc4a79f890812e91d5d827b625ba82f0d695606b`.
  Comprobación independiente `43ad6454-88b9-48db-940f-cdacf1ad0f63`
  Success/0: mounts compuestos read-only, WP y DB activos en red interna
  sin puertos, identidad original y ausencia de standby/trial. Esto
  demuestra rollback mecánico de un switch fallido, **no** compatibilidad
  de versiones históricas, rollback de DB, DNS/IP ni activación comercial.
- Full CI del SHA `76537837d1319f7cfe7d4ccedf0c7267b9d85037`:
  `ci.yml` [48196372128](https://github.com/donardi-1997/bakata/actions/runs/48196372128)
  y despacho BCI
  [48196372362](https://github.com/donardi-1997/bakata/actions/runs/48196372362)
  ambos `success`, seis lanes y `checks`. No aprueban cambios posteriores.
- Administración autenticada **solo en clon Docker interno**:
  `scripts/bakata_candidate_admin_drill.py`, SSM
  `c189b93a-5426-4686-9152-f87599a86b98` Success/0. Usuario
  administrador sintético con email `.invalid` y contraseña aleatoria
  root-only, sin notificaciones ni credenciales del respaldo: GET login
  200, POST login 302, cookie autenticada y GET admin 200 no vacío.
  WordPress redirige HTTP a HTTPS; se simuló exclusivamente la cabecera
  `X-Forwarded-Proto: https` que entiende `wp-config.php` para la ruta
  interna. **No acredita terminación TLS/Nginx ni sesión operadora real.**
  SSM independiente `98079faf-46de-4f50-b6c3-148fe1df95a0` Success/0:
  usuario sintético ausente, archivo de contraseña ausente y recibo root-only
  0600 `admin-probe-receipt.json` SHA-256
  `7bed8bf0f6dcc1d3c865da6aa340495917905c7015ae9633fdce8ae367fcac1c`.
- Infraestructura (inventario read-only): SSM candidato
  `22d79487-2f84-40b4-b3af-21ba5b899ff9`: Nginx instalado pero
  inactivo/disabled, certbot timer disabled, broker y demás unidades
  específicas aún `not-found`, `/etc/letsencrypt/live` ausente.
  SSM original `f027f9e6-c715-48bc-98d5-3acdeae63139`: broker socket,
  servicio y renovación PKI activos; Nginx/certbot activos; timer de
  censo Dropi deshabilitado. No se detuvo ni cambió ninguno.
  Los bytes LF de fuente broker y cuatro unidades systemd originales
  coinciden por SHA-256 con las fuentes versionadas; no se copiaron
  `account.env`, credenciales AWS, claves PKI ni certificados.
- Se preparó **solo fuente inerte**, no instalación del broker:
  SSM `9a626a3b-5d88-4766-8901-ee7769aa785a` Success/0 depositó
  seis archivos versionados (broker, PKI y cuatro unidades) bajo
  `/var/lib/bakata/restore-staging/rehearsal-20261208/inactive-broker-pki-source-v1`
  con directorio privado 0700 y manifest root-only SHA-256
  `8e8c63d7d8a3f01e5f1b10f2b6d7ae959b83738d71e18aa50514022489850974`.
  SSM independiente `57510385-b49c-42de-8139-c328cc8c0069` Success/0
  comprobó 6/6 hashes y modos, ausencia de unidades cargadas y de
  `account.env`, `aws-config` y clave CA. **No afirmar broker/PKI
  operativos**: faltan identidad de servicio, instalación transaccional,
  credenciales nuevas de mínimo privilegio, PKI nueva y ensayos fail-closed;
  socket/timer deben seguir apagados hasta su aceptación.
- Full CI del SHA `3e50fd5d99ed31dc8a694da274496a0eea089527`:
  despacho BCI
  [48197402788](https://github.com/donardi-1997/bakata/actions/runs/48197402788)
  `success`, seis lanes y `checks`. No aprueba el siguiente commit.
- Full CI del SHA `39387152c700342e679509a4c2ec91568aa599a7`:
  despacho BCI
  [48198158046](https://github.com/donardi-1997/bakata/actions/runs/48198158046)
  `success`, seis lanes y `checks`. No aprueba el siguiente commit.
- Inventario original read-only `14d26058-5586-4f18-972c-0b077d389606`:
  backup y Control Host tienen timers habilitados; censo Dropi sigue
  deshabilitado. SSM `a2b87376-6c8a-493f-8ea7-cf3c063d5852`:
  `nginx -t` pasó, vhosts `bakata-default-deny`, `bakata-dev` y
  `bakata-main` habilitados; certificados actuales de `bakata.store` y
  `dev.bakata.store` vencen en febrero de 2027. No se leyó ni copió clave
  privada. Los cuatro archivos unit de backup/Control Host originales
  coinciden por digest con Git; **no deben instalarse tal cual**:
  `bakata-backup.service` se define como backup de desarrollo y ejecuta
  `bakata-backup-dev`, mientras `bakata-control-host.service` referencia
  `/root/.aws/credentials`. Primero diseñar backup del proyecto candidato
  y binding de identidad/credenciales específico; mantener ambos timers
  ausentes en la candidata. Nginx no debe escuchar puertos ni servir
  comercio hasta disponer de configuración y certificado nuevos revisados.
- Preflight de pipeline **read-only** `scripts/bakata_candidate_readiness.py`
  (no instalador ni recibo): SSM `f11a4ec8-476e-4876-a7d9-102e63f6cf8a`
  terminó `Failed/2` **por diseño**, `status=blocked` y
  `deployment_authorized=false`. Verificó WP/DB, red interna y binds;
  faltan recibo de activación, certificado TLS, Nginx activo, broker,
  backup y Control Host. Censo comercial permanece inactivo. Su contrato
  offline asegura que incluso un fixture con todos los checks en `true`
  no pueda afirmar autorización, activación ni cutover. No tratar el
  exit 2 deliberado como fallo de restauración ni el checklist como GO.
- Full CI [48201840692](https://github.com/donardi-1997/bakata/actions/runs/48201840692)
  `success` para `c9399ac7c156b86091a47deac590b30bdf657423`, seis lanes y
  `checks`. Instalación inerte del broker ejecutada con ese gate. SSM
  `5a0804c0-c19f-4df5-817b-2257a6b0545e` devolvió `blocked/2`: el
  runtime y units sí se escribieron pero faltó el recibo; no reportar esa
  primera ejecución como éxito. Verificación y reconciliación explícita
  `b28546d0-6292-4c97-b5ca-e04f2e7daac8` Success/0: runtime exacto
  `c1e2c918ba386c088c2ed1cd7d4efc788a4f4bcb382f755dd7bdd1e09a1a0a8f`,
  units bytes/modos correctos, `boto3` como broker, servicio
  `inactive/static`, socket `inactive/disabled`, sin configuración AWS.
  Recibo `3073412a9c8bd6a199b9251af4e6a39eaf7212e81f45e096c52ccbbcea716428`
  conserva la referencia al intento parcial. No hubo apertura de socket ni
  operación comercial. El servicio sin `[Install]` es `static`, no debe
  exigirse incorrectamente estado `disabled`; inactividad es obligatoria.
- Diagnóstico del backup candidato: el primer intento `176c78f9…` falló;
  WordPress fue reiniciado y verificado running por `82eb8df0…`. El clon
  no hereda `MARIADB_DATABASE`; SSM `9f96e93b…` diagnosticó
  `No database selected`. El único esquema aplicativo verificado por
  `f66ce45c…` es `bakata`. La herramienta versionada se corrigió para exigir
  ese único nombre y nunca dump con variable vacía. El recibo de backup
  aún NO existe; no se ha repetido el snapshot antes del gate del fix.
- Trust anchor AWS del writer Dropi está activo para la original; su
  certificado coincide con CA original `e9a890f13732ac4fa2d7503c1377cd7d719d01dc19857787d6a296922fa0d8fd`
  (AWS read-only y SSM original `2b606cc3…`), no con CA candidata
  `f2d97e92…`. No sustituir el anchor compartido: cortaría identidad de
  producción original. Requiere binding independiente para candidata.
- Binding AWS candidato creado sin copiar identidades originales: anchor
  `76815eb8-033f-4bdc-9fe3-552797737012` y perfil
  `0f0408cd-2908-4988-8640-9a0e34379230` deshabilitados; rol
  `BakataCandidateDropiCredentialWriter`, sesión 900 s, CA `f2d97e92…`.
  La primera política habría permitido sustituir el secreto Dropi activo
  del mismo patrón; se corrigió antes de asumir el rol: Create exige
  RequestTag/environment=candidate; Describe/Put exigen
  ResourceTag/environment=candidate. Simulación IAM 27/27: sólo esas
  operaciones con tag candidato permitidas; Get/Delete/Restore/Update/
  etiquetado/rotación/PassRole/AssumeRole y recursos production denegados.
  Esto no es prueba real STS ni permiso contra secretos reales; el broker
  sigue sin abrir. Falta secreto candidato separado y binding explícito.
  Full CI writer 48203872066 falló por hash fuente obsoleto en instalador;
  se actualiza pin a `440cf1eb…`, no se elimina verificación.
- Backup candidato **real y restaurado** tras Full CI 48204672790 success
  para `137c831091d4f9bf933aa51c4a436d84764de501`: SSM
  `8d18d7af-e75c-4175-9ef6-8fb69d22fc4e` Success/0 creó
  `backup-20261209T012828Z`, recibo root-only
  `7ce698a7318fa4faaa08fee71e12048a8a5807fc13b48356186b5604482178db`;
  el escritor WP aislado se detuvo y reinició. SSM
  `d7392e68-e620-41f8-9cfb-d8f1c37012dd` Success/0 importó el dump en
  MariaDB desechable `--network none` y extrajo WP: 72 tablas y 10099
  archivos, contenedor/volumen temporal eliminados antes del recibo
  `35c97418bab742c52ace84eb0a25727ea9fb278204c46dfabf91f9363713617b`.
  Es recuperación verificada en recursos desechables, NO una tienda
  servida ni activación comercial; no se usó script ni bucket de Dev.
- Control Host candidato tiene rol separado
  `bakata-candidate-control-host-evidence`, trust solo
  `BakataProdSSMRole/mi-071156ed6317fad48` y PutObject únicamente en
  `observability/host/candidate.json`. El rol original sigue confiando
  solo en `BakataDevSSMRole/mi-03c850e1e5e8f0cc5`; no se cambió. El
  observer específico evita checkout legacy, Dev, secretos de clientes,
  `/root/.aws/credentials` y metadata. Falta instalarlo con gate y probar
  publicación/versionado real; timer sigue ausente.
- PKI independiente de la candidata: SSM `d5be66e0-1fbd-4838-8767-e2e363fffbec`
  creó CA y cliente nuevos sin copiar claves; el primer certificado CA
  conservó la vigencia histórica incorrecta de 10 años. Se corrigió **solo
  el certificado público**, conservando la clave CA, con
  `scripts/bakata_candidate_pki_correct_validity.py` (SSM
  `d577f8cc-588a-411c-86da-babda537bc91`, `Success/0`). Recibo root-only
  SHA-256 `30a8899e6701dbf436031582e55a85c488434cb88cbe1781f9dc7eefe348d27f`;
  fingerprint CA final `f2d97e92047ab1b710336a0d53390bd621f6e2885e1a75e2480180d7d67c7d82`.
  Verificación independiente SSM `ff91e810-9045-4d18-b669-65e69c659ea9`
  `Success/0`: CA restante 364.9998 días, hoja 89.9978 días, cadena
  clientAuth válida, CA key `0400`, recibo `0600`, socket ausente.
  SSM `5045c410-719f-4d7e-a3ba-0d9e2df08239` confirmó broker puede
  leer cliente pero no CA, `www-data` no puede leer clave cliente.
  Trust anchor AWS sin modificar; no hay acceso comercial ni recibo de
  activación. El recibo inicial 10 años se conserva como evidencia histórica
  y **no** debe usarse para aprobar la vigencia actual.

## Reconciliación posterior — Control Host y writer candidato

- Control Host: el unit systemd propuesto carecía de proveedor SDK bajo su
  entorno restringido. Se eligió SSM State Manager exclusivamente para la
  candidata, sin cambiar IAM ni copiar credenciales. La asociación real
  queda registrada en `infra/ops-control/candidate-host-evidence-binding.json`.
  El documento fija la versión 1, la procedencia CI y el destino literal.
  Dos ciclos exitosos: `97afd9ce-a9da-4d6d-98f3-57fbc6d6cf9c`
  (2026-12-09 01:45 UTC) y `cfc5429d-a19b-4305-9c04-f4a8dcf2de63`
  (02:15 UTC). La ejecución publica exclusivamente candidate.json.
  El timer local permanece ausente. La asociación debe retirarse antes
  del corte; no representa aceptación del observer productivo definitivo.
- Full CI [48209065089](https://github.com/donardi-1997/bakata/actions/runs/48209065089)
  aprobado para `23754e8897318a262c83ccd76f75a98085ff180a`:
  seis lanes y checks. El broker candidato usa un nombre distinto.
  Política inline y session policy reconciliadas por readback exacto
  con `candidate-dropi-writer-policy.json`. Recurso candidato existente,
  etiquetado environment=candidate, sin versiones. El secreto comercial
  conserva sus versiones. Simulaciones: 72/72 propuesta, 66/66 rol real;
  pruebas unitarias del broker 8/8. No equivalen a identidad STS real.
- Inventario SSM `6e8cb995-621c-4382-b382-1cf74e0a75a1`:
  runtime histórico c1e2c918..., cadena cliente válida, socket y servicio
  inactivos, aws-config y account.env ausentes. El intento posterior de
  actualización remota fue bloqueado por el control de seguridad de la
  herramienta; no se afirma instalación, journal nuevo ni rollback
  probado. El instalador anterior exige ausencia de destino y no es un
  actualizador idempotente. El contrato pendiente se define en
  `docs/candidate-broker-upgrade-contract.md`.

## Gates pendientes

1. Completar verificación de admin sobre TLS real, cero egress de todos los
   procesos comerciales y rollback transaccional de código+datos+infra.
   Los siete medios imagen fueron validados por HTTP interno (`10ce0bb7-...`,
   7/7 códigos 200 y longitudes exactas). El rollback aislado de mounts
   descrito arriba no prueba rollback de datos ni cambio comercial.
   `scripts/bakata_candidate_wp_drill.py`
   prepara una prueba separada: red
   Docker `internal`, ningún puerto publicado, límites de memoria, MariaDB
   con scheduler apagado, usuario WP con permisos restringidos al esquema
   del clon (el código histórico requiere DDL/DML para inicializar BCC),
   secretos y ocho salts nuevos en archivos root-only, WP cron/updaters/
   HTTP externo desactivados, sin reutilizar `wp-config.php` del respaldo.
   Verifica mounts absolutos de la release compuesta (código BPR y los fonts
   con contratos de procedencia separados), copia solo
   WooCommerce, Mercado Pago, Dropi y uploads a un volumen nuevo, lee estado
   WP/tema/plugins/HPOS y reinicia servicios. Un fallo preserva volúmenes
   para diagnóstico y retira contenedores con credenciales; **no confundir
   ese ensayo con la instalación comercial ni un recibo de despliegue**.
2. Montar release concreta y los tres assets auxiliares en rutas absolutas
   no mutables; `create_host_path:false`; recrear WordPress/CLI porque Docker
   fija el bind mount en la creación del contenedor. Verificar mounts efectivos
   y contenido antes de escribir recibo de **instalación** durable. El recibo
   de staging no sirve como autorización ni como prueba de activación.
3. Configuración, datos, broker, PKI, Nginx/TLS, servicios y backups requieren
   auditoría selectiva; no copiar identidades de la máquina anterior. Mantener
   lectores y timers apagados hasta aceptación aislada.
4. Full CI exitoso para SHA exacto y prueba operativa de backup restaurable;
   sincronización final consistente sin duplicar pedidos, ventana, transferencia
   de IP y reversión verificadas. Requiere autorización **específica final**
   antes de transferir IP o habilitar tráfico.
