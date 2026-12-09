# MVP: recuperar Dropify comercial en PROD

Base main 44d03a5099a47ef076ab9a64e369d01c34f7d95a.
PR de captura #325 independiente. No se cambia WordPress activo en este incremento.

## Estado observado

Auditoría SSM 1c3d3543-40fd-4e04-a889-4cad22bdaed6: agregados PHP
antes de fallo de shell. SSM aa3661f5-e966-4cb7-8415-cc3137adf99a
Success/0: WordPress sobre red Docker internal, sin puertos de contenedor.
WP_HTTP_BLOCK_EXTERNAL=true, WP_ACCESSIBLE_HOSTS no definido,
DISABLE_WP_CRON=true, ambiente staging. WP_Http bloquea categories
sin efectuar transporte. 13 acciones vencidas y una futura; siete gateways
apagados. No ejecutar la cola completa para eliminar el aviso.

## Paquete comercial

Conservar la separación entre el lector aislado y el plugin comercial.
El builder normal (sin catalog-only ni zero-based-offset) aplica los
parches acumulados existentes sobre el ZIP público 4.7.3 exacto.
Se añade una variante commercial al sandbox desechable, que verifica
activación con versiones fijadas y CRUD sintético de borrador, sin
consultar al proveedor. La rehearsal reconstruye el candidato con el
mismo builder, verifica ZIP/árbol, ensaya interrupción y rollback
de directorios. No cambia la evidencia del catalog-only original.
El artefacto dropify-commercial-validation aparece únicamente tras
todos los checks del workflow. Es candidato, no autorización de deploy.

El ensayo temporal comprueba recuperación tras interrupciones antes del
primer rename, entre renames y después del segundo, además de rollback
completo; rechaza alteraciones y un destino de recuperación ocupado. En
POSIX ensaya además esos tres puntos con journal y fsync de archivos y
directorios, terminación abrupta de un proceso y recuperación en otro.
También se ensaya interrumpir la recuperación después de registrar intención,
de apartar el candidato y de restaurar el original; otro proceso valida el
estado y la completa. No simula interrupciones durante la escritura del
journal o fsync, ni demuestra resistencia a apagón real, seguridad de rutas
del host, coordinación con WordPress o recuperación de DB. Es una simulación
aislada, no un instalador para el host ni autorización de sustitución.

## Siguiente puerta MVP

1. Obtener evidencia Full CI y Dropify catalog validation para el SHA
   exacto. Verificar identidad, huellas, archivo original y candidato.
2. Preparar respaldo nuevo y ensayo de sustitución sin usar datos reales
   en CI; conservar reversión. Revisar los hallazgos aún abiertos de
   token/metadata, importación de borradores y despacho. No presentar CRUD
   sintético como prueba de importación o pago.
3. Diseñar conectividad comercial específica y revisar todos los callers
   requeridos. No añadir un permiso global de dominio ni convertir sin
   revisión la red internal. El resolvedor y boot de PROD fijan membresía,
   montajes e identidad del runtime: cambiar la topología exige actualizar
   y validar dichos contratos. Mantener controles vigentes de checkout.
4. Probar categorías y lectura/importación de un borrador en sandbox
   autorizado, incluyendo TLS y negativas de mutación. No enviar pedidos.
5. Recuperar cron por separado tras clasificar todos los hooks vencidos,
   incluyendo WP-Cron no solo Action Scheduler; no ejecutar indiscriminadamente
   el backlog ni reutilizar el runner ligado a QA.

No cambiar permisos ni activar broker/lector, no desbloquear red ni API,
no ejecutar tareas, no modificar TEST, pagos, credenciales o pedidos.
