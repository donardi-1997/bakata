# Controlador de censo — contrato de admisión y custodia PKI

Estado: vigencias de certificados aprobadas por el propietario el 2026-12-08.
El contrato sigue sujeto a revisión e integración. No constituye emisión,
instalación, activación ni autorización de consultas a Dropi.

## Alcance y separación de responsabilidades

El controlador dedicado de Bakatá Intelligence administra ventanas acotadas del
lector. Su identidad es distinta del lector, del escritor de credenciales y
del operador administrativo. Se usa la plantilla existente
`infra/research-worker/catalog-census-controller.template.json`, sin ampliar
su política IAM. Cuenta y región de producción: 765761474007 / us-east-1.
Rol previsto: BakataIntelligenceCatalogCensusController.
El CN exigido por la plantilla es
`bakata-intelligence-catalog-census-controller`.

La emisión criptográfica corresponde a un procedimiento administrativo
autorizado y revisado. Este documento establece criterios de aceptación,
no un mecanismo de emisión alternativo. No se reutilizan las CA del lector,
broker o pilotos. Si el canal administrativo no permite emitir material
o no existe un procedimiento aprobado, se mantiene el estado bloqueado.
No se deben sortear restricciones del entorno.

## Parámetros del contrato

| Parámetro | Valor |
|---|---|
| Vigencia máxima de la CA | 365 días (aprobado por el propietario) |
| Vigencia máxima del certificado cliente | 90 días (aprobado por el propietario), siempre dentro de la vigencia de la CA |
| Revisión preventiva | 30 días antes del vencimiento del cliente o CA |
| Sesión de Roles Anywhere | 900 segundos (contrato existente) |
| Custodia de claves privadas | Administración autorizada, exclusivamente en el servidor |
| Política de renovación | Manual y revisada; no se instala un timer de emisión |

Decisión del propietario, 2026-12-08: «Apruebo una vigencia de 365 días para
la CA y 90 días para el certificado cliente. Actualiza el contrato PKI.»
La aprobación se limita a esas dos vigencias; no acredita emisión ni aprueba
un procedimiento nuevo. La revisión preventiva de 30 días y la renovación
manual se mantienen como criterios propuestos, pendientes de revisión.
No confundir duración de un certificado con vigencia de una autorización
comercial.

## Contrato de entrega y aceptación

El runtime `catalog_census_runtime.py` requiere estas rutas:
`/etc/bakata/research/catalog-controller-identity` y su subdirectorio
`client`, ambos root:root 0700; `client/client.pem` y
`client/client.key`, ambos root:root 0400. Archivos regulares con un solo
enlace, sin symlinks, ancestros root sin escritura de grupo u otros.
La custodia de la CA debe permanecer separada del directorio cliente y
fuera del alcance del proceso WordPress. Se conserva el signing helper
existente con el hash fijado en `research_reader_identity.py`.

Antes del stack, el responsable de PKI aporta solamente:

- PEM público de la CA, huella SHA-256 del certificado DER y vigencia UTC.
- Huella SHA-256, emisor, sujeto y vigencia del certificado cliente.
- Evidencia local de la cadena válida, correspondencia clave/certificado,
  propósito de autenticación cliente, CA independiente y restricciones X.509.
- Evidencia de permisos, propietario, ausencia de enlaces y separación
  respecto a las identidades existentes.
- Referencia del procedimiento aprobado y del responsable de emisión.

No se transfieren claves privadas, sesiones, secretos, dumps ni archivos de
credenciales por Git, S3, mensajes, logs o salidas de SSM. No se aceptan
certificados de otra finalidad ni evidencia parcial como prueba de admisión.

## Aprovisionamiento posterior

1. Comprobar cuenta, región, ausencia de colisiones y huella de la CA
   entregada contra el recibo del responsable de PKI.
2. Crear únicamente el stack dedicado desde la plantilla versionada, con
   el PEM público. El perfil y el anchor nuevos deben nacer deshabilitados.
