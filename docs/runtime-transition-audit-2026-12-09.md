# Runtime — auditoría de instalación y extensión de recuperación

## Lectura real autorizada, no modificación de PROD

SSM `9bace6a1-e3ed-4a89-b2bd-12b960819048` Success/0:
wrapper `/usr/local/sbin/bakata-prod-release` SHA-256
`13a9f564372d42ac1095131eaccff110fbd6212c8d18f0d83a03a7acd9cb27c5`,
invoca `/usr/local/lib/bakata/release_executor.py` con SHA/correlación.

SSM `255022ad-bce5-48c4-891c-79c863b686b3` Success/0:
implementación root:root 0644, SHA-256
`e40a35e455f237120a574909115248ec5bbdda2140fcd7259615e043dd5e687a`.
La fuente leída no contiene `journal_block` ni el latch agregado en el
checkpoint #334. No opera Docker; `smoke()` solo prueba HTTP.
No se ejecutó el wrapper ni se alteró su marcador.

SSM `65db19ab-3da5-42d0-8626-7364499d24df` Success/0:
WP monta core/tema desde la release concreta `ee6bccce…-80a3c10a…`;
`/srv/bakata/current` y `/etc/bakata/runtime-consumes-current` ausentes.
Ejecutor y directorio `/var/lib/bakata/production` sí existen.

## Corrección acotada al ejecutor existente

- Extensión Python `runtime_apply(release)` inyectada, no comando arbitrario.
  El propietario del runtime debe recrear y comprobar mounts, imagen y salud
  antes de retornar, tanto al instalar como al recuperar la release anterior.
- Se ejecuta bajo el lock compartido, después del puntero y antes del smoke.
- Un fallo de rollback conserva marcador y journal de reconciliación. Un
  corte durante la transición conserva el estado `runtime_required`.
- Recovery sin adaptador no declara rollback para un journal de runtime;
  recovery con adaptador exige lock, marcador y smoke explícitos.
- Fsync del directorio para puntero/journal/marcador; journal corrupto bloquea;
  se revalida el latch dentro del lock. Fixtures CLI no usan el lock del host.
- CLI real sin adaptador sigue bloqueado aunque exista el marcador de consumo.
  No se añadió ni se instaló un adaptador de PROD.

## Pruebas y alcance

`python3 scripts/test_bakata_prod_release_executor.py -v`: suite heredada.
`python3 scripts/test_bci_runtime_transition.py`: regresiones POSIX.

Prueba opt-in:

```sh
BAKATA_RUNTIME_DOCKER_TEST=1 \
BAKATA_RUNTIME_TEST_IMAGE="$(docker image inspect python:3.12-slim --format '{{.Id}}')" \
python3 scripts/test_bci_runtime_transition.py DockerRuntimeProof
```

Usa un ID local inmutable, `--pull=never`, nombres aleatorios exclusivos
`bakata-a3-runtime-proof-*`, red `none`, filesystem de contenedor read-only,
bind read-only, sin capabilities ni puertos. Recrea contenedores reales,
comprueba bytes por `docker exec`, inspecciona identidad/mount y elimina
solo su propio contenedor. No usa DB, credenciales ni recursos PROD/TEST.
La fixture de Docker **no es el adaptador comercial**: no certifica WP/DB,
migraciones, HTTP, pagos ni arranque ordenado.

Resultado local de esta revisión: 18/18 heredadas, 5/5 regresiones POSIX,
2/2 pruebas Docker. Rollback: IDs `7206a64d…`, `13de80af…`, `f53477c8…`;
recuperación tras interrupción: `96ad72e1…`, `a116bc6d…`, `717b153a…`.
En ambos casos los bytes ejecutados al final son `first`, con red `none`;
los contenedores propios fueron eliminados al terminar.
Fast Windows con el runner actual: `32 pass, 3 skip, 0 fail`, validaciones
de dependencias, seguridad, diseño y Compose completadas. Los skips POSIX
del Fast no sustituyen la suite específica ejecutada arriba en WSL.

## Dependencias para Agente 1 y ventana única

1. No crear el marcador de consumo ni activar Control con el ejecutor leído:
   difiere del checkpoint de recuperación. Verificar paquete/SHA instalado.
2. Integrar la extensión con el runtime existente, no otro sistema de releases:
   recrear WP con los binds concretos resueltos desde `current`, sin reemplazar
   volúmenes ni credenciales. Verificar imagen, mounts, red y release ejecutada.
3. Reconciliar manifiestos: el runtime instalado usa `runtime-manifest.json`
   con `schema=bakata-composite-runtime-v1`, lista de 147 archivos; #366 usa el
   mismo nombre de schema para un contrato de infraestructura y exige además
   `release-manifest.json` de formato distinto. No inventar compatibilidad.
4. Mantener `deploy_enabled=false`, Intelligence `activation=false`.
   Acordar un único SHA final, backup reciente verificado, política de
   migraciones compatible hacia atrás, smoke comercial y rollback operativo.
5. No ejecutar en PROD antes de aprobación específica de la ventana; las
   pruebas aisladas no justifican activar ni alterar el runtime existente.
