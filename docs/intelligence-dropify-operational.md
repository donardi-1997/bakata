# INT-15E — Validación operativa

> **Archivo histórico:** el host antes denominado Dev se clasifica ahora como
> producción. No ejecutar el preflight local de esta guía ni respaldos/
> despliegues sobre un host activo sin identidad confirmada y autorización
> owner/operator; esta documentación no prueba que los wrappers estén instalados.

## Estado de partida

PR #56 integrado en main (f110fef958cb7e87bfbdfe25ef3648ca28c05d80), CI y deploy_dev 45919326230 exitosos. El despliegue conserva los volúmenes de WordPress y solo actualiza el código de Bakatá; no implica sustitución del Dropify activo ni prueba de conexión con proveedor. El ZIP 4.7.3 aportado coincide con la huella auditada.

## 1. Preflight local histórico, sin mutación (no ejecutar sobre el host activo)

El comando original apuntaba al servidor entonces llamado desarrollo. Se
conserva para auditoría, pero no es un procedimiento vigente de QA/producción:
seleccionar un backup/ZIP y ejecutar código root-only en el host requiere una
autorización y target aprobados por separado. No se ha comprobado la existencia
ni el estado actual del script o su wrapper.

Invocación histórica (solo referencia, **no ejecutar**):

    sudo python3 scripts/dropify-dev-preflight.py --backup /var/backups/bakata/backup-FECHA_UTC --original /ruta/privada/wc-dropi-integration.4.7.3.zip

El código exige root, backup privado, manifiesto/hash/compresión válidos y commit; su consulta Docker solo enumera hashes del plugin y no carga WordPress. Eso describe su implementación histórica, no evidencia de target, backup restaurable o autorización presente. No usar el prefijo `dev` para inferir que un recurso es desechable. No restaurar sobre ningún QA/producción activo.

## 2. Paquete y control de solicitudes

Workflow Dropify catalog validation construye el ZIP a partir del original hash-pinned. Además de las suites anteriores, ejecuta 18 procesos PHP herméticos que invocan el método getProducts parcheado con transporte y base simulados: casos correctos (dos offsets), producción, GET, permiso, nonce, vencimiento, alcance, destino incorrecto, token ausente, fallo de reserva, transporte fallido, HTTP 403/429/302, JSON inválido, tamaño y cardinalidad. Verifica que se reserva antes de llamar y no repite, TLS y sin redirecciones, proyección sin canarios de token. No hay conexión real a Dropi. Se cambia add_option por INSERT en el índice único option_name de WordPress, sin upsert/caché; el stub prueba el contrato, no la carrera real con MariaDB. Se restringe este piloto a la URL colombiana ya definida por el conector y reject_unsafe_urls. No autoriza otras regiones ni añade un segundo cliente. Egress de infraestructura sigue siendo requisito separado.

## 3. Validación operativa autorizada

Solo después de CI verde, preflight, recuperación comprobada, clon aislado, aprobación del operador/proveedor y revisión de seguridad del token, seguir el procedimiento de docs/intelligence-dropify-catalog-bridge.md. No desactivar el bloqueo de cuarentena ni habilitar consultas hasta que exista una política egress específica revisada. No pasar credenciales por chat o GitHub. No instalar el ZIP en el sitio activo sin coordinación explícita. La primera consulta autorizada queda limitada a una página de diez filas, sin reenvíos; tras revisión se puede aprobar otra página si las condiciones y frecuencia lo permiten.

## 4. Comparación offline de paginación

Desde services/intelligence, con dos o tres snapshots autorizados y privados:

    python3 -m intelligence.dropify_pagination /ruta/privada/pagina1.json /ruta/privada/pagina2.json

Comprueba schema, tienda, tamaño y digest de búsqueda iguales, páginas consecutivas, referencias de aprobación distintas y capturas secuenciales recientes. La ventana de 30 min es un límite analítico, no una instrucción de frecuencia; si las condiciones autorizadas requieren más separación, no forzar la comparación. Detecta IDs solapados, orden no ascendente y página parcial antes de la siguiente. Devuelve hashes, recuentos y anomalías, sin IDs individuales. Incluso sin anomalías no certifica cobertura ni semántica remota de offset; validar con proveedor. No consultar más páginas para intentar evadir errores.

## 5–6. Persistencia y evaluación

Usar BridgeArchive ingest y candidates (ver INT-15D) para conservar snapshots aprobados. Reportar filas recibidas, observaciones nuevas y desconocidos, no extrapolar catálogo total. Revisar moneda COP, costo final independiente, identidad de cuenta/producto y disponibilidad vendible; solo después usar link-score con evaluación de CommercialStore vigente y mapeo explícito. No crear productos ni iniciar despacho.

## Límites de la entrega

Preflight y comparador implementados y pruebas sintéticas añadidas. No hay acceso directo confirmado al servidor o administración autenticada en esta sesión. No se ha verificado backup real, restaurado clon, sustituido plugin, consultado Dropi ni almacenado productos reales. La revisión de paginación es offline. La vinculación de scoring requiere observaciones reales y evaluaciones revisadas. El estado de CI debe comprobarse antes de fusionar.
