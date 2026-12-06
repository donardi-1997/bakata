# Bakatá Control — ambientes y releases

## MVP local, solo lectura

Dos ambientes lógicos: producción (`bakata-prod-2gb`, recurso histórico
`bakata-dev-2gb`) y pruebas (`bakata-qa-2gb`). Sin tercera instancia ni
rama permanente por ambiente. No cambia tags, IAM, DNS ni estado del host.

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
