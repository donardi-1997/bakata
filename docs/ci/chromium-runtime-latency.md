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

La caché de paquetes APT y la preparación paralela quedan para un
bloque posterior. No introducir .deb restaurados de una caché no
verificada ni modificar los límites de confianza del runner.
