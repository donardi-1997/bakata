# Recuperación comercial: checkpoint independiente

Base `d4734c6` (PR #326). La rama de este bloque es
`feat/mvp-prod-commercial-activation-agent3`; la rama solicitada
`feat/mvp-prod-commercial-activation` ya estaba asignada al worktree
`C:/Users/25fel/Documents/Bakata-Sol`. No se modificó ni se desplazó.
El PR #325 pertenece al agente de Intelligence; no se modificó.

## Evidencia y dependencias

- AWS STS de solo lectura identificó la cuenta `765761474007`.
  Lightsail y SSM identificaron PROD `bakata-prod-2gb`, IP `98.86.5.107`,
  nodo `mi-071156ed6317fad48`, Online. SSM de inventario
  `2962dabd-9a36-446c-91b3-9d96f0c4d35f`, Success/0, observó WP y DB
  activos y Nginx activo; no verifica comercio, restauración ni estabilidad
  futura. No se enviaron órdenes a TEST.
- El PR #327 (`b5fc0430f70fab51690b86e432d55b991515ad4c`) corrige
  la espera de MariaDB y el lock de backup; su Full CI
  [48311627361](https://github.com/donardi-1997/bakata/actions/runs/48311627361)
  aprobó seis lanes y `checks`. Integrado en `a453d9d`; no está desplegado.
  El restore fallido del backup
  `backup-20261209T130701Z` no es evidencia de recuperación: no repetir
  hasta integrar el fix y coordinar una ventana con el operador.
- El candidato comercial de #326 tiene validación de PR
  [48303488528](https://github.com/donardi-1997/bakata/actions/runs/48303488528)
  para `3fd21ddde92754e1bac63e2ecb28661f5e9ce927`. No es prueba de
  instalación, conexión a Dropi ni importación real.
- El contrato de backup remoto conserva un bloqueo previo del control de
  seguridad de la herramienta. No se ha vuelto a intentar ni se ha buscado
  otra vía. Requiere resolución explícita por el operador; los roles
  existentes solo admiten objetos sintéticos, no respaldos reales.

## Prevalidación offline de recibos

`scripts/candidate_backup_evidence.py` comprueba el vínculo entre recibo
local, hashes de los dos archivos y recibo de restore sin red; rechaza
inconsistencias, claves JSON duplicadas y resultados no exitosos. La salida
es exclusivamente `local-evidence-consistent`: no prueba autenticidad de
los recibos, consistencia de aplicación, disponibilidad en S3, restauración
remota ni autorización de publicación. No sustituye locks, protección de
archivos/identidad, validación de versiones S3 ni ejecución de restore;
no es una barrera de seguridad contra escrituras concurrentes.
Sus pruebas usan fixtures sintéticos y no llaman AWS, Docker ni WordPress.

## Pendientes coordinados

1. Coordinar con el operador el despliegue revisado de #327 y el restore
   local real y sus recibos sin concurrencia sobre PROD.
2. Resolver el bloqueo de seguridad de la herramienta antes de probar
   identidad, IAM y S3. Revisar protección, condicionalidad, checksum,
   versiones, IAM temporal mínimo, y restore remoto aislado del backup real.
3. Solo tras los gates de backup, revisar instalación transaccional,
   rollback y aislamiento del plugin comercial frente al lector de #325.
   Sin publicar productos ni enviar pedidos.
4. Conectar únicamente mediante el contrato comercial autorizado y probar
   sandbox antes de importación limitada a borrador. Clasificar WP-Cron y
   Action Scheduler por hook/efecto antes de reanudar cualquier tarea; no
   ejecutar automáticamente el backlog. Validar WooCommerce real aparte.
5. El agente de Control (#328) debe coordinar la ruta de release, y el
   operador serializar los cambios compartidos. No hay despliegue ni
   funcionalidad comercial demostrada en este checkpoint.
