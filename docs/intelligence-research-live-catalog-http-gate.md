# Lector real — frontera HTTP de una página (BIF-209)

Autorización del propietario confirmada para piloto de lectura, no para
recurrencia. Host operativo prelaunch: producción; no cambiar el WordPress
comercial a staging. El proceso de investigación tendrá identidad CLI
independiente `https://research.invalid`, sin servidor web ni DNS público
para esa identidad. El build catalog-only preparado nunca reemplaza el
plugin comercial.

## Implementado
`infra/research-worker/live-catalog-http-gate.php` conecta el predicado
revisado con `pre_http_request` de WordPress. Instalación previa al bootstrap
del conector; deniega HTTP hasta armar una página. Requiere aislamiento
declarado, CLI, staging del proceso independiente, usuario administrador de
ese proceso, constantes de lote coincidentes, credencial exacta y
verificación fuerte de reserva persistente mediante callback del controlador.
En el límite HTTP revalida el request exacto, reserva SQL del conector,
vigencia y reserva externa; consume admisión antes de evaluar; cualquier
error cierra el proceso. Una sola solicitud admitida por proceso, no retries.
No imprime credencial ni cuerpos y no implementa transporte propio.

Esto es una defensa cooperativa de aplicación, NO una frontera de red, ni
un loader de credenciales, ni una prueba de que un callback arbitrario sea
una reserva auténtica. No instalar en la tienda ni añadir a imagen fixture.
La futura imagen live debe integrar el gate MU antes de cualquier HTTP,
armarlo desde un launcher revisado y conservar todos los controles del
`dropify-capture-page.php` sin cambiar sus rechazos. No usar callbacks que
retornen true incondicionalmente. PHP/WordPress no impide que código
comprometido omita el hook: egress de red independiente es obligatorio.

## Requisitos de integración y GO real
- Cuenta/tienda aprobada y credencial de mínimo alcance. Crear por canal
  privado envelope `bakata-dropify-research-secret-v1` bajo
  `bakata/research/dropify/`, fijar ARN, VersionId y AWSCURRENT; no leer
  token de base comercial ni copiar DB; revisar riesgo si proveedor solo
  ofrece credencial compartida.
- Construir y revisar imagen live aparte, sin fixture, sin montajes live,
  DB vacía propia y bootstrap con HTTP denegado. Mantener versión de
  WordPress/WooCommerce revisada y digest de catalog-only. Inyectar
  exclusivamente credencial autorizada después de admisión persistente.
- Reservar páginas 1–3 por run y tienda en ledger live separado del
  namespace FIXTURE; reservar antes del envío; guardar solo proyección
  validada, bloqueo global, pausa >=10 s, parar ante parcial/vacía, error,
  403/429, drift o incertidumbre. No reintentar ni superar tres llamadas.
- Egress solo al endpoint aprobado mediante red/proxy revisados, TLS
  extremo a extremo, sin ruta alternativa, autenticación, deadline
  externo y limpieza verificable. No activar flags fixture como sustituto.
- Primer piloto con tamaño 10 y offsets 0,10,20; no elevar a 20 filas ni
  certificar semántica remota/cobertura sin evidencia. Ingestión automática
  y métricas sanitizadas, no órdenes, importación o publicación.

Estado AWS observado 2026-12-06: stack foundation UPDATE_COMPLETE,
EnableFixtureNetwork/EnableFixturePersistence/EnableProxyFixture false,
tres ECR de investigación, sin tareas/definiciones activas en inventario
anterior, cero secretos listados bajo prefijo de investigación (solo
metadatos). No se habilita infraestructura con este cambio.
