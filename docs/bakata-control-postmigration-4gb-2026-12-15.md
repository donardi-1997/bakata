# Control Bakatá postmigración a PROD 4 GB (2026-12-15)

Estado: identidad de Control reconciliada y desplegada; los despliegues reales
siguen bloqueados por controles no implementados. Rama
`chatgpt/a2-control-postmigration-4gb`, base inicial `6208fdd5`, consolidada en
main `f6f2a647` (PR #673, #675 y #676).

> Snapshot: las secciones 1–7 conservan el primer inventario del 2026-12-15.
> La sección 8 registra la actualización operativa posterior y prevalece
> cuando ambas difieren.

Este documento registra lo observado en solo lectura. No es una autorización de
despliegue, de IAM ni de retirada de recursos.

## 1. Inventario AWS real

Cuenta `765761474007`, región `us-east-1`, identidad de operador
`AWSReservedSSO_CodexAdmin`.

| Recurso | Observación 2026-12-15 |
| --- | --- |
| PROD Lightsail | `bakata-prod-4gb`, `running`, ARN `arn:aws:lightsail:us-east-1:765761474007:Instance/fa908313-c55c-4283-9b07-30ef3c125155`, respaldo EC2 `i-0b8ccb054ba921a00`, bundle `medium_3_0` (2 vCPU, 4 GB RAM, 80 GB), zona `us-east-1a` |
| PROD red | IP privada `172.26.7.217`; IP estática histórica `bakata-dev-ip` = `98.86.5.107` asociada a `bakata-prod-4gb` |
| PROD SSM | `mi-00a0a0f9c8820db5c` Online, rol `BakataProdSSMRole`, Ubuntu 24.04, registrado 2026-12-12 |
| TEST | **NO APROVISIONADO**: no existe instancia Lightsail; la IP estática `bakata-qa-ip` fue liberada y el nodo SSM `mi-0a10430256ad6f22d` quedó `ConnectionLost` |
| Nodos SSM retirados | `mi-071156ed6317fad48` (`bakata-prod-2gb`) y `mi-0a10430256ad6f22d` (`bakata-qa-2gb`): observados obsoletos al inicio; retirados el 2026-12-15 (ver §8) |
| Asociación SSM | `Bakata-CandidateHostEvidence` apuntaba al nodo retirado y fallaba por `DeliveryTimedOut`; fue retirada el 2026-12-15 (ver §8). El nuevo PROD no tiene asociaciones |
| Snapshots | `bakata-qa-pre-retirement-20261212` (60 GB), `bakata-prod-pre-c1-20261212` (60 GB), `bakata-qa-recovery-20261203-1445z` (60 GB), todos `available` |

Operaciones Lightsail que explican el estado:

- 2026-12-14 20:59:33: `bakata-dev-ip` se asocia a `bakata-prod-4gb`.
- 2026-12-14 21:10:53: `DeleteInstance bakata-prod-2gb` Succeeded.
- 2026-12-14 21:10:58: `DeleteInstance bakata-qa-2gb` Succeeded.
- 2026-12-14 21:16:31: `ReleaseStaticIp bakata-qa-ip` Succeeded.

No se recrea TEST. Los nombres retirados se conservan únicamente como historia,
pruebas negativas y evidencia fechada.

### Hallazgos operativos adicionales

- La instancia vigente usa `Project=Bakata` (mayúscula inicial) y
  `Environment=production-candidate`. El portal compara `Project` sin
  distinguir mayúsculas; la etiqueta se muestra tal cual, sin renombrarla.
- `qa.bakata.store` todavía resuelve a `34.197.184.42`, IP pública del host QA
  eliminado. Requiere conciliación DNS autorizada por A3/Ardi.
- El 2026-12-15 la portada respondió HTTP 200 (página de preapertura) y
  `https://bakata.store/wp-json/wc/store/v1/products?per_page=1` respondió
  HTTP 502. Control muestra PROD como degradado, no disponible.
- En el snapshot inicial el portal publicado era `f5cad0eb` (21 commits por
  detrás de main `6208fdd5`). El portal vigente es `f6f2a647` (§8).

## 2. Control publicado

| Elemento | Estado |
| --- | --- |
| Stack `bakata-control-portal` | `UPDATE_COMPLETE`; snapshot inicial en `f5cad0eb`, vigente `f6f2a647` (ver §8) |
| Paquete publicado | `releases/f6f2a647aa2b5b869729b4d4eaf51c5cc5755ad7/06a00ad583faaa240c9d857ed2a347364445f99715ac0dd091d21de0c0ff8701/portal.zip` (61 811 bytes) |
| URL | `https://control.bakata.store` |
| Autenticación | Cognito `bakata-control-portal-users`, grupos `bakata-control-readers` y `bakata-control-operators` |
| GitHub App | clave `bakata/github-control/app-private-key` con versión `AWSCURRENT` en Secrets Manager |
| Stack `bakata-control-collectors` | `UPDATE_COMPLETE` 2026-12-09, `EnableCollection=true` |
| Trust del colector | `bakata-control-host-evidence` condicionado a `AROA3ESXQZXLTSJCD7ULG:mi-071156ed6317fad48` (host retirado) |

El portal desplegado no incluye los cambios de esta rama. Publicarlo requiere
empaquetar, publicar el objeto exacto y actualizar el stack con autorización.

## 3. Release Center observado

| Hecho | Valor | Fuente |
| --- | --- | --- |
| main | `6208fdd545bdccf118fac6d8af4f26dd0c843a66` | GitHub |
| Full CI de main | run `48922393063` attempt 1, success | `ci.yml` / Foundation checks |
| Artefacto BPR de tienda | id `16594825326`, run `48923430624` attempt 1, digest `sha256:6175d8610fba1ac616e73d99cb1cdd2d3452d0753ac4effaafcfec16b9ed11b4` | GitHub Actions |
| Registro GitHub de despliegue PROD | deployment `8489012973`, SHA `6208fdd5`, 2026-12-12 | GitHub (no prueba runtime) |
| Registro GitHub de despliegue TEST | ninguno | GitHub |
| Release observado por Control | `3899853` | Evidencia de host del PROD 4 GB, base `mounted-pointer`, tras reinstalar el observador (ver §8) |
| Release actual en PROD | `3899853` | Confirmado por el puntero montado; no certifica cada componente instalado |
| Solicitudes de release | una, SHA `94d93773`, estado `blocked`, motivo `execution-not-enabled` | S3 `observability/releases/production/requests/` |

Diferencias: el código fusionado en main (`6208fdd5`), el artefacto validado de
BPR y el código realmente instalado son tres hechos distintos. El registro de
GitHub no certifica el runtime; la evidencia de host es la que puede hacerlo y
hoy está vencida.

## 4. Cadena de despliegue existente

Se reutiliza el único sistema existente, sin crear otro:

1. `ops-release-plan.yml` prepara un plan autenticado para un SHA exacto.
2. `ops-deploy.yml` valida el plan, emite una petición inmutable y registra una
   aprobación protegida. **No existe job que asuma AWS y ejecute SSM.**
3. `release_request_api.py` registra la solicitud en S3 con escritura
   condicional y devuelve `blocked/execution-not-enabled`.
4. `release_dispatch_latch.py` serializa el despacho con CAS y deja historia
   durable; está implementado y probado, pero no conectado.
5. El documento SSM `Bakata-Prod-Deploy` versión 1 está `Active` en AWS y su
   contenido coincide con `infra/ssm/Bakata-Prod-Deploy.json`.
6. El ejecutor del host `bakata-prod-release` / `release_executor.py` mantiene
   lock compartido, marcador, backup verificado, journal, cambio atómico de
   puntero, smoke y rollback.

Bloqueos reales del adaptador:

- El rol `BakataReleaseProductionDeploy` existe, pero su política inline
  `FixedProductionDeployDocumentOnly` todavía autoriza
  `managed-instance/mi-071156ed6317fad48` e `instance/i-04f32e2a1ed50a915`
  (este último ya no existe). Requiere actualización IAM autorizada.
- `prod-deploy-adapter-binding.json` mantiene `activation: blocked`; la
  custodia del paquete y de los imports del host nuevo no está verificada.
- No hay recibo de release ni canal de recibo autenticado conectado.
- El environment `production` de GitHub existe; su protección viva no está
  verificada.

## 5. Respaldos

| Fuente | Estado |
| --- | --- |
| `bakata-dev-backups-.../dev/` | Última copia observada 2026-12-08; host retirado, no es respaldo actual |
| `bakata-prod-candidate-backups-.../rehearsals/` | Ensayo de migración 2026-12-09/10; sin automatización recurrente |
| `bakata-prod-candidate-backups-.../runtime-inputs/` | Insumos de runtime, no copias de la tienda |
| Respaldo recurrente del nuevo PROD | **Reconciliado con A3**: timer diario en host y copias off-host `prod4gb/` (ver §8). RPO/RTO propuestos 24 h/2 h, pendientes de Ardi |

El portal muestra la fuente y la antigüedad; una copia vencida no se presenta
como respaldo actual. Integridad y restauración permanecen independientes y
sin verificar.

## 6. Cambios de esta rama (código y contratos)

- `scripts/bakata_ops_targets.py`: registro único con `bakata-prod-4gb`,
  `mi-00a0a0f9c8820db5c`, `172.26.7.217`, `ip-172-26-7-217`; TEST declarado no
  aprovisionado, sin identidad sintética.
- `scripts/bakata_ops_inventory.py`: deriva ambientes, alias e IP estática del
  registro; estado explícito `not-provisioned`.
- `infra/ops-control/host_observer.py`: descubre desde STS el rol y nodo SSM y
  desde el sistema el hostname; ya no contiene literales del host.
- `infra/ops-control/portal.py` y `app.js`: disponibilidad
  disponible/degradado/detenido/desconocido/no aprovisionado, fecha de
  observación, release instalado en host separado del registro GitHub y
  diferencia con main; TEST no aprovisionado.
- `infra/ops-control/collectors-template.json`: trust del colector actualizado
  al nodo vigente (pendiente de desplegar).
- `infra/ops-control/prod-deploy-adapter-binding.json`: identidad nueva,
  documento observado, rol con destinos obsoletos y auditoría de host marcada
  `not-observed`.
- `infra/iam/bakata-release-identity.proposed.json` y
  `infra/iam/bakata-prod-execution.proposed.json`: solo PROD, nodo vigente.
- `infra/nginx/bakata-prod-*.conf`: listeners privados en `172.26.7.217`.

## 7. Autorizaciones pendientes (Ardi / A3)

1. **IAM del colector**: actualizar `bakata-control-collectors` con el trust
   del nodo nuevo y desplegar el código de colectores actualizado.
2. **IAM del despachador**: corregir la política de
   `BakataReleaseProductionDeploy` al nodo `mi-00a0a0f9c8820db5c` y retirar la
   referencia EC2 inexistente.
3. **Host**: instalar/verificar el paquete de Control y su timer en
   `bakata-prod-4gb`, reconciliar el lock, marcador, releases y backups con A3.
4. **Portal**: empaquetar, publicar y actualizar `bakata-control-portal`.
5. **Limpieza AWS**: dar de baja los nodos SSM obsoletos y la asociación
   `Bakata-CandidateHostEvidence`; no se hizo sin autorización.
6. **DNS**: retirar o repuntar `qa.bakata.store` (apunta a la IP QA retirada).
7. **Despliegue real**: habilitar ejecución solo cuando existan dispatcher,
   recibo autenticado, custodia del host y aprobación protegida verificadas.

Hasta entonces Control debe mostrar el estado honesto y no habilitar botones
de despliegue.

## 8. Actualización operativa (2026-12-15, tras la ventana de A3)

- **IAM aplicado por A3**: el trust de `bakata-control-host-evidence` y la
  política `FixedProductionDeployDocumentOnly` apuntan al nodo
  `mi-00a0a0f9c8820db5c`; se eliminó el ARN EC2 inexistente. La asociación SSM
  obsoleta, tres nodos y tres activaciones expiradas fueron retirados.
- **Observador de host instalado**: `/opt/bakata-control/host_observer.py`,
  unidades systemd verificadas y `bakata-control-host.timer` activo. Evidencia
  publicada: commit `3899853`, WordPress/MariaDB healthy, montajes verified,
  marcador clear, memoria 24 %, disco raíz 12 %, uptime ~34 min tras reboot.
- **Release realmente instalado en PROD**: `3899853`, mientras main es
  `5caf5b4b`. Control los muestra como hechos distintos (host vs GitHub).
- **Respaldo 4 GB**: timer diario `bakata-prod-backup.timer` 08:30 UTC en el
  host; copias off-host en `bakata-dev-backups-.../prod4gb/`. Observadas dos,
  última `2026-12-15T03:12:55Z`, 4/4 objetos, ~55.6 MB, frescura <24 h.
  A3 verificó un drill de restauración aislada para `20261215T025749Z`
  (72 tablas, 676 opciones, siteurl correcto, red `none`). RPO/RTO propuestos
  24 h/2 h, pendientes de Ardi; Control no convierte el drill en restauración
  de producción verificada.
- **Portal publicado**: paquete de main `5caf5b4b`, SHA-256
  `1af39fb3bda6d0ca3f971ad2a0f0e7471ff0a3c9f298989f10aca2675ebb3dc1`,
  61 707 bytes, versión S3 `HvmFCLlHOi5NTkRxdxEwlCEgLCjeYxni`; verificación
  independiente `VERIFIED`.
- TEST sigue **NO APROVISIONADO**.

## 9. Evidencia reproducible (solo lectura)

```powershell
aws sts get-caller-identity
aws lightsail get-instances
aws lightsail get-static-ips
aws lightsail get-instance-snapshots
aws lightsail get-operations
aws ssm describe-instance-information
aws ssm describe-instance-associations-status --instance-id mi-00a0a0f9c8820db5c
aws ssm get-document --name Bakata-Prod-Deploy
aws iam get-role-policy --role-name BakataReleaseProductionDeploy --policy-name FixedProductionDeployDocumentOnly
gh api "repos/donardi-1997/bakata/deployments?environment=production&per_page=5"
python scripts/bci.py fast
```
