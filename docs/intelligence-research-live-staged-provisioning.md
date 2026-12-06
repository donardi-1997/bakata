# BIF-209 — Aprovisionamiento automático por etapas

Candidato sintético, create-only. No instala servicios ni provisiona AWS.
No ejecuta la consulta de catálogo. No activa el proxy real ni recibe
credenciales Dropi. Se usa el código y las imágenes exactas del smoke
existente en runner GitHub-hosted desechable.

## Secuencia automatizada

1. Generar run sintético único, directorio privado, lock exclusivo, ledger
   y PKI efímera. Generar contraseña local de DB, sin token de proveedor.
2. Registrar intención inmutable, fsync antes de crear recursos.
3. Crear dos redes bridge internal (también la candidata a egress).
4. Crear DB detenida con almacenamiento tmpfs, password por archivo,
   sin volúmenes persistentes, sin puertos y sin restart.
5. Crear proxy detenido, sin flag live, read-only, sin capabilities,
   con PKI privada y ledger de solo lectura. Grupo suplementario 33
   permite leer ledger root:33 0640 sin cambiar UID principal del proxy.
6. Conectar y verificar configuración de redes e identidad de imágenes;
   publicar binding exacto en current.json antes de cualquier start.
7. Releer binding, verificar estado created, reconciliar contenedores,
   comprobar ausencia, eliminar redes por ID/labels y retirar archivos
   privados. Preservar ledger, intención y manifiesto durante el ensayo.

El hash de intención sintética no es una auditoría de egress. El launcher
live debe rechazar este binding porque ambas redes son internal y el
proxy está detenido. No reutilizar la intención ni las identidades para
una autorización real. El runner desechable elimina sus datos sintéticos
al final; no confundir con la retención de evidencia en un host real.

## Validaciones

Seis pruebas unitarias cubren construcción, rechazo de scope real, redes
externas, volúmenes persistentes, activación del proxy, rollback y
publicación. La prueba real Docker se añade al shard live-reader de
Dropify catalog validation: reutiliza las imágenes ya construidas y
MariaDB ya descargada. No elimina pruebas anteriores ni debilita el
check agregado. El workflow se habilita para el PR apilado específico.

## Pendiente / NO-GO

- CI exacto y compatibilidad real de Docker create/network connect con
  contenedores detenidos y tmpfs. Esta etapa no prueba MariaDB sobre
  tmpfs en ejecución ni arranque del runtime completo.
- Integrar arranque supervisado, bootstrap/doctor de DB desechable,
  servicio systemd de captura y recuperación de creación tardía.
- Ante create incierto antes del manifiesto, solo se limpian IDs
  confirmados; conservar intención y bloquear replay. Falta reconciliar
  recursos huérfanos de esa ventana después de crash; no asumir limpieza
  exitosa del host a partir del rollback de IDs conocidos.
- La limpieza de redes está implementada en la ruta de teardown staged,
  no en la recuperación de host del servicio systemd. No se elimina
  almacenamiento comercial ni se afirma borrado físico de disco.
- Auditar firewall, DNS y egress real. La red internal de este ensayo
  no acredita aislamiento del host de producción.
- Vincular credencial autorizada y ejecutar piloto acotado solo después
  de cerrar los gates anteriores.

No hay cambios en producción, QA, AWS ni proveedor.


## Arranque sintético y doctor (extensión del PR #217)

Una vez publicada la identidad exacta y comprobadas ambas redes internal,
el ensayo arranca exclusivamente la DB tmpfs. Espera healthcheck de MariaDB
con plazo monotónico y de pared, crea dos workers efímeros por ID e imagen
fijados y verifica sus argumentos, montajes, namespace y configuración
antes de iniciar bootstrap y doctor. El proxy permanece created, sin
escuchar; no hay reserva de página ni token. Se exige el marcador exacto
LIVE_CANDIDATE_BOOT_PASS y salida cero. Los workers se eliminan por ID
verificado y el finally del ensayo reconcilia contenedores, redes y
archivos temporales. Se conservan los registros durante la comprobación.

El ensayo hosted amplía el presupuesto sintético del run a 300 s, con
límite de 180 s para el arranque y límites por operación. Seis pruebas
adicionales comprueban modos, identidad, almacenamiento, red, manifiesto
y expiración. No es el supervisor de producción: SIGKILL, creación tardía
y reinicio del host aún requieren integración con el servicio systemd.
La nueva ejecución CI debe aprobar antes de considerar verificado el
arranque tmpfs. La aprobación anterior solo corresponde al head anterior
y al ensayo create-only.


## Recuperación de recursos antes de publicar el manifiesto

La intención v2 incluye la ruta exacta de PKI y el hash vincula el binding.
Al recuperar, bajo el lock y después de detener al creador, el inventario
filtrado por run se comprueba por IDs completos, roles únicos, nombres,
etiquetas, imágenes y configuración. Sin current.json solo se aceptan
DB/proxy detenidos en created y redes internal; nunca un worker inesperado.
La recuperación elimina primero contenedores, luego redes por ID y
finalmente archivos privados conocidos tras verificar ausencia. Conserva
ledger e intención. Con manifiesto válido, verifica su coincidencia con
la intención y utiliza teardown por IDs; las redes ausentes se aceptan
solo tras inventario exitoso. No sustituye documentos v1 ni manifiestos
parciales: quedan bloqueados para revisión manual.

La unidad systemd de recuperación se ejecutaría al existir cualquiera
de los dos documentos. No se instala ni habilita aquí.
El ensayo Docker hosted inyecta una BaseException justo antes de publicar
el binding, evitando el rollback normal, y luego comprueba recuperación
y repetición de limpieza. No equivale a SIGKILL ni reinicio real.
Una observación de ausencia no excluye una creación tardía posterior:
mantener NO-GO hasta verificar cgroup, daemon quiescente, reboot real,
servicio de captura y auditoría de egress en entorno autorizado.
