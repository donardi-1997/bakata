# Auditoría independiente — Agente 3

## Checkpoint: #369 (revisión en curso)

Base auditada: `5749bda983f2fd8c7b3d6da691a836330e05d27c`.
No se han realizado cambios en PROD, TEST, credenciales ni activaciones
durante esta revisión. No se afirma preparación comercial.

### Protección de integración verificada por API

`gh api repos/donardi-1997/bakata/branches/main/protection`:
check obligatorio `checks` de app `15368`; `strict=false`;
`required_approving_review_count=0`; resolución de conversaciones exigida;
`enforce_admins=true`. `rules/branches/main` devuelve `[]`.
GraphQL `reviewThreads` de #369 devuelve cero hilos.
El PR figura OPEN, CLEAN, con `reviewDecision=""`.

Por tanto, el rechazo histórico no demuestra revisión obligatoria. Su causa
exacta aún no está establecida; no modificar protecciones ni usar `--admin`.

### Defectos reproducibles de #369 y corrección

- Aceptaba publicación parcial con un solo objeto: exigir la secuencia real
  del publicador y los cuatro objetos más el recibo remoto.
- No vinculaba `complete` ni el restore al pin: comparar versión, hash y bytes;
  exigir el recibo local y resultados de restore aislado con conteos válidos.
- JSON con claves repetidas se aceptaba: reutilizar parser estricto existente.
- El mtime del pin rejuvenecía un punto antiguo y permitía fechas futuras:
  usar la captura del ID del backup y rechazar captura futura.
- Staging predecible podía truncar un archivo existente: usar archivo temporal
  exclusivo 0600, reemplazo atómico y fsync del directorio.

El agregado sigue siendo evidencia local custodiada, no una consulta S3 ni
garantía de retención, backups recurrentes, RPO/RTO o recuperación de binds
externos. No habilita despliegues.

### Validación local y limitaciones

La suite específica se ejecuta en WSL/POSIX. Fast nativo Windows falla por
dependencias POSIX (`fcntl`, `O_NOFOLLOW`, privilegio de symlinks) y por digest
del workflow. Fast WSL reduce los fallos a Git del worktree Windows no
resoluble desde Linux y digest del workflow del checkout. Conservar log
`%TEMP%/opencode/agent3-fast-posix.log`; no declarar Fast aprobado.
Full CI debe validar el SHA corregido antes de integrar.

## Hallazgo de runtime pendiente, no resuelto con #369

`bakata_prod_release_executor.py` declara explícitamente que no opera Docker.
`install()` y `recover()` restauran punteros; `activation_state()` solo verifica
existencia de un archivo. Eso no demuestra recreación de contenedores ni mounts
de la release anterior. No crear el marcador de activación hasta verificar el
ejecutor real acordado con Control. El contrato estático #366 no sustituye esa
evidencia. Preservar `deploy_enabled=false` e Intelligence `activation=false`.

## Siguientes gates

Auditoría MP ante proveedor indisponible; lectura actualizada y saneada del
runtime real; coordinación con propietarios de Control, catálogo, BCI y
contratos WooCommerce; pruebas reales sandbox autorizadas y solicitud única
de ventana. Una CI verde de #369 no convierte estos gates en GO.
