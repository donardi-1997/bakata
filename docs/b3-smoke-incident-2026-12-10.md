# B3: smoke fuera del endpoint y corrección del paquete host

## Causa reproducida

El fallo del correlation ID
`428492071700489dbed789d8aa7fb92f0b20546f18974b42b17a0f7818980b72`
no se atribuye al arranque de Apache. Los eventos Docker conservados por SSM
`c1ba70f6-7332-4675-987a-317757f148d7` muestran que la candidata
`bf75b1fc…` completó inventario, HTTP y DB como staging y canonical, eliminó el
contenedor anterior y luego fue reemplazada por el rollback `ab5c4afe…`.
Este último también completó esas comprobaciones.

El smoke exterior del ejecutor usa `urllib`, que seguía automáticamente
redirecciones. En el runtime estable se reprodujo:

```text
SSM a895f523-e209-4ba1-a2c6-2e8ebbb9f611: Success
initial_http_status=301
redirect=http://127.0.0.1/  (sin :8080)
default_smoke=failed
error_class=RemoteDisconnected
```

La misma ruta exterior se verifica tanto en despliegue como en rollback;
su fallo explica el latch `runtime-rollback-unverified` aunque el adaptador
hubiese restaurado el runtime. Aumentar la espera interna no corrige esto.

## Contrato corregido

- Smoke dirigido al socket autorizado `127.0.0.1:8080`, sin proxies del entorno
  ni seguimiento de redirects. `Host: localhost` coincide con la comprobación
  interna del adaptador, sin modificar la URL de conexión.
- Se exige HTTP 200 en ese endpoint. Todos los redirects fallan, incluso
  autorredirecciones: un bucle tampoco acredita una aplicación utilizable.
- El redirect observado que elimina `:8080` es una regresión negativa:
  debe fallar y no se conecta al puerto 80.
- `Host: localhost` devuelve HTTP 200 en el endpoint efectivo:
  SSM `72c09a81-69b5-4f0e-be8a-7bcae19571fd`, Success,
  `host-localhost-status=200`. Esto es comprobación de contrato, no activación.
- HTTP 200 por sí solo no acredita la release: se mantienen imagen, identidad,
  mounts de código de solo lectura, inventario efectivo y DB del adaptador.
- Readiness HTTP/DB usa deadline monotónico por probe de 60 s, llamadas de
  máximo 5 s limitadas por tiempo restante y backoff 0.25/0.5/1/2 s.
  Conexión/timeout, HTTP 500/502/503/504 y pérdida de conexión DB son
  transitorios. Credenciales/DB inexistente, HTTP no permitido y errores de
  Docker/configuración fallan sin reintento. No se imprimen salidas ni secretos.
- El estado del swap pasa de `/run/bakata-prod-runtime-adapter` a
  `/var/lib/bakata-prod-runtime-adapter`, conservando escritura atómica, custodia
  0700/0600 y `fsync`. El estado legacy válido se migra antes de mutar runtime;
  estados contradictorios o inválidos bloquean.
- Restauración/reconciliación liberan primero el staging validado que pueda
  reservar la IP, y solo después reconectan el consumidor anterior. Se comprueba
  la dirección efectiva registrada. Sin estado y con canonical desconectado,
  se falla cerrado, sin inferir dirección ni borrar staging.

## Checkpoint productivo (lectura, no nuevo despliegue)

SSM `9320982d-1698-4ddf-966b-2d21e7695498`, Success:

- Checkout host `3c5353918deafca47abbd8c8ab24adfddc76c440`, limpio en tracked.
- Los 13 destinos coinciden con el manifiesto host instalado de #487.
- `current` y mounts efectivos apuntan a la release histórica
  `ee6bccce…-80a3c10a…`; candidata comercial `3899853…-ba9677ab…` no activada.
- WP canonical `bakata-recovery-wp-v3-20261208`, ID `ab5c4afe…`,
  IP `172.20.0.3`; `bakata-wordpress-1` no existe. No crear alias para ocultarlo.
- DB mantiene ID `626623e443a2d81d4c87b2f96234342ff3f84dc76f37e4fb56ba8367ac231fba`.
- Journal `rolled-back`, `recovery_scope=runtime-only`,
  `commercial_recovery_verified=false`; latch de instalación y marcador
  definitivo ausentes.
- Proxy real: `bakata-wordpress-upstream.service` y socket activos.
  `bakata-prod-upstream.service` no es su identidad.

## Gates aún obligatorios

Paquete host único con hashes regenerados, pruebas del entrypoint instalado
con Docker real, recuperación/interrupción/idempotencia, Full CI del SHA exacto,
aceptación independiente A1/A4, compatibilidad de migraciones, custodia de binds,
frescura de backup/pin y autorización aplicable al nuevo digest.
No confundir los tests del entrypoint con callbacks con una prueba E2E instalada.
No reinstalar B1/B2 ni repetir B3 a ciegas.

## Paquete propuesto para nueva aprobación

El wrapper shell fijo antes externo se incluye ahora como archivo fuente
verificable (no se modifica su contrato de dos argumentos). Son **14 archivos,
149440 bytes**; Python y dependencias 0644, wrapper 0755, todos root-owned al
instalar. El instalador debe aplicar los modos declarados, no asumir 0644 para
el ejecutable shell.

```text
source_commit = 5cd02995282bd1dc3cb18222a74bff502fbdb2cf
control-runtime-package-v1.json SHA256 =
f9a389ebce37c7e6dcd5853aabb4957fa3ee52504de4a05bcc3948ca242ba315
technical-window-release-digests-v1.json SHA256 =
414519ee5986cc055284d49b5b444e80ec1f08e31749cb5d9a18a845a230086d
```

Regeneración host-only: `python scripts/refresh_control_runtime_manifest.py`.
Rechaza fuentes sin commit; no reconstruye ni retransmite la release comercial.
Estos hashes **no constituyen autorización** ni acreditan los gates pendientes.

TEST intacto; `deploy_enabled=false`, Intelligence `activation=false`.
No activar proveedores ni Action Scheduler. Nunca restaurar automáticamente DB.
