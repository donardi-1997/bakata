# Desarrollo local

## Alcance

Este entorno sirve únicamente para construir y probar Bakatá sin AWS, proveedores reales ni pagos reales. No debe apuntar a un dominio público ni reutilizar credenciales locales.

## Requisitos

- Docker Desktop con Docker Compose v2.
- Git.
- Bash; en Windows, usar WSL2.
- PHP no es necesario para levantar la tienda, pero se recomienda para ejecutar `php -l` fuera de Docker.

## Instalación limpia

Desde la raíz del repositorio:

```sh
cp .env.example .env
# Cambiar las contraseñas y el correo de administración en .env.
bash scripts/bootstrap.sh
```

La tienda estará en `http://localhost:8080` y el panel en `http://localhost:8080/wp-admin/`.

Para comprobar la instalación:

```sh
docker compose ps
docker compose run --rm -T cli wp core is-installed
docker compose run --rm -T cli wp plugin is-active woocommerce
docker compose run --rm -T cli wp plugin is-active bakata-core
docker compose run --rm -T cli wp theme is-active bakata
docker compose run --rm -T cli wp eval-file /opt/bakata/tests/test-bakata-core.php --url=http://localhost:8080
```

Para destruir los datos locales y repetir desde cero:

```sh
docker compose down -v
bash scripts/bootstrap.sh
```

## Versiones

Las imágenes y `WC_VERSION` se declaran explícitamente en `.env`. Si se cambia una versión, registrar el motivo y verificar WordPress, WooCommerce, el tema y Bakatá Core en una instalación limpia.

## Siguiente validación manual

Antes de avanzar al catálogo, comprobar:

1. La página principal carga sin errores.
2. `/wp-admin/` permite iniciar sesión.
3. WooCommerce aparece activo.
4. El tema Bakatá está activo.
5. No existen credenciales ni datos de prueba fuera de `.env` y los volúmenes Docker.

## Catálogo ficticio

Después del bootstrap, se puede cargar un catálogo local de cinco productos ficticios:

```sh
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/seed-demo-catalog.php
```

El script es idempotente por SKU, usa las APIs CRUD de WooCommerce y configura precios en COP e inventario manual. Solo debe ejecutarse en el entorno local.

## Checkout y pedido simulado

Configurar valores locales y el método de transferencia ficticio:

```sh
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/configure-demo-store.php
```

Crear un pedido de prueba pendiente, sin pago ni despacho real:

```sh
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/smoke-demo-order.php
docker compose run --rm -T cli wp eval-file /opt/bakata/scripts/verify-demo-store.php
```

El pedido usa datos `example.test`, es idempotente y se crea mediante `wc_create_order()` y objetos CRUD compatibles con HPOS.
