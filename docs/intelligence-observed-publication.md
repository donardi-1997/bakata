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

3. `compose.observed-funnel.yaml` monta ambos directorios en solo lectura en
   WordPress y habilita los flags `BAKATA_OBSERVED_FUNNEL_AUTO=1` y
   `BAKATA_RECOMMENDATION_VIEW_AUTO=1`.

4. `ObservedFunnelPublishedView` y `RecommendationPolicyPublishedView` leen los
   archivos con límites de tamaño y antigüedad; `FunnelPanel` muestra las
   secciones con KPIs y tablas, o el estado desconocido si no hay publicación
   fresca.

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
