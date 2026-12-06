# Registro de avance MVP autónomo — 2026-12-06

Este documento registra el estado del trabajo al corte de integración del PR
#199; no es un indicador en vivo del estado posterior del repositorio.

## Base y control de cambios

- Base revisada: `origin/main` / `HEAD` `88e301664d715861eded7135601858264bd4ebc1` (incluye #198).
- CI de `main` para ese SHA: run `47605640463`, `checks` exitoso.
- Código publicado en la rama `autonomous/mvp-2026-12-06`, commit `222bcba69813ec10e8cc3961af1b556c95a4c12d`; el head validado al corte era `46b289aa3cbb1a6dca5e5c143cac3055823b173f` (seguimiento documental).
- PR #199 estaba abierto como draft, limpio contra `main`; sus seis lanes paralelas y `checks` estaban aprobados.
- Full CI autoritativo para ese head: run `47608597929`, conclusión `success`, SHA exacto `46b289aa3cbb1a6dca5e5c143cac3055823b173f`.
- Al corte de este registro, no se había integrado ni desplegado.
- Producción continúa en el último SHA confirmado por el propietario, `49f338d`; no se volvió a consultar ni modificar AWS en esta sesión.

## Cambios técnicos locales

### BIF / búsqueda fundamentada

- Las referencias manuales ahora deben ser relevantes para el tipo de producto y preservar sus medidas antes de ofrecerse al selector.
- `LIMPIA VASO` conserva únicamente la hipótesis específica con cepillo, ventosa y vaso/copa; no generaliza por ID ni certifica equivalencia.
- La salida de búsqueda fundamentada vuelve a filtrarse contra la observación original, no solo contra la frase elegida.
- No se llamó Bedrock, AgentCore ni ningún proveedor; no se repitió el piloto 324 ni se persistieron referencias nuevas.

### COD / WooCommerce HPOS

- La lectura HPOS incluye el método real de pago y `confirmCod()` rechaza pedidos que no sean COD.
- El salto a `processing` permanece bloqueado para impedir fulfillment de un COD impago.
- Un fallo con pedido comprobablemente intacto libera solo el claim de deduplicación y permite reintentar con la misma clave; ante resultado incierto se conserva el claim.
- El COD sigue pendiente/no pagado y el preview de fulfillment permanece restringido. No se crearon pedidos reales, cobros ni despachos.

## Validación local

- `python scripts/bci.py fast`: aprobado en el árbol de trabajo basado en `88e3016`; 76 pruebas BCI, inventarios de dependencias/seguridad/workflows, diseño, CSS y ambos Compose checks.
- `python scripts/bci.py affected --plan-only`: clasifica las rutas como `shared`; el plan conservador exigió Full CI con `offline_contracts`, `backup_restore`, `store_runtime`, `browser_admin`, `browser_catalog` y `browser_commerce`.
- Suites de inteligencia: `test_grounded_query` 7, AgentCore/worker/operador 18, observed-market 3, matching 7 y market-run 17, todas aprobadas.
- PHP 8.3 en contenedor local: todos los tests BCC offline y lint de `src/WhatsApp/*.php` aprobados. `test-bcc-runtime.php` se omite fuera de WordPress; sus casos HPOS desechables requieren confirmación de `store_runtime` en Full CI.
- Full CI de PR #199 valida el runtime WooCommerce/MariaDB y la regresión COD en órdenes sintéticas; no valida medios de pago QA ni autoriza acciones comerciales.

## Revisión de PR y bloqueos

Inventario GitHub consultado el 2026-12-06:

- #177 continúa draft, head `c0508ae0`, en conflicto con `main`, sin checks vigentes en su head actual. No fusionar ni repetir su corrida BBA parcial. La revisión local recomienda rescatar solo fixtures/contratos offline; el preflight anterior observó cuenta AWS distinta a la autorizada y falta evidencia/permiso `GetObjectVersion`.
- #179 y #180 continúan draft, apilados sobre ramas BPR/BLV; el inventario actual no presenta checks en sus heads.
- #182, #183 y #185 continúan draft y detrás de `main`; sus checks verdes son de heads previos. La revisión de #182 confirma que el cálculo de offset es aritméticamente correcto solo si el contrato remoto es base-cero, todavía no verificado; su workflow tampoco prueba el flag nuevo. Mantener desactivado y draft hasta cubrirlo en CI y verificar contrato autorizado.
- #185 está bloqueado además por decisión OC-1 pendiente sobre implementación de lease duplicada con #180. Su CI es del SHA antiguo, no demuestra recuperación/backup en host activo y no autoriza rebase, QA ni producción. Mantener ambos drafts intactos hasta resolver el orden.
- Al corte, #199 era el único PR creado en este tramo; no se cambiaron otros PR. La rama publicada contenía los cambios en revisión y este registro.
- No se modificó AWS, QA ni producción.

Persisten los gates comerciales: checkout QA sin medio de pago confirmado; Mercado Pago requiere compatibilidad QA, sandbox, callback/webhook y E2E autorizados; BBA conserva el resultado parcial/ambiguo y el bloqueo de acceso S3; fuentes/costes/equivalencias BIF requieren autorización y verificación. No hay aprobación de primera venta.

## Costos y siguiente paso

- Gasto AWS/Bedrock/AgentCore/proveedor: USD 0 en este tramo; sin llamadas externas comerciales.
- GitHub Actions: dos despachos Full CI (#47608170618 y #47608597929) y un workflow de PR (#47608582018); el cargo/cuota incremental no está disponible en este checkout.
- Siguiente paso: cerrar la revisión técnica independiente de #199; si no hay hallazgos, integrar solo el código ya validado. Luego avanzar con la aceptación de gateway en sandbox QA, sin cargos reales. Mantener cualquier despliegue bloqueado por sus gates independientes.

## Addendum — corte previo a commit/Full CI de las correcciones de #199

- En el head documental `feb8aa1`, Full CI `47609782045` y el workflow de PR
  `47609765707` concluyeron exitosamente para el SHA exacto
  `feb8aa1d6cc5a1017208e07e10ad84a18f4caec1`; esos resultados no cubren las
  correcciones locales descritas abajo.
- BIF ahora rechaza dimensiones/valores medidos no observados en el candidato,
  incluido conteo de paquetes; cubre singular/plural y formas `2-pack`,
  `pack x 2` y `set de 2`. El matcher ordinario requiere la misma dimensión y
  los mismos valores medidos en comparación uno-a-uno; no compara un listing que
  omita medida o cantidad conocida. Multiplicadores `2 x 500 ml`, `2x500ml` y
  `500 ml x 2` conservan la cantidad; un número de medida después de `pack` no
  se confunde con unidades del paquete. `1.000` y `1,000` unidades se interpretan
  como 1000, y conteos fraccionarios inválidos fallan cerrados. Conteos discretos
  exigen igualdad entera exacta; tolerancia 10% queda solo para medidas físicas.
- COD: duplicados `in_progress` nunca informan éxito, incluso si `processing`
  ya es visible; únicamente la llamada propietaria puede completar el claim al
  regresar y confirmar el estado. El adaptador Woo real sigue rechazando
  `processing`. Fallos comprobados sin cambio liberan su claim; lectura incierta
  o evento legacy sin detalle queda bloqueado para conciliación manual, sin
  expiración automática que pudiera solapar procesos.
- Regresiones focales locales: matching 9, grounded query 10, AgentCore
  discovery 8 y contratos COD PHP aprobados. `bci fast` aprobó (76 pruebas
  BCI, inventarios, diseño, CSS y Compose); PHP 8.3 lint y pruebas BCC offline
  aprobaron; el test Woo runtime se ejecuta solo en `store_runtime` CI.
- La ejecución agregada de todos los tests Intelligence directamente en
  Windows no es compatible con este host (`fcntl`, `sqlite3.setlimit`, OpenSSL
  Unix y expectativas POSIX de permisos/newlines). Se conserva como limitación
  de entorno; las suites afectadas de este cambio sí pasaron focalmente y CI
  Linux es el gate autoritativo.
- La revisión independiente final COD concluyó sin bloqueos: no se expiran
  claims ambiguos por tiempo y no se reporta éxito de un duplicado mientras la
  llamada propietaria siga en curso. Revisiones BIF hallaron brechas de
  parser/matching; se añadieron regresiones, incluida la distinción entre
  `pack 500 ml` y cantidad 500, y la revisión independiente final del matcher
  concluyó sin bloqueos. `affected --plan-only` clasifica el conjunto como
  `shared`, por lo que Full CI y sus seis lanes son obligatorios.
  El árbol local todavía requiere commit, push, Full CI exacto y checks nuevos
  de PR antes de cambiar el draft o integrar. No se operó AWS, QA ni producción.
- Costo AWS/Bedrock/proveedor: USD 0 en esta revisión. El costo incremental de
  GitHub Actions no está disponible; el Full CI exacto de estas correcciones
  aún debe despacharse.

## Addendum — estado posterior al merge de #199

- `main` está en `bda09b302069b8da80a70d1bab0b8d76e93588fa`; #199 se integró
  desde `bff63aff7a91eda3f5484eeff9baf3601b301f91`. Full CI exacto
  `47613777641` aprobó ese head y el workflow de `main` `47614284566`
  aprobó el merge. Esto integra código; no autoriza release ni operación.
- PR draft #200 (`0a8ace00c4ebd41f8bf4f0aeeee3ca4e4aaab8a4`) verifica el
  contenido real del tar de backup QA contra el inventario, rechaza cruces de
  dispositivo/rutas absolutas e incluye regresiones. `test_bpr_*.py` Linux:
  91 aprobadas, 1 skip específico de Windows; `test_bpr_qa_backup_gate.py`:
  15 aprobadas. Full CI `47618247878` concluyó `success` para el SHA exacto
  `0a8ace00c4ebd41f8bf4f0aeeee3ca4e4aaab8a4`. No se capturó ni restauró un
  backup activo; mantener el PR draft hasta evidencia de recuperación real.
- PR draft #201 (commit de código `e5c90c9`, rama
  `autonomous/mp-webhook-compose-2026-12-06`)
  versiona el webhook solo en WordPress, apagado por defecto y sin secreto en
  el Compose inicial. El ciclo de vida exige `deploy --enable-webhook` para
  activarlo, no persiste la aprobación, oculta el secreto cuando está apagado
  y apaga aprobación/secreto en rollback. Actualiza hashes del manifiesto y
  conserva el hash exacto de Compose previo para rollback.
- En #201: `bci fast` aprobó (76 pruebas); contrato BQI de ciclo de vida,
  configuración Compose default-off y 26 mutaciones negativas aprobaron.
  Validación operativa sintética y compatibilidad de Compose anterior para
  rollback aprobaron; 7 mutaciones adicionales fueron rechazadas. Pruebas PHP
  offline de firma, runtime, preview (33 checks) y cart guard (671 contratos)
  aprobaron. El test que requiere WP-CLI no se ejecutó fuera de su fixture de
  WordPress y queda para CI. La validación informa `runtime=NO-GO`.
- `affected --plan-only` clasifica ambos cambios como `shared`; antes de
  integrar se requiere Full CI para el SHA exacto final, incluido este addendum.
  Ambos PR siguen draft. No se activó callback, sandbox,
  checkout, Mercado Pago, QA ni producción; no hubo pedidos, cargos,
  reembolsos ni llamadas AWS/proveedor.
- Pendientes externos sin resolver: aceptación escrita de QA/OC-1, revisión de
  compatibilidad efectiva Mercado Pago 8.11.0 con WooCommerce 11.3.1/HPOS/Blocks,
  verificación de `notification_url` y Webhook firmado, y evidencia de
  restauración de backup en host activo. BBA sigue bloqueado por identidad/
  permiso `GetObjectVersion`; BIF no dispone aún de fuentes autorizadas para
  costes, demanda y resultados financieros reales.
- Gasto AWS/Bedrock/proveedor: USD 0. El repositorio es público; el costo o
  cuota incremental exactos de GitHub Actions no están disponibles en el
  checkout. No se publica producto ni se autoriza primera venta.

## Addendum — estado de #201 y latch de recuperación RC3

- El fix BPR de #201 en `291aa19416d864c24dc2f0df91302bda11f9d862` acepta el
  digest anterior de Compose únicamente cuando coincide exactamente con el
  pin aprobado; hashes arbitrarios o malformados siguen rechazados. Full CI
  `47619686729` concluyó `success` para ese SHA exacto: seis lanes paralelos y
  `checks` aprobaron. Es evidencia de CI, no autorización de release.
- #201 permanece draft y sin activación de webhook, sandbox, QA o producción.
  Continúan pendientes la decisión OC-1, compatibilidad efectiva del gateway,
  verificación de callback/firma y evidencia de restauración integral activa.
- Revisión de #183 confirmó una brecha: el proceso RC3 libera `flock` al salir
  aunque retenga `state/in-progress`; backup y Dropify podían seguir porque no
  consultaban ese latch. En el worktree `bakata-rc3-marker-latch` se añadieron
  guardas bajo lock para RC3, backup, snapshots directos y preflight Dropify;
  el marker nunca se borra automáticamente y los fallos de recuperación lo
  conservan. El snapshot requiere/valida el lock apropiado, incluso en el caller
  aislado BQI QA; una identidad QA solo se acepta con rutas/entorno canónicos.
- El cierre de #183 quedó en `a5d7d6a4626d7f1e095fc7aef0ac24cbf9ca5464`,
  publicado en la rama `chatgpt/prod-manual-rc3-release`. `bci fast`, las
  pruebas focales BPR/Dropify, sintaxis LF normalizada y `affected --plan-only`
  pasaron; Full CI `47626946252` concluyó `success` para ese SHA exacto
  (seis lanes y `checks`). La revisión estática independiente no halló P1/P2.
- El drill de restore ahora rechaza Windows/MSYS/Cygwin antes de Docker y
  credenciales: Git Bash no aplicaba ACL privada `0700`; se limita a Linux con
  Docker local y lock canónico. El PR #183 sigue draft y `BEHIND` de `main`
  (`bda09b3` al consultar); no rebasar ni integrar conforme al gate vigente.
  En el último sondeo sus lanes, `checks` y pruebas de recuperación pasaban,
  pero `catalog-package` seguía pendiente. No se instalaron scripts en
  `/usr/local/sbin` ni se operaron hosts.
- #201 recibió el registro de compatibilidad MP en `f1a5b723633647d99c16fb3fb35cba2987299527`; Full CI `47626481657` fue `success` para ese SHA exacto. Sigue draft y sin activar webhook ni checkout: la matriz WC 11.3.1/HPOS/Blocks y firma efectiva permanecen en HOLD.
- PR #200 (`0a8ace00c4ebd41f8bf4f0aeeee3ca4e4aaab8a4`) tiene Full CI `47618247878` y checks requeridos verdes para el SHA exacto; auditoría estática independiente pendiente al momento de este registro. Sigue draft hasta resolver la evidencia operativa de restore activo; no se capturó ningún backup activo.
- No se consultó AWS ni se operó Dev, QA o producción; gasto AWS/Bedrock/AgentCore/proveedor USD 0. El costo incremental de GitHub Actions no está disponible en el checkout.

## Addendum - verificación pública de Mercado Pago WooCommerce 8.11.0

- Fuentes oficiales revisadas el 2026-12-06: [plugin y changelog de WordPress.org](https://wordpress.org/plugins/woocommerce-mercadopago/), [paquete 8.11.0](https://plugins.svn.wordpress.org/woocommerce-mercadopago/tags/8.11.0/woocommerce-mercadopago.php), [release de Mercado Pago](https://github.com/mercadopago/cart-woocommerce/releases/tag/v8.11.0) y [WooCommerce 11.3.1](https://developer.woocommerce.com/2026/11/19/woocommerce-11-3-1/).
- 8.11.0 declara compatibilidad HPOS y Checkout Blocks, pero su encabezado solo indica `WC tested up to: 11.0.1`; no hay evidencia oficial de prueba para la combinación exacta WooCommerce 11.3.1 + HPOS + Blocks. No se infiere incompatibilidad, pero el gate QA permanece HOLD.
- La `notification_url` que envía el plugin puede prevalecer sobre la URL global de la integración. El código público distingue IPN para Basic/Checkout Pro y Webhooks para otros flujos. Mercado Pago documenta firma `x-signature` para Webhooks y ausencia de firma validable para IPN; en la ruta de Webhook 8.11.0 consultada no se encontró verificación visible de esa firma. Esto se registra como falta de evidencia para el requisito de callback firmado, no como vulnerabilidad confirmada.
- Próximo gate comercial: prueba únicamente en sandbox QA de la matriz exacta, inspeccionar la URL efectiva enviada, verificar rechazo de firma inválida antes de mutar pedidos y comprobar reintentos idempotentes. No crear cobros/pedidos reales ni activar checkout; requiere además los gates OC-1/aceptación QA previos.
- Gasto AWS/Bedrock/AgentCore/proveedor: USD 0; no se accedió a cuentas ni se operó la tienda.

## Addendum - integración BLV y preflight AWS, 2026-12-06

- PR #200 se integró como commit de merge `3a0289c13fb7f814a66f030be7b1f4bf488e953c`. Su head probado `22c086de138832e6f7c8647ac4f925df9ca02655` y el merge tienen el mismo tree `c22cd715b27d06ec0acaa76c3a36cf30a8780d3b`. Full CI `47628516895` y checks del PR pasaron para el head exacto; el workflow `Foundation checks` del push a `main` (`47629075009`) seguía en curso al registrar esto.
- La auditoría halló y cerró el caso de bind mount con `st_dev` igual, comparando `mnt_id` por descriptor y fallando cerrado sin `/proc/self/fdinfo`; 18 pruebas focales pasaron. El merge solo integra tooling: no se capturó/restauró backup activo, no se desplegó nada y el gate operativo BLV continúa.
- #183 permanece draft y detrás de `main`; no rebasar ni integrar. #201 permanece draft/HOLD comercial: Full CI `47626481657` aprobó el SHA `f1a5b723633647d99c16fb3fb35cba2987299527`, pero no prueba compatibilidad del gateway ni firma efectiva.
- Preflight AWS de solo lectura: una consulta STS confirmó que hay una identidad assumed-role disponible; no se registraron ARN/cuenta y no se ejecutaron llamadas IAM, Bedrock, AgentCore, S3, deployments ni cambios. No usar la identidad general para aprovisionar; falta confirmar y definir el rol específico de BBA con permisos mínimos.
- Gasto AWS/Bedrock/AgentCore/proveedor: USD 0. El coste de GitHub Actions no está disponible; ningún pago ni pedido real se creó.