3. Leer los tres outputs, comparar trust y política inline/session
   exactamente con el contrato. Simular acceso a los targets permitidos
   y denegación a secretos, escritor, IAM y recursos fuera del alcance.
4. Conservar evidencia del stack y los ARNs. La creación de recursos no
   concede permiso de activación. Una prueba STS del controlador requerirá
   admisión explícita y cierre verificado, sin habilitar el lector ni
   consumir llamadas a Dropi.

## Renovación, revocación y recuperación

Antes de renovar, bloquear nuevas ventanas y reconciliar cualquier reserva
activa o incierta. Verificar cierre del egreso, ausencia de recursos del
piloto y perfil/anchor del lector deshabilitados. La identidad del controlador
se mantiene deshabilitada durante una intervención de custodia. Revisar las
sesiones ya expedidas: deshabilitar un perfil no las revoca instantáneamente.

La renovación requiere nueva evidencia de cadena, vigencia y custodia.
Si cambia la CA, tratar el cambio de confianza como una nueva admisión
de CloudFormation/IAM, no como una sustitución silenciosa del certificado.
Ante sospecha de compromiso, detener el controlador y el lector, preservar
evidencia y coordinar revocación con el responsable de PKI. No restaurar
claves antiguas por conveniencia. Si no hay recuperación aprobada, emitir
una nueva identidad mediante el procedimiento autorizado.

## Estado y puertas pendientes

El botón de lectura del PR #298 registra una solicitud, no una autorización
de IAM ni un presupuesto. El censo histórico de 13 páginas y la observación
correctiva independiente de página 1 se preservan. La emisión, el stack, la
prueba STS, el paquete recurrente, el seed, las barreras de arranque y la
política ligada a la solicitud deben aprobarse y verificarse antes de operar.
No se instala un timer ni se altera Docker, WordPress o MariaDB por este
documento.


## Procedimiento candidato de emisión local (pendiente de aprobación)

`scripts/research_catalog_controller_pki.py` propone emisión local mediante
Cryptography, curva P-256 y SHA-256; CA autocertificada con pathlen 0,
keyCertSign/cRLSign, cliente no CA con digitalSignature y clientAuth.
Las dos vigencias son exactamente las aprobadas, dentro de la cadena.
El script no llama AWS, no imprime claves, no activa perfiles ni lectores.
La CA se custodia bajo `/etc/bakata/research/catalog-controller-ca` y la
identidad en la ruta exacta del runtime, directorios 0700 y archivos 0400.
No se exportan claves; la CA pública se entrega por un procedimiento separado.
La clave CA permanece local sin passphrase, protegida por root; esta decisión
requiere revisión del propietario y de la custodia antes de emitir.

Requiere checkout exacto bajo custodia root y Full CI, recibo administrativo
root:root 0600 `bakata-controller-pki-issuance-v1` con host, estado
PKI_ISSUANCE_APPROVED, approval_ref, source_sha, full_ci y valid_until
(hasta 24 h). El canal administrativo debe verificar lector/anchor/perfil
deshabilitados, ausencia de watchdogs y colisiones, ausencia de ventanas
activas y política no aprobada. La CLI comprueba host, policy, unidades,
helper y checkout; el recibo no sustituye la verificación AWS externa.

La reserva exclusiva .catalog-controller-pki-issuance persiste la aprobación;
la emisión genera material en staging privado, verifica clave/cadena y
restricciones, publica las dos rutas mediante rename no-replace, revalida
y emite un recibo de huellas y fechas. Una interrupción conserva los archivos
privados, bloquea reemisión y requiere revisión administrativa; no hay
eliminación ni rollback automático de material criptográfico. El recibo
completo es condición para el futuro stack. Foundation checks ensaya el
motor en un directorio temporal con claves sintéticas, cadena OpenSSL y
cuatro fronteras de interrupción. No se crean recursos de producción en CI.
