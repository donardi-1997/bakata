# BCO-11b — registro de destinos (2026-12-08)

Lecturas directas de AWS STS GetCallerIdentity, Lightsail GetInstances y SSM
DescribeInstanceInformation confirmaron cuenta 765761474007, us-east-1,
dos Lightsail running y dos nodos ManagedInstance Linux Online.

| Ambiente | Nombre lógico | Nombre físico Lightsail | IP privada | SSM |
| --- | --- | --- | --- | --- |
| production | bakata-prod-2gb | bakata-prod-2gb | 172.26.0.229 | mi-071156ed6317fad48 |
| qa | bakata-qa-2gb | bakata-qa-2gb | 172.26.4.126 | mi-0a10430256ad6f22d |

Reconciliación 2026-12-09: el propietario eliminó la instancia `bakata-dev-2gb`
(BCO-11c); inventario AWS vigente solo contiene las dos filas anteriores. La IP
estática pública 98.86.5.107 se conserva asociada a producción con su nombre
histórico `bakata-dev-ip`; el nombre del recurso no identifica al host.

ARN exacto de cada instancia fijado en scripts/bakata_ops_targets.py.
No existe un destino Dev seleccionable. Nombre histórico no otorga permisos
de la ruta Dev. No se renombra ni recrea Lightsail.

Centraliza los datos candidatos en los tres módulos de planificación,
contrato directo e identidad. Mantiene digest v1 de account/region/target/SSM
e IAM propuesta existente sin cambios. La correlación estricta de inventario
es una función offline, aún no conectada a preflight autenticado.
Los nombres, ARN e IP no prueban configuración del host ni bytes activos:
la función retorna host_identity_verified=false y ejecución deshabilitada.
El futuro adapter debe recuperar inventario fresco bajo su identidad
restringida y verificar runtime, dominios, volúmenes, mounts y estado.
No se añaden permisos, no se ejecuta SSM y QA permanece pausado.

PR independiente del #320 (releases inmutables). Trabajo local no publicado
de OpenCode no es visible; no sobrescribirlo. Reconciliar si aparece un PR
superpuesto.
