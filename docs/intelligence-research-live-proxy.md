# Habilitación 3 — Proxy dedicado de catálogo live

Candidato, todavía sin infraestructura habilitada. WordPress conserva el
conector y sus gates existentes; el hook http_api_curl configura CONNECT
HTTPS hacia proxy.research.invalid:8443, CA propia, certificado/clave de
cliente y verificación estricta de hostname y cadena del proxy y proveedor.
Sin bypass NOPROXY ni redirecciones. No intercepta TLS del proveedor. La
página exige que el hook haya sido usado, pero esto no impide por sí solo
otro transporte: la red debe negar rutas alternativas. No exportar claves
TLS ni logs de peticiones. Certificados exclusivos del run, servidor con
SAN correcto, pin DER del cliente, montajes read-only y privados.

research_live_proxy es entrypoint separado (no habilita fixture). Reutiliza
PilotProxy, autenticación mTLS, validación DNS pública, dial numérico,
destino exacto y límites existentes; consulta el ledger SQLite autorizado
en solo lectura, run/expiry/reserva actual y máximo una admisión por página.
Un fallo consume admisión; no reintentar. El contador del proxy es en memoria:
no reiniciar/recrear el proxy durante piloto, no usar otro ledger. El gate
PHP y los recibos SQL/SQLite siguen siendo necesarios. CONNECT no verifica
path ni cuerpo cifrado; la defensa de aplicación es cooperativa.

## Próxima prueba y despliegue
- Construir imagen proxy candidata fijada por digest, provisionar PKI
  efímera y montar ledger real read-only, sin copiar el archivo ni secretos
  comerciales. Probar cURL real con mTLS y TLS anidado en red sintética.
- El worker y su DB en red privada sin salida directa; proxy con interfaz
  privada dedicada y salida controlada. No publicar puertos. Verificar
  rutas, DNS, bloqueo directo y de acceso al host/metadatos; no confiar
  únicamente en Docker internal o SG. El transporte WP puede resolver
  proveedor para reject_unsafe_urls; revisar DNS sin desactivar ese gate.
- Launcher debe comprobar identidad/digests, permisos y salud, límites de
  memoria/CPU, watchdog independiente, sin reinicio, log seguro y cleanup.
  No ejecutar la ruta real antes de cerrar todos esos gates.
- Tests actuales solo verifican opciones cURL y admisión del ledger, no
  handshake real ni infraestructura AWS. Se mantiene 3 páginas/10 filas,
  sin consultas live, timer o cambios en storefront/QA.

Fuentes técnicas: https://developer.wordpress.org/reference/hooks/http_api_curl/
y https://curl.se/libcurl/c/CURLOPT_PROXY_SSLCERT.html .
