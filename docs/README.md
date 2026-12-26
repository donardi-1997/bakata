# Índice de documentos vigentes

Una fila por área: leer solo lo que nombra. **Todo documento que no está aquí es historia o evidencia**: sirve para saber por qué se hizo algo, no cómo está hoy. Verificar en el código o en [production.md](production.md) antes de usarlo.

«Sin confirmar» quiere decir que es lo más nuevo que hay, pero nadie comprobó que siga siendo cierto.

## Tienda

| Área | Leer |
| --- | --- |
| Home y carrusel | [homepage-hero.md](homepage-hero.md), [home-catalog.md](home-catalog.md) |
| Diseño: colores, tipografía, componentes | [design-system.md](design-system.md) |
| Pruebas de navegador del home | [homepage-qa.md](homepage-qa.md) |
| Catálogo y ficha de producto | [shop-catalog.md](shop-catalog.md), [product-detail.md](product-detail.md) |
| Los tres primeros productos: datos, precios, fotos | [first-three-products.md](first-three-products.md) |
| Carrito y pago | [cart-experience.md](cart-experience.md), [checkout-colombia.md](checkout-colombia.md), [open-sales.md](open-sales.md) |
| Dos precios según el medio de pago | [payment-prices.md](payment-prices.md) |
| Mercado Pago en pruebas | [mercado-pago-checkout-pro-sandbox-2026-12-10.md](mercado-pago-checkout-pro-sandbox-2026-12-10.md), `infra/mp-sandbox/README.md` |
| Envíos (sin confirmar) | [bakata-shipping-first-sale.md](bakata-shipping-first-sale.md) |
| Cuenta del cliente | [customer-account.md](customer-account.md) |
| Analítica y consentimiento | [baa-progress.md](baa-progress.md) |
| Textos legales, borrador sin publicar | [legal-drafts-colombia.md](legal-drafts-colombia.md) |
| Qué falta para vender | [home-go-live-checklist.md](home-go-live-checklist.md) |

## Proveedores y mensajes

| Área | Leer |
| --- | --- |
| Dropify: importar borradores | [dropify-local-draft-c1.md](dropify-local-draft-c1.md) |
| Dropify: qué se auditó del plugin | [dropify-source-hardening.md](dropify-source-hardening.md), [dropify-4.7.3-audit.md](dropify-4.7.3-audit.md) |
| Imágenes privadas de Dropi en el admin | [mvp-private-dropi-media.md](mvp-private-dropi-media.md) |
| Proxy comercial | `services/commerce-proxy/README.md`, [commerce-c1-prod-http-parity-2026-12-11.md](commerce-c1-prod-http-parity-2026-12-11.md), [shop-egress-analysis.md](shop-egress-analysis.md) (Mercado Pago, 2026-12-26) |
| WhatsApp: qué falta para enviar | [bcs-go-no-go.md](bcs-go-no-go.md), [bcs-meta-sandbox.md](bcs-meta-sandbox.md) |
| WhatsApp: operación e incidentes | [bcs-operations-runbook.md](bcs-operations-runbook.md) |

## Producción y entrega

| Área | Leer |
| --- | --- |
| Qué hay en producción y qué está abierto | [production.md](production.md) |
| Desplegar, volver atrás | skill `bakata-prod-deploy`, [ssh-deploy-procedure.md](ssh-deploy-procedure.md) |
| Servicios del servidor, respaldo diario, salud | `infra/prod4gb/README.md` |
| CI: comandos y estructura | [ci/commands.md](ci/commands.md), [ci/foundation-topology-contract.md](ci/foundation-topology-contract.md) |
| Destinos de release y nombres de AWS | [bakata-release-target-registry.md](bakata-release-target-registry.md) |

## Inteligencia y negocio

| Área | Leer |
| --- | --- |
| Método para elegir productos | [INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md](../INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md) |
| Evaluación económica y costos | [intelligence-economic-evaluation-procedure.md](intelligence-economic-evaluation-procedure.md), [intelligence-cost-setup-guide.md](intelligence-cost-setup-guide.md) |
| Pantallas del admin de Inteligencia | [intelligence-workspace-architecture.md](intelligence-workspace-architecture.md) |
| Centro comercial y sus acciones | [commercial-center.md](commercial-center.md), [commercial-action.md](commercial-action.md) |
| Marketing (no habilitado en producción) | [marketing-portfolio-readiness-2026-12-16.md](marketing-portfolio-readiness-2026-12-16.md), [marketing-center.md](marketing-center.md) |
| Centro operativo (sin confirmar) | [operational-center.md](operational-center.md), [operational-publication.md](operational-publication.md) |
| BIF, investigación observada (sin confirmar) | [bif-observed-pilot-acceptance.md](bif-observed-pilot-acceptance.md) |
| BBA, agente en AWS (sin confirmar) | [bba-architecture.md](bba-architecture.md), [bba-qa-runbook.md](bba-qa-runbook.md) |

## Control y agentes

| Área | Leer |
| --- | --- |
| Operación de Control y colas de cambio | [control-operations-runbook.md](control-operations-runbook.md) |
| Portal de Control (sin confirmar) | [bakata-control-portal.md](bakata-control-portal.md) |
| Host agent y despliegue por pull: aplazado, sin uso | [ssm-exit-cutover-plan.md](ssm-exit-cutover-plan.md), [broker-unit-and-a12-window.md](broker-unit-and-a12-window.md) |
| Coordinación entre agentes | skill `bakata-agent-bus`, [agent-bus.md](agent-bus.md), [agent-supervisor.md](agent-supervisor.md) |
| Entorno local y sandboxes | [developer-toolkit.md](developer-toolkit.md) |
| Decisiones de base (sin confirmar) | [architecture.md](architecture.md) |

## Mantenerlo

- Un documento nuevo que siga vigente se agrega aquí en el mismo PR. Uno que registra algo que pasó lleva la fecha en el nombre y no se agrega.
- Cuando un documento deja de valer, sale del índice y lleva arriba `> **Histórico.**` con el enlace al que lo reemplaza.
- Máximo tres documentos por fila. Si hacen falta más, sobra alguno.
- `scripts/test_bci_agent_guides.py` falla si un enlace o una ruta de aquí deja de existir.
