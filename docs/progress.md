# Registro de avance local

## 2026-11-30

### Completado

- Compose exige imágenes versionadas y una versión explícita de WooCommerce.
- Añadida guía de instalación y verificación local.
- Añadido sembrador idempotente de cinco productos ficticios con CRUD de WooCommerce.
- Añadidas configuración local de checkout y prueba idempotente de pedido con CRUD de WooCommerce.
- Añadidas pruebas runtime automatizadas para Bakatá Core y conectadas al workflow CI.
- Mejorada la página inicial con propuesta de valor, selección de productos y contenido responsive.
- Añadidos estilos de foco visible, enlaces accesibles y reducción de movimiento.
- Validado el JSON de atributos de bloques de las plantillas.
- `git diff --check` sin errores.

### Bloqueos de ejecución resueltos

- Históricamente Docker Compose, PHP, Bash y WSL no estaban disponibles.
- Se instalaron WSL2 y Docker Desktop; el daemon está operativo.
- El primer intento de `bash scripts/bootstrap.sh` falló porque solo estaba disponible la distribución interna `docker-desktop`.
- Ubuntu ya está instalada, Bash funciona con `wsl -d Ubuntu` y Docker Desktop está integrado con Ubuntu.
- Estado actualizado: Docker Desktop está operativo y `docker compose config --quiet` pasó.
- Se levantaron `db` y `wordpress` con healthchecks correctos; se verificó WordPress instalado, WooCommerce activo y tema/plugin Bakatá activos.
- Se ejecutaron configuración local, catálogo ficticio de cinco productos, pedido pendiente y verificación CRUD; el pedido creado fue `#15` por `34900 COP`.
- Smoke HTTP: inicio y carrito devuelven `200`; checkout vacío redirige correctamente a carrito y checkout con producto devuelve `200`.
- PHP lint en `php:8.3-cli`: sin errores en los archivos PHP del repositorio.
- Bash lint en `bash:5.2`: correcto después de normalizar los scripts a LF.
- Añadido `.gitattributes` para conservar finales LF en scripts y archivos de configuración multiplataforma.
- Lighthouse posterior: accesibilidad `0.96`, buenas prácticas `1.00`, SEO `1.00`; se añadió meta descripción y se corrigió el color de la etiqueta de portada.
- Lighthouse mantiene una advertencia de estructura de lista en el markup generado por el listado de productos WooCommerce; no se modifica el núcleo del plugin.
- La página de checkout con el producto `BAK-DEMO-001` en sesión expone el bloque de checkout, moneda COP y el método `bacs` de prueba; no se envió ningún pedido desde el checkout web.
- Validación final después de ejecutar literalmente `scripts/bootstrap.sh` desde Ubuntu: instalación conservada, verificación CRUD correcta, inicio `200` y checkout con producto `200`.
- Suite CI equivalente local pasada: PHP lint, Bash lint, JSON, Python compile, Compose config, activación de servicios, prueba runtime de Bakatá Core y smoke HTTP.
- Revisión visual en navegador: checkout renderiza producto, total COP, país Colombia, campos de facturación, transferencia de prueba y botón `Place Order`; no se envió el formulario para evitar crear pedidos adicionales.
- Prueba manual completada en navegador con datos ficticios: pantalla `Order Confirmation`, método de transferencia de prueba y pedido local `#18` en estado `on-hold`; no hubo pago real.
- Workflow CI remoto `Foundation checks`, run `#742` para `6c67d41`: completado con conclusión `success`.
- Panel de administración validado visualmente: inicio de sesión local correcto, Dashboard visible, menús WooCommerce/Products/Plugins presentes y consola del navegador sin errores.
- Auditoría frontend posterior: inicio, tienda, ficha de producto, carrito y checkout se revisaron en navegador; todos cargan sin errores de consola, los textos de WooCommerce están en español, los precios muestran `COP`, el placeholder SVG de marca se ve en el catálogo y el checkout conserva la transferencia ficticia.
- Aplicado `C:\Users\MSI\Downloads\DESIGN.md` como referencia visual: canvas gris frío, superficies blancas, tarjetas de 28px con sombra suave, controles pill, tipografía compacta de sistema como sustituto de GT Standard, acento violeta `#5433eb`, tokens de espaciado/radio y logotipo Bakatá oficial en todas las cabeceras, incluido checkout.
- Home adaptado al video de referencia `f75a7135-78a7-41da-a0ac-c5f94c49d3a9.mp4`: navegación lateral, tarjetas flotantes, marca centrada, buscador pill, chips de categorías, mosaico de descubrimiento y selección dinámica de cinco productos.
- Auditoría final del home: se añadió un único `h1` descriptivo, se confirmaron cero imágenes rotas, cero errores de consola, cero solicitudes HTTP fallidas y todos los enlaces principales responden `200`.

### Próximos comandos cuando estén disponibles

```sh
cp .env.example .env
bash scripts/bootstrap.sh
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/configure-demo-store.php
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/seed-demo-catalog.php
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/smoke-demo-order.php
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/verify-demo-store.php
docker compose run --rm -T cli wp plugin list
docker compose run --rm -T cli wp theme list
```

La validación funcional local está completada para el alcance de demostración. El workflow remoto y la compra simulada ya tienen evidencia en las líneas anteriores.

La ejecución literal del bootstrap ya está completada desde Ubuntu.

## Acción requerida en Windows

En PowerShell como administrador, instalar WSL y reiniciar si Windows lo solicita:

```powershell
wsl --install
```

Después instalar Docker Desktop con integración WSL2 habilitada. En una terminal nueva, verificar:

```powershell
wsl --status
docker --version
docker compose version
```
