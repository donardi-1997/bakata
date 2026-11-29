# Entrega mTLS fixture offline: bloqueo

**NO-GO:** no se implementa un emisor ni una entrega de material criptográfico.
El contrato de Fargate no especifica una frontera local de identidad y permisos
que permita demostrar que proxy y worker no pueden leer el paquete del otro.
Directorios separados, nombres de rol o permisos simulados en Python no son
aislamiento entre procesos; tampoco se ha validado una frontera de sistema
operativo portable para este repositorio. Un proceso privilegiado o el emisor
pueden necesitar acceso a ambos paquetes. No se debe interpretar el modelo de
prueba como protección frente a ellos.

Para desbloquear una implementación hacen falta, como mínimo, un diseño revisado
de identidades y adversarios locales, emisión efímera y transporte aislado,
pruebas de denegación cruzada ejecutadas bajo identidades reales, manejo de
fallos y limpieza, y verificación criptográfica de certificados, claves, SAN,
vigencia y pin. Hay que definir las garantías y limitaciones por plataforma;
la eliminación de archivos no demuestra borrado físico. La eventual revisión
AWS/IAM, el cliente real y el ciclo de vida del contrato original siguen
pendientes y separados de cualquier prueba local.

`python scripts/test-research-mtls-offline-contract.py` ejecuta únicamente una
especificación sintética de los contenidos permitidos por destinatario y de los
requisitos de evidencia para levantar este bloqueo. No genera ni entrega claves,
no crea identidades, no prueba permisos, criptografía ni limpieza, y no habilita
ningún despliegue o recurso remoto. Los valores y resultados son ficticios.

## Avance: ensayo de identidades Linux y PKI sintética

El NO-GO de AWS sigue vigente. Ahora `scripts/research_mtls_local.py` permite únicamente un ensayo local Linux desechable, como root confiable: CA y certificados EC efímeros con vencimiento exacto, máximo 30 minutos, CA privada retirada antes de exponer los paquetes, SAN `.invalid`, EKU por rol y pin DER del cliente. Los directorios 0750 y archivos 0440 pertenecen a root y al GID específico (61001/61002); la prueba usa procesos reales con UID/GID distintos, sin grupos suplementarios ni capacidades, no-new-privs, y verifica lectura propia, denegación cruzada y de escritura, carga de clave/certificado, cadena estricta, SAN, pin, rechazo de ámbito inválido y retirada al salir incluso por excepción. Ejecutar solo en un runner desechable y confiable, sin otros procesos con esos IDs; no reutilizar estos IDs en producción. No subir artefactos de claves. Root, emisor y administradores privilegiados están fuera del modelo de adversario. La retirada de archivos no prueba borrado físico ni cubre SIGKILL, y las identidades fijas no aíslan ensayos concurrentes del mismo rol: ejecutar un único ensayo por entorno. No es un mecanismo de entrega AWS, no prueba IAM, mTLS entre tareas ni conectividad WordPress. Falta diseñar y validar la entrega por rol/run en Fargate, con revocación y supervisión independiente. CI incorpora la prueba Linux en runner GitHub sin credenciales AWS.
