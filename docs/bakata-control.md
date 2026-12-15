# Bakatá Control — ambientes y releases

## Estado vigente (2026-12-15)

Producción es `bakata-prod-4gb` (SSM `mi-00a0a0f9c8820db5c`, IP privada
`172.26.7.217`). TEST **no está aprovisionado**: no hay instancia Lightsail ni
nodo SSM. Las secciones siguientes describen el MVP histórico de 2 GB y se
conservan como registro. Inventario y pendientes:
`docs/bakata-control-postmigration-4gb-2026-12-15.md`.

## MVP local, solo lectura

Dos ambientes lógicos: producción (`bakata-prod-4gb`) y pruebas
(`bakata-qa`, no aprovisionado). Sin tercera instancia ni rama permanente por
ambiente. No cambia tags, IAM, DNS ni estado del host.

Desde el checkout actualizado, con AWS CLI y GitHub CLI ya autenticados:

```powershell
aws sso login --profile bakata
gh auth status
py -3 scripts/bakata_ops_dashboard.py --profile bakata --account <CUENTA_AWS_ESPERADA>
```

Abrir http://127.0.0.1:8765/; la recarga consulta AWS y GitHub con caché
de 30 segundos. También se puede generar una captura HTML local con
`--output control.html`. No publicar esa captura. En Linux sustituir
`py -3` por `python3`.

El servidor solo escucha loopback; Host y solicitudes cross-site se
restringen. CLI local conserva credenciales; nunca se envían al navegador.
Se exige cuenta AWS esperada, proyecto y región; dos coincidencias de
un alias se marcan ambiguas. El MVP distingue estado Lightsail, CI, plan
BPR, artefactos y registros GitHub Deployments. El workflow BQI QA apunta
a otra infraestructura; no se presenta como despliegue Lightsail. El SHA
real del host permanece "Sin verificar" hasta tener receipts autenticados
y un probe read-only por destino. Los registros GitHub no son prueba de
runtime. Si falla una fuente se presenta no disponible, no éxito ficticio.

## Nombres físicos de AWS

Lightsail no renombra in-place. Mantener los dos hosts actuales activos y
usar el alias lógico inmediatamente. La migración de producción requiere
ventana y coordinación: inventario de referencias al nombre/ARN/IP/tag
históricos (incluyendo IAM, SSM, backups, monitoring y scripts); backup
coherente y restauración probada; reemplazo desde snapshot con identidad
SSM propia, datos y credenciales aislados durante la prueba; bloquear
escrituras antes de la sincronización final; transferir la IP estática
existente solo tras verificar el reemplazo; smoke y rollback definidos.
Retener el original hasta confirmar integridad y conciliación; retirarlo
solo con aprobación explícita. Temporalmente puede existir un tercero,
no permanente. No cambiar Environment=development hasta revisar políticas
dependientes. QA conserva su host y sus datos de prueba.

## Siguiente fase

- Portal HTTPS privado independiente de WordPress con SSO y permisos.
- Observación autenticada de SHA/health/backup y receipts de despliegue
  por ambiente; estado fresco/obsoleto y enlace al run exacto.
- GitHub Environments explícitos para los dos hosts Lightsail, sin
  reutilizar BQI ni el documento Dev histórico.
- Release de SHA inmutable, backup, smoke y rollback con lock y journal
  durables; aprobación de producción; QA se habilita después de alinear
  ambos ambientes conforme al plan del propietario.
- Acciones del tablero únicamente a través del pipeline revisado y con
  autorización explícita; no terminal root desde el navegador.

No se ha habilitado hosting, deploy, migración, ni cambios AWS en este MVP.

## BCO-02 — inventario observado y métricas

`--observe-hosts` es opt-in local: emite una sola observación fija de SSM por
host identificado con nombre lógico, Project, región, IP privada y nombre del
managed node. No se ejecuta al recargar, no existe endpoint de comandos ni
botón de deploy. No se imprime salida cruda, secretos o IP privada. El
operador debe tener autorización SSM existente; no se crean roles ni permisos.
Se muestran SHA del checkout, cantidad de archivos rastreados modificados,
RAM/disco, estados de contenedor y HTTP. Caduca a los 15 minutos, se invalida
si cambia el nombre físico. La consulta de snapshots por nombre de origen
es automática, pero disponibilidad no equivale a restauración probada.
QA HTTP 401 solo acredita barrera; checkout no equivale a digest de mounts.
La siguiente etapa es un documento SSM de observación dedicado y publisher
con permisos acotados y receipts, no una consola de comandos genérica.

Inventario read-only 2026-12-06: dos Lightsail activos, ambos SSM Online;
prod checkout 17e136e8 limpio, HTTP 200, WP/DB healthy; QA candidate 6f4768d,
3 archivos rastreados modificados, WP running sin healthcheck, DB healthy,
HTTP 401. No se modificó ninguno. Snapshot productivo más reciente observado
bakata-prod-pre-reader-20261206 (60 GiB, disponible) y QA recovery 20261203
(60 GiB, disponible); no se verificó restauración. El rol histórico
BakataGitHubDeployDevRole y documento Bakata-DeployDev siguen activos;
la policy inline referencia el managed node productivo y el documento,
por lo que una migración requiere reconciliar identidad/SSM. No se modifica
la etiqueta histórica ni se cambian IPs o recursos. Cuatro alarmas BBA QA
observadas OK; no constituyen monitor de salud de toda la tienda.

### Corrección CI del PR #222

La validación específica pasó; Foundation rechazó el workflow nuevo por falta
 de concurrencia compatible con BCI. Se añade el grupo por PR y run ID para
 cancelar únicamente validaciones obsoletas del mismo PR, nunca ejecuciones
 de main. No se relajan checks ni permisos.

## BCO-03 — normalización e inventario canónico (plan-only)

La fuente de nombres lógicos, alias físicos, nombres de IP y etiquetas deseadas
se centraliza en scripts/bakata_ops_inventory.py. El tablero consulta las IP
estáticas por API y exige asociación única al recurso identificado, sin exponer
la IP. Muestra por separado identidad, nombre físico, etiqueta y asociación.
Un tercer recurso en la región impide aprobar el requisito de dos instancias;
no se propone eliminar automáticamente recursos ajenos. Incluso con todos los
nombres correctos, el plan conserva bloqueados los requisitos de restauración,
conciliación de dependencias, ventana y retirada. No es un gate ejecutable ni
un permiso para migrar. El inventario de dependencias es inicial, no exhaustivo.

El PR #222 fue fusionado como de85bfb0 tras los ocho checks exitosos del head
3e31b879. BCO-03 no cambia AWS, DNS, IAM, código activo, ni datos de QA.
