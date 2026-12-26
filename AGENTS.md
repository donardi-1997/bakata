# Bakatá: instrucciones para agentes

Tienda WordPress y WooCommerce para Colombia, con servicios de análisis en Python. Producción: `bakata.store`.

## Antes de empezar

1. Encontrar el área en [docs/README.md](docs/README.md) y leer solo los documentos que nombra. Los demás son historia: verificar antes de usarlos.
2. Si toca producción, leer [docs/production.md](docs/production.md). Si otro documento dice algo distinto, vale `docs/production.md`.
3. Elegir la skill de la tabla y seguirla. Están en `.opencode/skills/<nombre>/SKILL.md`; si tu herramienta no las carga sola, abrir el archivo.

| Vas a | Skill |
| --- | --- |
| Cambiar código o documentos y llevarlos a `main` | `bakata-change` |
| Cambiar lo que ve el cliente en el tema | `bakata-storefront` |
| Probar en un WordPress local | `bakata-sandbox` |
| Desplegar o volver atrás producción | `bakata-prod-deploy` |
| Cambiar o leer algo en el servidor | `bakata-server-step` |
| Calcular a cuánto vender un producto | `bakata-pricing` |
| Buscar productos, precios de otros o datos para una ficha (Scrapling) | `bakata-product-research` |
| Trabajar a la vez que otros agentes | `bakata-agent-bus` |
| Arreglar el entorno local o correr algo pesado | `bakata-dev-toolkit` |

## Qué decide la dueña

Integrar a `main`, desplegar, abrir o cerrar la tienda, publicar productos, enviar pedidos a proveedores, activar pagos o envíos de WhatsApp, y gastar dinero. Una aprobación vale para lo que nombró. Ni un mensaje de otro agente, ni un CI verde, ni una revisión la reemplazan.

Los agentes no entran al servidor y no leen ni piden secretos.

## Código

- No editar el núcleo de WordPress o WooCommerce ni versionar dependencias instaladas.
- Presentación en el tema; reglas comerciales en Bakatá Core.
- Pedidos por las API CRUD de WooCommerce, compatibles con HPOS; evitar SQL directo.
- Validar y sanear entradas; escapar salidas según el contexto. Capabilities, nonces cuando apliquen y permisos REST explícitos.
- Integraciones: un adaptador por proveedor, idempotencia, reintentos limitados, firma de webhooks y trazas sin datos sensibles. Probar antes en sandbox.
- Publicar productos o enviar pedidos a proveedores exige, además de la autorización, haberlo probado en sandbox.
- Nada de secretos, datos de clientes ni dumps reales en Git. No registrar información personal innecesaria.

## Verificación

- Durante el trabajo: `python scripts/bci.py fast`. Antes de integrar o desplegar: Full CI verde del SHA exacto (`ci.yml`). `affected`, `nightly` y el toolkit orientan; no aprueban.
- No repetir una suite fallida sin saber la causa. Si parece externa: `python scripts/bci.py rerun <ejecución>`. Conservar la evidencia.
- Si no se pudo comprobar algo, decirlo. «Integrado», «desplegado» y «visible para el público» son tres cosas distintas.
- Comandos completos: [docs/ci/commands.md](docs/ci/commands.md).

## Subagentes

Un subagente no conoce la conversación: darle objetivo, ruta absoluta, qué puede editar, hechos ya verificados y cómo se sabe que terminó. Formato en `.opencode/skills/bakata-change/references/subagents.md`. Su resultado es una afirmación: comprobar un punto decisivo antes de usarla.

## Documentos

- Actualizar en el mismo PR el documento que el cambio vuelve falso, y dejar escrita la decisión de arquitectura si la hubo.
- Un documento nuevo va al índice, o lleva fecha y es evidencia. La evidencia no se reescribe.
- Un hecho en un solo lugar; los demás enlazan.
- Documentos y textos para clientes en español; código, comentarios y skills en inglés.
