# Registro de destinos de release (actualizado 2026-12-15)

Estado vigente de la migración a 4 GB. Detalle completo en
`docs/bakata-control-postmigration-4gb-2026-12-15.md`.

| Ambiente | Nombre lógico | Nombre físico Lightsail | IP privada | SSM | Estado |
| --- | --- | --- | --- | --- | --- |
| production | bakata-prod-4gb | bakata-prod-4gb | 172.26.7.217 | mi-00a0a0f9c8820db5c | Aprovisionado, SSM Online |
| qa | bakata-qa | — | — | — | **NO APROVISIONADO** |

Lecturas directas de AWS STS GetCallerIdentity, Lightsail GetInstances y SSM
DescribeInstanceInformation confirman cuenta `765761474007`, región
`us-east-1` y una única instancia Lightsail `running` (`bakata-prod-4gb`,
bundle `medium_3_0`: 2 vCPU, 4 GB RAM, 80 GB).

- La IP estática conserva el nombre histórico `bakata-dev-ip` (`98.86.5.107`)
  asociada a `bakata-prod-4gb`. El nombre del recurso no identifica al host.
- TEST no existe: la instancia `bakata-qa-2gb` fue eliminada el 2026-12-14, su
  IP estática fue liberada y su nodo SSM aparece `ConnectionLost`. No se
  recrea sin autorización.
- Los nodos SSM `mi-071156ed6317fad48` (PROD 2 GB) y `mi-0a10430256ad6f22d`
  (QA 2 GB) son entradas obsoletas pendientes de baja autorizada.
- El ARN de la instancia vigente está fijado en `scripts/bakata_ops_targets.py`.
  No existe un destino Dev seleccionable. El nombre histórico no otorga
  permisos de la ruta Dev.

## Historial (no usar como destino)

| Fecha | Identidad | Estado |
| --- | --- | --- |
| 2026-12-08 | `bakata-prod-2gb` / `mi-071156ed6317fad48` / `172.26.0.229` | Retirada 2026-12-14 |
| 2026-12-02 | `bakata-qa-2gb` / `mi-0a10430256ad6f22d` / `172.26.4.126` | Retirada 2026-12-14; snapshot `bakata-qa-pre-retirement-20261212` disponible |
| 2026-12-05 | `bakata-dev-2gb` / `mi-03c850e1e5e8f0cc5` / `172.26.1.7` | Eliminada por el propietario |

Centraliza los datos en `scripts/bakata_ops_targets.py` y deriva de allí
`scripts/bakata_ops_inventory.py`. Mantiene digest de account/region/target/SSM
e IAM propuesta. La correlación estricta de inventario es una función offline:
los nombres, ARN e IP no prueban configuración del host ni bytes activos:
`host_identity_verified=false` y ejecución deshabilitada. El adapter debe
recuperar inventario fresco bajo su identidad restringida y verificar runtime,
dominios, volúmenes, mounts y estado. No se añaden permisos ni se ejecuta SSM.
