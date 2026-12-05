# Bakatá — dos ambientes, una rama principal

Decisión del propietario, 2026-12-05: no usar Dev. QA y producción únicamente.
Ramas feature temporales, PR, CI, main. No ramas permanentes por ambiente.
La promoción se identifica por commit completo y digest del artefacto, no por
nombre de rama mutable.

## Estado vigente de integración — 2026-12-05

- El job automático histórico `deploy_dev` fue retirado de `ci.yml` en #163.
  `main` ejecuta validaciones, no despliegues automáticos; los workflows QA
  disponibles son manuales y requieren autorización explícita.
- PR #157 (BIF), #158 (BBA), #159/#164/#170 (BPR), #166 (recuperación BQI) y
  #146 (BTH) están fusionados como código. Ninguna de esas fusiones autoriza
  cambios en QA activo, producción, DNS o acciones comerciales.
- PR #156 se cerró sin merge; evidencia seleccionada y su documento de
  aceptación se conservaron con procedencia en #166. #171/#173 (BQI/BLV) se
  integraron después como código, sin endpoint ni despliegue. Los drafts
  abiertos #169, #172 y #174–#177 (BIF, pagos/BQI, BIF, BPR, backup QA y BBA)
  siguen pendientes de sincronización/revisión según sus gates; ver
  [`docs/integration-status-2026-12-05.md`](integration-status-2026-12-05.md).
- Solo existen QA y producción como ambientes objetivo. El nombre histórico
  `bakata-dev-2gb` corresponde al destino productivo; no restaurar un entorno
  Dev ni invocar los wrappers/documentos de despliegue históricos.
- El workflow BPR produce un plan bloqueado; no hay adaptador productivo. Esta
  coordinación no ejecutó workflows manuales ni modificó servicios.

## Inventario confirmado (solo lectura)

- QA: bakata-qa-2gb, 34.197.184.42, qa.bakata.store, SSM mi-0a10430256ad6f22d.
- Destino del tráfico público: bakata-dev-2gb (nombre histórico),
  98.86.5.107, bakata.store / www.bakata.store / dev.bakata.store.
  SSM mi-03c850e1e5e8f0cc5. Tratar como producción.
- Ambas instancias running, SSM Online. DNS IPv4 observado desde QA
  mediante SSM 83a6117c-0dea-4960-8236-cf9182fe2fbd.
  Esto no verifica el virtual host, build, base de datos ni rutas de pago.
- El merge de BIF #157 ejecutó el job histórico `deploy_dev` antes de que este
  se retirara en #163. Esa ejecución antigua no describe el flujo vigente.
- No cambiar DNS, nombres de instancias, datos, cuentas de proveedor ni
  configuración del sitio público para establecer esta política.

## Fase 1 — retirar CD histórico (completada en #163)

El job `deploy_dev` se retiró de `ci.yml` en #163 sin cambiar el check
requerido. El push a `main` en `f74608f` pasó Foundation (`47563689640`) y BQI
offline (`47563689663`). #158 y #159 ya están fusionados y no restauraron ese
job. No se revocaron roles IAM ni documentos SSM históricos; la retirada no
detuvo comandos previos ni equivale a una revocación IAM.

## Fase 2 — QA (manual y autorización-gated; no ejecutada aquí)

Los workflows QA son manuales y no se invocaron en esta coordinación. El
candidato y sus cambios/respaldos existentes no se sustituyen ni se alteran
mediante un merge de código. La recuperación BQI está integrada como archivos
versionados en #166; sus checks offline no autorizan ni reemplazan el
preflight, backup/rollback o aceptación operativa del servicio QA. No habilitar
despliegue automático desde `main`.

## Fase 3 — producción

