# BCI — estabilización de Chromium en CI

Candidato P0; no modifica suites, locks, versiones, permisos de workflow,
entornos comerciales ni el gate Full CI.

## Evidencia previa

| Foundation run | browser_commerce | install-deps |
|---|---:|---:|
| 48111771611 (#298) | 679 s | 517 s |
| 48083770721 (#296) | 685 s | 507 s |
| 48081137876 (#295) | 206 s | 15 s |

Medición: timestamps de inicio/fin de logs y duration_ms de la acción.
En #298 hubo cache hit de Playwright; el mirror regional de Ubuntu
us-east-1.ec2.archive.ubuntu.com presentó pausas de 71–134 s en
descargas y reintentos. Los otros lanes de #298: offline 47 s, backup
103 s, admin 142 s, catalog 123 s, store 181 s.

## Cambio

Se conserva la instalación de Chromium y dependencias según el lock,
con npm y caché de navegadores ya existentes. Solo en runner hospedado
GitHub Ubuntu Noble x64, el helper reconoce los stanzas deb822 firmados
del mirror regional observado y cambia exclusivamente sus URI al
archivo oficial HTTPS de Ubuntu. No cambia suites, componentes ni
Signed-By; no usa descargas directas de .deb ni relaja apt-secure.
Configura timeout de red 20 s y dos reintentos de APT. No son un deadline
global ni garantizan que cada descarga termine en 20 s. Restaura la
configuración al salir; layouts desconocidos conservan su origen.
Registra BCI_TIMING chromium_system_seconds, source y exit en el summary.

Referencias: https://documentation.ubuntu.com/security/software-integrity/archive-verification/
y https://manpages.ubuntu.com/manpages/noble/man5/apt.conf.5.html

## Aceptación

Full CI exacto, incluidos 6 lanes y checks; pruebas unitarias de
transformación de fuentes y validación de sintaxis shell. Comparar
tiempo de instalación y ruta crítica en al menos tres runs completos,
incluyendo hit/miss cuando sea posible; no afirmar ahorro hasta medir.
Objetivo inicial 180–240 s de ruta crítica en condiciones normales.
Si el mirror oficial resulta más lento o falla, revertir el cambio o
revisar una estrategia de espejo alternativo; no saltarse dependencias.

## Segunda iteración — caché de descargas APT verificadas

Run 48117469673: los siete checks requeridos pasaron. Ruta crítica
7m33s frente a ~11m20s anterior, una comparación observacional y no
prueba causal. Chromium admin 328 s, catalog 230 s, commerce 14 s.
Persistió la variabilidad de red, por lo que se incorpora caché de
archivos .deb únicamente. Key exacta por runner Noble x64, ImageVersion,
semana UTC, lock npm y hashes de helpers; sin restore-keys.
Si la versión de imagen no está disponible se conserva la ruta previa.
Guardar solo desde main protegido. El primer run de PR puede ser un miss
y no precalienta main.

Se usa un directorio APT privado root-owned de vida corta; los bytes
restaurados se validan contra índices APT actualizados con verificación
normal y Error-Mode=any, tamaño y SHA-256 exactos, sin ejecutar ni leer
metadatos del .deb. No se cachean índices, claves, configuración, binarios
instalados ni locks. Se rechazan enlaces, nombres desconocidos y versiones
ambiguas; se limita a 128 archivos/128 MiB. Si refrescar índices falla, no
se importa nada y la instalación normal sigue siendo obligatoria.
Se exportan únicamente descargas verificadas de una instalación exitosa.
La caché no sustituye el resolvedor ni el instalador Playwright.
El summary y logs muestran cache hit/miss y cantidad verificada/exportada.
La preparación paralela queda pendiente. No se atribuye reducción
adicional sin medición de hits reales después de integrar.


## Tercera iteración — prueba de recuperación real antes de publicar

Run 48119772257 (c0eae0f): 7/7 checks requeridos aprobados; los demás
workflows de PR también aprobaron. Desde el primer timestamp del runner
hasta el último del gate: 245 s (4m05s), frente a 453 s en el primer
candidato. Chromium admin 14 s, catálogo 53 s, comercio 47 s; los tres
lanes observaron cache miss y exportaron 11 paquetes verificados cada uno.
Por ello, la mejora de tiempo observada NO se atribuye al cache hit.
La medición no incluye cola anterior al primer runner.

Antes de permitir el guardado de una caché no vacía, el candidato
reproduce la restauración de sus descargas reales en otro directorio
root-owned recién creado. Exige igualdad de conteos, nombres y SHA256
y elimina el directorio al salir. No reinstala paquetes ni hace un
segundo apt-get update para esta prueba local. Los índices son los de la
instalación de ese mismo run; un hit persistente sigue requiriendo
actualización autenticada y validación completa. Se registra replayed
en BCI_TIMING. No se cambia la regla de guardado solo desde main
protegido ni se concede autoridad de despliegue.


## Cuarta iteración — preparación concurrente del navegador y tienda

Run 48121109602 (5568e19): 194 s entre primer runner y gate, siete checks
requeridos y tres workflows adicionales aprobados. Los tres lanes de
navegador recuperaron exactamente sus 11 paquetes descargados, con
igualdad de SHA256 (cache miss, prueba local de recuperación). Todavía
no se ha observado un hit persistente.

El candidato solapa únicamente scripts/bci-chromium-runtime.sh y
scripts/bootstrap.sh, después de preparar el Compose aislado y los
locks npm. El input bootstrap-store es opt-in en los tres lanes
Foundation y sus equivalentes seriales; otros callers conservan el
comportamiento. Cada comando se ejecuta una vez, ambos deben terminar
con éxito y la siguiente etapa exige store-ready=true. No se omite el
bootstrap ni se altera la secuencia de fixtures, el aislamiento de
bases, las versiones o los gates. Se registran tiempos por comando y
tiempo conjunto. Se actualiza el digest del manifiesto sin cambiar
la lista de pasos ni los seis lanes requeridos. Pruebas unitarias
verifican concurrencia y retorno de ambos resultados.

El objetivo de 2–3 min es una hipótesis; comparar tiempos reales y
mantener la ruta secuencial si la contención supera el ahorro. El
store_runtime independiente puede convertirse en la nueva ruta crítica.


## Quinta iteración — consolidación del smoke WP-CLI

Run 48123684134 (443379c): 282 s desde primer runner hasta gate,
7/7 checks obligatorios y tres workflows adicionales verdes. La
preparación paralela terminó correctamente en los tres jobs; el
solapamiento medido fue 18.99 s admin, 17.12 s comercio y 18.52 s
catálogo (suma de duraciones individuales menos duración conjunta,
no un ahorro causal entre runs). El catálogo siguió siendo la ruta
crítica: 273 s de job y 179.58 s de Chromium, con miss de caché;
los logs muestran reintentos de descarga en el mirror us-west-2
mediante la lista de mirrors de APT. No se atribuye estabilidad al
cache hasta observar un hit persistente.

Store runtime terminó en 152 s. El smoke WP-CLI tardó ~9.5 s incluyendo
verificaciones HTTP; se consolidan las cuatro invocaciones de lectura
WP-CLI dentro del mismo contenedor efímero, cada una como un proceso
separado, con sh -eu para detenerse ante cualquier fallo. Se conservan
los checks de core, ambos plugins, tema, todas las comprobaciones HTTP,
la imagen digest-pinned, usuario, mounts y orden de fixtures. Se aplica
la misma modificación a la lane serial; no se reutiliza un contenedor
entre pruebas que modifican estado. El digest del manifiesto se actualiza
sin alterar inventario. Ahorro todavía no medido.

Próximo punto de decisión: validar SHA exacto, integrar para permitir
publicación desde main protegido y medir recuperación persistente.
No es razonable seguir atribuyendo los cambios de latencia al cache
mientras todas las ejecuciones sigan siendo misses.

## Incidencia recurrente — fuente ajena a Chromium

Foundation 48929359867, job browser_product_account 150487542999: HTTP 403 del repositorio Microsoft Ubuntu 24.04 durante apt-get update, aun con los índices Ubuntu accesibles. La instalación de dependencias Playwright es obligatoria. Solo en el runner efímero Noble x64 y con un archivo ubuntu.sources reconocido, root-owned y firmado con el keyring Ubuntu, la configuración temporal de APT limita esa operación a las fuentes Ubuntu. No se elimina el repositorio Microsoft, no se toleran errores de firma ni se omiten dependencias. Layout desconocido conserva la ruta previa; si la instalación falla, el job falla. Se conserva la limpieza EXIT y la validación de caché. El nuevo helper exige cobertura noble, noble-updates y noble-security y rechaza campos desconocidos. Pendiente prueba real del runner y Full CI exacto.
