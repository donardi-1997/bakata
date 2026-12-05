# Bakatá — dos ambientes, una rama principal

Decisión del propietario, 2026-12-05: no usar Dev. QA y producción únicamente.
Ramas feature temporales, PR, CI, main. No ramas permanentes por ambiente.
La promoción se identifica por commit completo y digest del artefacto, no por
nombre de rama mutable.

## Inventario confirmado (solo lectura)

- QA: bakata-qa-2gb, 34.197.184.42, qa.bakata.store, SSM mi-0a10430256ad6f22d.
- Destino del tráfico público: bakata-dev-2gb (nombre histórico),
  98.86.5.107, bakata.store / www.bakata.store / dev.bakata.store.
  SSM mi-03c850e1e5e8f0cc5. Tratar como producción.
- Ambas instancias running, SSM Online. DNS IPv4 observado desde QA
  mediante SSM 83a6117c-0dea-4960-8236-cf9182fe2fbd.
  Esto no verifica el virtual host, build, base de datos ni rutas de pago.
- El último merge de BIF #157 ejecutó deploy_dev exitosamente
  (Foundation 47539440010). No hacer más fusiones que preserven ese job.
- No cambiar DNS, nombres de instancias, datos, cuentas de proveedor ni
  configuración del sitio público para establecer esta política.

## Fase 1 — retirar CD histórico

Eliminar deploy_dev de ci.yml, manteniendo checks intacto. No dejar pasos OIDC
ni SendCommand en Foundation. No cambiar variables, documentos SSM, roles IAM
o wrappers históricos en esta fase. Una vez mergeado, verificar el workflow
push a main: checks success, ausencia de deploy_dev. Revisar los PR abiertos,
especialmente BBA #158 y BPR #159; nunca reintroducir el job antiguo al
actualizar sus bases. Verificar las rutas de invocación del rol histórico
antes de revocarlo en una fase explícita. Este cambio no detiene un comando
ya iniciado ni es una revocación IAM.

## Fase 2 — QA

Reutilizar BQI Lightsail, no los workflows históricos EC2 BQI.
QA ya tiene un candidato con cambios locales: inventariar su delta, preservar
backup y configuración y preparar un artefacto inmutable desde el commit exacto
de main que pasó CI. No git reset sobre el candidato ni copiar secretos.
Preparar wrapper QA-only con lock compartido, validación de host/dominio,
digest, respaldo, smoke y rollback de código. Mantener Basic Auth, noindex,
base y credenciales sandbox, ausencia de writes comerciales. Validar
restauración/rollback y la interfaz juntos. Después configurar un rol OIDC
con permiso mínimo sobre un documento SSM QA-only y el nodo exacto, un
GitHub Environment qa y un deploy automático de main tras CI, opt-in solo
cuando la prueba de extremo a extremo esté aprobada. Sin usar el rol Dev.
No activar deploy_qa en esta fase.

## Fase 3 — producción

Reusar el contrato BPR (#159). El release debe ser el mismo artefacto
identificado por digest que se validó en QA, con evidencia, backup, preflight,
smoke no mutante, revisión de migraciones y rollback seguro. Environment
production protegido, autorización humana explícita y ventana; ejecución
manual, nunca automática por push a main. Rol/documento SSM separados.
No promover DB, secretos ni datos QA a producción. No restaurar una copia
antigua sobre operaciones financieras posteriores. La promoción real está
bloqueada hasta contar con un adaptador de destino aprobado.

Estado: fase 1 propuesta en este PR; fase 2 y 3 pendientes. No se habilita
captura real de proveedores, pagos, ads, cron ni Bedrock adicional.

## CD-02A — artefacto de código propio

`scripts/bpr_qa_artifact.py` genera un ZIP determinista sin sobrescritura a partir de blobs Git del SHA completo. Incluye únicamente tema bakata y plugins bakata-core y bakata-agent-dashboard; no empaqueta .env, base, uploads, plugins de terceros, MU plugins ni configuración de host. Verifica límites, rutas, archivos regulares, colisiones, digest del ZIP y manifiesto canónico por archivo. El verificador necesita SHA y digest de una fuente confiable; no autentica por sí solo CI ni autoriza despliegue. Foundation reutiliza la suite test_bpr*.py y genera/verifica el paquete contra el checkout de CI; no lo instala, publica ni promueve. El siguiente gate es compatibilidad con los mounts reales de QA, preservación de overlays y backup/rollback activo. Artefacto de código propio, no release completo de imágenes, WordPress, dependencias, servicios Python o infraestructura BBA. No usar para sustituir el candidate ni instalar en producción.
