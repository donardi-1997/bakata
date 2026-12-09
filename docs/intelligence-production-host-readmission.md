# Readmisión del host de producción - procedimiento verificable

Fecha: 2026-12-09. Estado: implementado y probado offline; la instalación en
PROD requiere la aprobación administrativa descrita. No activa el lector.

## Problema

Los guards de arranque y de paradas históricas comparaban contra un hostname
literal (`ip-172-26-1-7`). Tras la migración a `bakata-prod-2gb`
(`ip-172-26-0-229`, `172.26.0.229`, SSM `mi-071156ed6317fad48`) esos controles
fallaban cerrado por un valor histórico, no por una identidad incorrecta.

## Registro de identidad

Ruta: `/etc/bakata/research/production-host.json`, root:root 0600, archivo
regular de un solo enlace, JSON canónico, máximo 4 KiB.

```json
{"account":"765761474007","approval_ref":"<ref>","approved_at":1796830000,
 "hostname":"ip-172-26-0-229","instance_id":"i-...","managed_node":"mi-...",
 "private_ipv4":"172.26.0.229","region":"us-east-1",
 "schema":"bakata-production-host-v1"}
```

Un registro ausente, incompleto, no canónico, con permisos o propietario
incorrectos, o con un hostname distinto del observado hace fallar el guard.
**No hay fallback** a ningún hostname histórico.

## Aprobación administrativa

Archivo root 0600 con esquema `bakata-production-host-admission-v1`, estado
`PRODUCTION_HOST_APPROVED`, la identidad exacta, `approval_ref`, `source_sha`
de 40 hex, `full_ci` (ID de ejecución) y `valid_until` (máximo 24 h).

La identidad se obtiene solo por lectura de AWS:

    aws lightsail get-instance --instance-name bakata-prod-2gb
    aws ssm describe-instance-information --filters Key=InstanceIds,Values=mi-...

## Procedimiento

1. Verificar en lectura que la instancia, IP privada y nodo SSM coinciden.
2. Crear la aprobación root 0600 con `approval_ref`, SHA, Full CI y vencimiento.
3. Ejecutar como root desde el checkout revisado:

       python scripts/research_production_host_admission.py --approval <aprobacion.json>

4. Verificar el registro y su lectura:

       cat /etc/bakata/research/production-host.json
       python -c "from intelligence.production_host import verify; print(verify())"

5. Migración: si ya existe otro registro, usar `--replace`. El registro
   anterior se archiva una sola vez como `production-host.previous.json`; nunca
   se sobrescribe. Si el archivo ya existe, la migración se bloquea para
   revisión.

## Idempotencia

- La misma aprobación repetida devuelve `{"state":"unchanged"}`.
- Una aprobación distinta sin `--replace` falla.
- Una segunda migración con archivo previo existente falla.
- Una instalación interrumpida deja el registro anterior o el nuevo, nunca una
  mezcla; el guard vuelve a fallar cerrado hasta reconciliar.

## Límites de seguridad

El registro es una expectativa explícita, root-only, versionada y auditable;
no es una atestación criptográfica. La autorización real sigue en IAM,
Roles Anywhere, las aprobaciones de ventana y el watchdog. En el sandbox de
arranque no hay red, por lo que la comparación disponible es el hostname del
kernel; este cambio conserva esa comprobación y elimina el literal histórico.

## Pruebas

`services/intelligence/tests/test_production_host.py`: registro válido,
hostname distinto, registro ausente/incompleto/no canónico/permisos/symlink,
aprobación vencida o incompleta, dirección no observada, idempotencia,
migración con archivo único y regresión que prohíbe hostnames literales en los
contratos del lector.
