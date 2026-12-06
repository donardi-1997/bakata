# BIF-209 — empaquetado del proxy y rehearsal de transporte

Imagen independiente live-proxy.Dockerfile, base Python fijada, no SDK ni
credencial Dropi, UID65534 y entrypoint live existente (deshabilitado sin
autorización). research_live_pki.py emite CA y certificados server/client
hasta expiración exacta del piloto (<=30min), SAN proxy.research.invalid,
pin SHA-256 DER del cliente, permisos separados 33/65534 y elimina material
del emisor antes de exponer montajes. Usar raíz privada del controlador y
mantener contexto hasta limpieza. No montar directorio emisor ni compartir
certificados con otros procesos.

CI añade rehearsal al shard live-reader usando la imagen WordPress ya
construida y la nueva imagen proxy. Red Docker internal independiente, sin
puertos publicados; upstream HTTPS sintético loopback, resolutor sentinel
inyectado sin DNS externo, CA de upstream solo en test. Reutiliza clases
ReservedProxy, PilotProxy y mTLS exactas. cURL usa opciones reales del
adaptador PHP; prueba ausencia de rutas default, conexión directa al host
local mapeado denegada, certificado cliente ausente, túnel TLS anidado
válido y replay denegado. No ejecuta ProductsModel ni http_api_curl en esta
prueba de transporte; la integración completa con WordPress y validación
de DNS seguro aún debe verificarse. No prueba egress real ni aislamiento
del host Docker. No deshabilita reject_unsafe_urls ni TLS del proveedor.

Siguiente: launcher que liga imágenes y contenedores exactos, red DB/worker
privada, proxy con salida propia controlada, montar ledger actual (no copia)
y PKI privados, entrega stdin, límite externo de proceso y cleanup de DB y
proxy. No habilitar acceso real hasta auditoría de ruta y credencial.
No se provisionan recursos AWS ni consultas live con este commit.