Reusar el contrato BPR (#159), ya integrado como código. El release debe ser el mismo artefacto
identificado por digest que se validó en QA, con evidencia, backup, preflight,
smoke no mutante, revisión de migraciones y rollback seguro. Environment
production protegido, autorización humana explícita y ventana; ejecución
manual, nunca automática por push a main. Rol/documento SSM separados.
No promover DB, secretos ni datos QA a producción. No restaurar una copia
antigua sobre operaciones financieras posteriores. La promoción real está
bloqueada hasta contar con un adaptador de destino aprobado.

Estado: fase 1 completada en #163; QA conserva gates manuales; la promoción a
producción y la activación comercial siguen **BLOCKED / NO-GO**. No se habilita
captura real de proveedores, pagos, ads, cron ni Bedrock adicional.

## CD-02A — artefacto de código propio

`scripts/bpr_qa_artifact.py` genera un ZIP determinista sin sobrescritura a partir de blobs Git del SHA completo. Incluye únicamente tema bakata y plugins bakata-core y bakata-agent-dashboard; no empaqueta .env, base, uploads, plugins de terceros, MU plugins ni configuración de host. Verifica límites, rutas, archivos regulares, colisiones, digest del ZIP y manifiesto canónico por archivo. El verificador necesita SHA y digest de una fuente confiable; no autentica por sí solo CI ni autoriza despliegue. Foundation reutiliza la suite test_bpr*.py y genera/verifica el paquete contra el checkout de CI; no lo instala, publica ni promueve. El siguiente gate es compatibilidad con los mounts reales de QA, preservación de overlays y backup/rollback activo. Artefacto de código propio, no release completo de imágenes, WordPress, dependencias, servicios Python o infraestructura BBA. No usar para sustituir el candidate ni instalar en producción.

## CD-02B.1 — preflight de montaje y preservación de QA

SSM d00a0b40-ac88-454c-9645-4513ddd45e00, Success: candidate 6f4768d,
9 entradas locales, HTTPS 401. WP monta en lectura desde candidate el tema,
bakata-core y MU plugins; el dashboard BBA no tiene bind independiente.
WP y MariaDB tienen volúmenes separados. Existen cambios de Compose, QA Guard,
validación, ajustes de carrito y recuperación de Mercado Pago (incluida
PreferenceRecovery.php no versionada en el checkout QA); no sustituir el árbol.
PR #156 se cerró sin merge; parte de la recuperación versionable quedó
seleccionada y trazada en #166, que ya está integrado como código. No copiar
secretos/configuración ni tratar ese merge como autorización para cambiar QA.
El lock histórico bakata-lightsail-qa.lock existe con modo 0644; revisar
propiedad, uso y coordinación antes de un instalador real.

`scripts/bpr_qa_preflight.py` verifica solo en el host QA fijo, con artefacto
CD-02A y digest esperado, metadatos Git (porcelain -z, categorías y hash),
montajes exactos de WP/DB, volúmenes separados y challenge Basic Auth.
Rechaza cambios locales, montajes inesperados, faltantes o incorrectos; no
imprime nombres de cambios ni datos/secretos. El doble muestreo detecta
cambios de metadatos, no cambios de contenido que conservan el mismo status.
No adquiere lock ni certifica snapshot consistente, autenticación de CI,
aislamiento de red o estado de pagos. Siempre devuelve BLOCKED/exit 2,
incluyendo con layout limpio: backup/rollback y adaptador no atestados.
No se ejecuta como installer ni contra producción. Seis tests offline en
suite existente test_bpr*.py. La inspección SSM fue real; el nuevo código
todavía no se ejecutó sobre QA con un artefacto.

Siguiente: reconciliar los overlays mediante una revisión versionada y
preservar una copia privada de los cambios de QA; decidir montaje de los tres
componentes sin reemplazar volúmenes/configuración, validar lock y backup
operativo y probar rollback en un candidato desechable antes de activar CD.

## CD-02B.2–3 — respaldo privado y reconciliación comprobada

Foundation 47547914523 PASS. SSM 2eed0c63-e3ed-4658-b817-462ab14bab54:
cinco blobs exactos respecto a #156 (8e1451b), tres diferencias de bytes.
SSM 9d2dd685-0bc7-4258-b706-cf5a05f204d7: ocho archivos, 63466 bytes,
respaldo privado bajo lock QA, manifest SHA-256
6b814c0198e93efd793e0d7577463360b3447713535adae38ee71644497ba7a8.
No DB, .env ni caché; no es respaldo operativo ni externo. Candidate sin cambios,
HTTPS 401. SSM 707220c2-80d3-4526-bfc0-8ca54ca1a3fc: ninguna diferencia por línea.
SSM 398677ee-32eb-4a14-83a6-a2fb51723a68: equivalencia de bytes tras CRLF→LF
(104 Compose, 68 validator, 9 cart-remove-batch). SSM
bb3c8883-7876-4181-a395-d51b8bd4a890: los ocho originales siguen coincidiendo
con respaldo y los ocho blobs normalizados coinciden con GitHub. Todos Success.
No modificar los originales para normalizar.

`scripts/bpr_qa_overlay.py` registra los ocho SHA-256/blob esperados y permite
CRLF exclusivamente para los tres archivos comprobados. Verifica el objeto
Git exacto con verify-reference (requiere que el commit archivado `8e1451b` de
#156 esté disponible localmente) y, separadamente, los archivos y respaldo exactos en QA con
verify-qa; no lee contenidos de secretos, no imprime código y no instala.
El resultado no autoriza release; un status Git idéntico no prueba ausencia
de cambios fuera de los ocho archivos, ni consistencia transaccional bajo
concurrencia. No reemplaza un backup operativo ni autoriza desplegar el
contenido recuperado en #166.
Cinco pruebas offline añadidas a la suite existente. El verificador nuevo
requiere CI y ejecución posterior; la evidencia anterior proviene de SSM.

Los ocho archivos tienen fuente versionada. Falta una composición revisada que
mantenga los guardrails del
entorno sin activar Mercado Pago fuera de QA ni importar infra BQI histórica,
y un adapter de montaje/rollback. El ref fuente de #156 y la copia privada se
conservan; el material integrado no sustituye la revisión de cada variante.

## CD-02B.4A — staging de código y overlay separados

La integración de #163 sobre d910f07 conserva exactamente el workflow
paralelo BCI y su manifiesto de pasos/digest. La generación/verificación
del artefacto real del checkout se ejecuta dentro de test_bpr_qa_artifact.py,
en la suite BPR ya existente. No se agrega un workflow.

`scripts/bpr_qa_stage.py` es una primitiva de staging, sin CLI ni ejecutor
Docker/SSM. Valida el ZIP y consume los mismos bytes ya verificados, sin
segunda apertura del archivo para extraer. Construye dos árboles privados:
code (artefacto base) y qa-overlay (ocho archivos de #156 exactos y fijados
por SHA/blob, desde un repositorio que contenga dicho commit). No mezcla
overlay con el artefacto que se podría promover a producción. Si
PreferenceRecovery.php u otro archivo colisiona con bytes distintos en el
release, rechaza la composición. Verifica el inventario y hashes después
de escribir; ejecuta rollback inyectado y promoción del pointer efímero
reutilizando BPR, con verificación de los archivos de ambos árboles.
El receipt identifica ambos digests; la publicación del directorio se
hace por rename en el scratch privado y no cambia mounts activos.
Cinco tests de fixture cubren composición, conflicto, integridad y permisos.
No hay adapter live, no acredita rollback de contenedores ni backup
operativo, no prueba hooks/pagos ni activa el dashboard. La validación de
recuperación/Compose desechable quedó cubierta por los checks de PR #166; esa
prueba offline no constituye rollback del servicio activo. #156 sigue cerrado
sin merge y su ref histórico no se modificó.

## CD-02B.4C.3A — contrato de cambio de contenedor desechable

#163 merge 088ec56, Foundation 47556060142 PASS. Evidencia post-merge en #163: respaldo DB en caliente importado en MariaDB sin red (68 tablas), y respaldo de archivos/config QA extraído y comparado (10184 archivos). Son copias locales separadas temporalmente, no snapshot coordinado, no backup externo.

`scripts/bpr_qa_switch.py` añade contrato de recreación de WordPress para una topología desechable con adaptador inyectado. Exige nombres exclusivos bakata-cd-*, identidades completas, imagen estable, red interna, sin puertos y aprobación de pagos 0. Verifica release anterior/candidato, estado sintético, identidad de DB/volúmenes/red e ID distinto de WordPress; ensaya candidato→rollback anterior→candidato y devuelve evidencia sin autorización. El adaptador debe verificar bytes, ownership/labels, aislamiento real y lock. Seis tests offline (suite BPR existente); no ejecutor live ni modificación de workflow. El rollback no restaura una DB antigua; si cambia identidad persistente o falla la recuperación, bloquea. Un rollback fallido o ambiguo no se reintenta automáticamente. Falta prueba Docker con dos árboles de código reales, backup coordinado, ventana aprobada, adaptación del lifecycle a mounts nuevos y protección IAM. No ejecutar el wrapper histórico deploy (approval=1) para CD.

## CD-02B.4C.4 — adaptador Docker versionado (solo desechable)

Foundation 47557549502 PASS y SSM fe792333-29cd-4670-bd20-93b0904b992d PASS del contrato anterior. Se versiona la lógica de recreación en scripts/bpr_qa_docker_switch.py con seis tests adicionales. Solo acepta scope bakata-cd-* y workspace temporal privado bajo /opt/bakata-qa; valida etiquetas, imágenes cacheadas exactas, red interna, volúmenes locales, identidad persistente, mounts ro, hash de árboles, credenciales sintéticas y approval=0. Elimina exclusivamente el ID de WordPress desechable verificado, nunca DB/volúmenes. El caller mantiene lock, crea y limpia recursos y marcadores. No tiene CLI, bootstrap autónomo ni adapter del QA activo. No acepta nombres de servicios live. No acredita por sí mismo la aprobación de mantenimiento ni un backup coordinado. Falta ejecutar esta versión exacta del adapter en Docker y verificar el CI; la prueba SSM anterior usó un adapter equivalente no versionado. No se modifica el workflow ni se habilita CD.
