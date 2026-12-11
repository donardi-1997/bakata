# Publicación observada de Intelligence

Fecha: 2026-12-09. Estado: cableado preparado; **no activado**. `activation=false`.

## Flujo

1. El host genera la vista observada del embudo desde el archivo puente:

       python -m intelligence.bif_observed_view --bridge <bridge.sqlite> --store 1 \
           --directory /var/lib/bakata-observed-funnel-view

   Escribe `observed-funnel.json` (0640) con ranking explicable acotado,
   conteos y digests. Sin IA, sin red y sin escrituras comerciales.

2. El host genera el informe de candidatos comerciales:

       python -m intelligence.recommendation_policy --bridge <bridge.sqlite> --store 1 \
           --inputs <entradas-revisadas.json> --directory /var/lib/bakata-recommendation-view

   Escribe `recommendation-report.json` (0640). Sin entradas revisadas los
   candidatos quedan bloqueados; nunca se rellenan valores.

3. El embudo comercial completo (calidad + screening + política + ranking):

       python -m intelligence.commercial_funnel --bridge <bridge.sqlite> --store 1 \
           --inputs <entradas-revisadas.json> --directory /var/lib/bakata-commercial-funnel-view

   Escribe `commercial-funnel.json` (0640) con candidatos, razones, margen, CPA
   máximo y precio de equilibrio.

4. `compose.observed-funnel.yaml` monta los tres directorios en solo lectura en
   WordPress y habilita `BAKATA_OBSERVED_FUNNEL_AUTO=1`,
   `BAKATA_RECOMMENDATION_VIEW_AUTO=1` y `BAKATA_COMMERCIAL_FUNNEL_AUTO=1`.

5. `ObservedFunnelPublishedView`, `RecommendationPolicyPublishedView` y
   `CommercialFunnelPublishedView` leen los archivos con límites de tamaño y
   antigüedad; `FunnelPanel` muestra las secciones con KPIs y tablas, o el
   estado desconocido si no hay publicación fresca.

## Activación (pendiente de autorización)

El override de Compose solo se aplica explícitamente:

    docker compose -f compose.yaml -f compose.observed-funnel.yaml config --quiet

No se instala ningún timer ni unidad. Los directorios del host deben existir
con permisos privados y pertenecer al publicador. La activación del lector, la
política E y el piloto F siguen sujetos a los criterios GO/NO-GO documentados.

## Límites

Ambas vistas son de solo lectura y no autorizan ventas ni publicaciones. Una
página no certifica cobertura del catálogo. Los flags ausentes dejan las
secciones en estado desconocido, nunca con datos simulados.
