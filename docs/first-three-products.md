# Fichas de publicación: los tres primeros productos

Borrador para que la dueña decida. **No publica nada** y no cambia datos de producción: son valores listos para copiar en WooCommerce cuando haya autorización (AGENTS.md: no publicar productos sin autorización explícita).

Estado leído del admin de producción el 2026-12-23: tres borradores ocultos, sin precio y con stock 0, con los SKU que trajo Dropify.

Leyenda: **[V]** verificado en un archivo (se cita); **[S]** supuesto del modelo de precios, a confirmar con entregas reales.

## Resumen

| | Fuente de agua | Regadera portátil | Cojín térmico USB (solo asiento) |
|---|---|---|---|
| ID WooCommerce / Dropi | 41 / 702729 | 45 / 2084730 | 50 / 2073361 |
| Título | Fuente de agua transparente para mascotas | Regadera portátil recargable | Cojín térmico USB para asiento (sin espaldar) |
| **SKU (se conservan los de Dropify)** | `FUENTE DE AGUA PARA MASCOTAS` | `vlz` | `electro` |
| Categoría hoy → propuesta | Hogar → **Mascotas** | Hogar + Moda → **Hogar** | Hogar → **Hogar** |
| Precio contra entrega [V] | $93.900 | $94.900 | $116.900 |
| Precio pago adelantado [V] | $80.900 | $81.900 | $104.900 |
| Costo producto [V] | $29.499 | $30.000 | $48.000 |
| Stock en Dropi [V] | no figura | 300 | 100 |

Fuentes [V]: precios y costos en `D:\Bakata-Evidence\gpd\contenido-meta-3-productos.md` (secciones 0, 2, 3 y 4); stock en `D:\Bakata-Evidence\gpd\dropi-catalog\*.json`.

## Precios y márgenes: conciliación con el modelo del operador

> **Regla nueva de la dueña (2026-12-25):** 30 % de devoluciones, $20.000 de pauta por pedido y 20 % de ganancia sobre el precio. Con flete de $20.000 (estimado) y sin comisión de Dropi, la skill `bakata-pricing` da: fuente $108.900 contra entrega y $92.900 anticipado; regadera $109.900 y $93.900; cojín $131.900 y $117.900. **Decidido para la fuente:** $99.900 contra entrega y $89.900 anticipado, envío incluido; deja 20 % solo si las devoluciones no pasan del 20 %. Los cálculos de abajo usaban $10.000 de pauta y quedan como historia.

Modelo [S]: 70 % de entregas, devolución $15.000, pauta $10.000 por pedido, margen objetivo 20 %. Precio mínimo = (0,7 × (costo + flete) + 0,3 × devolución + pauta) / (0,7 × 0,8), redondeado hacia arriba a un valor que termina en 900. El flete tiene tres valores en los registros del trabajo y se muestran los tres: $20.000 (decisión del 22 de diciembre, solo en la memoria del proyecto), $17.500 (cálculo posterior) y $12.500 (muestra, en el documento de contenido):

| Producto | Mínimo con flete $20.000 (v1) | Margen del precio documentado | Mínimo con flete $17.500 (v2) | Margen | Con flete de muestra $12.500 | Margen |
|---|---:|---:|---:|---:|---:|---:|
| Fuente ($93.900) | $87.900 | 25,2 % | $84.900 | 27,9 % | $78.900 | 33,2 % |
| Regadera ($94.900) | $88.900 | 25,5 % | $85.900 | 28,1 % | $79.900 | 33,4 % |
| Cojín ($116.900) | $110.900 | 24,1 % | $107.900 | 26,2 % | $101.900 | 30,5 % |

Lectura: **con cualquiera de los tres fletes los precios documentados quedan por encima del mínimo** (margen implícito entre 24 % y 33 %, el objetivo es 20 %). El cojín es el de menor holgura. Utilidad aproximada por pedido pago adelantado, **antes de la comisión de la pasarela y suponiendo que todos se entregan** [S]: fuente $21.400–28.900, regadera $21.900–29.400, cojín $26.900–34.400 según el flete.

## SKU: se conservan los originales de Dropify

No se cambia ningún SKU hasta verificar el contrato de sincronización. Lo que hay:
- La auditoría de Dropify 4.7.3 (`docs/dropify-4.7.3-audit.md`) describe como contrato observado los metadatos `_dropi_product_id`, `_dropi_product`, `_dropi_variation`, `_dropi_token_store` y `_dropi_token` en productos; el SKU no figura como llave. El código de Bakatá usa `_bakata_dropi_source_id` y `_bakata_dropi_store_id` (`infra/commerce-proxy/mu-plugins/bakata-dropi-draft-media.php:15-16`).
- Eso **no prueba** que Dropify no use el SKU en producción (la versión instalada está parcheada; `scripts/harden-dropify.py`). Verificación de solo lectura propuesta antes de cualquier cambio, en el servidor: buscar en el código del plugin instalado las referencias a `sku` y a `_dropi_product_id`, y revisar el pedido de prueba de una importación para ver con qué llave se resuelve.
- El SKU de la fuente es una frase en mayúsculas y los otros dos son crípticos; si la verificación lo permite, se propone `BK-FUENTE-702729`, `BK-REGADERA-2084730` y `BK-COJIN-2073361`. Hasta entonces no se tocan.

## Inventario: se mantiene la sincronización

- No se escribe stock a mano en los tres borradores. Hoy muestran stock 0 y «NO SYNC».
- Hallazgo importante [V]: en el Dropify 4.7.3 auditado el **cron de inventario está deshabilitado** (`docs/dropify-4.7.3-audit.md`, `clasess/Dropi.php:159-161`) y la auditoría pide «no asumir stock fresco; validar alternativa autorizada». Por eso «mantener la sincronización» solo es una afirmación verdadera si se confirma en el servidor cómo se actualiza hoy el stock (opción del plugin, planificador o alternativa de Bakatá). El mu-plugin `bakata-dropi-observations.php` registra observaciones de stock de borradores (`docs/dropify-draft-stock-observation.md`).
- Antes de publicar: confirmar que el stock del producto cambia cuando cambia en Dropi (prueba con un producto de bajo riesgo en un entorno descartable) y definir qué ve el cliente cuando Dropi reporta 0.

## Cojín: solo asiento, sin espaldar

El producto es un cojín para el **asiento**; no cubre el respaldo. El título, el slide del home, el texto alternativo de la imagen y la descripción lo dicen explícitamente. Medidas de la ficha: 44 × 38,5 cm. Las imágenes generadas muestran un cojín sobre el asiento (verificar contra la muestra).

## Categorías

Existen Hogar, Mascotas, Moda y Uncategorized. La regadera no es «Moda». Si se quiere un menú más fino se pueden crear **Exteriores** y **Carro y viaje**; con tres productos conviene empezar con Mascotas y Hogar. El home arma su tira de categorías con las que tengan productos.

## Textos (solo con lo que dice la ficha del proveedor)

**Fuente de agua transparente para mascotas** — Corta: Fuente automática transparente para gatos y perros pequeños, con el nivel del agua a la vista. Se alimenta con adaptador de 5 V / 1 A o con un power bank. Larga: diseño redondo, materiales PP y PC de grado alimenticio, nivel del agua visible. **No trae enchufe de pared.**

**Regadera portátil recargable** — Corta: Ducha portátil eléctrica y recargable, con bomba, ducha de mano tipo lluvia, manguera y accesorios. Para camping y exteriores. Larga: incluye bomba, ducha, manguera y accesorios; material PVC resistente; funciona con agua de un balde o recipiente. La ficha no menciona calentamiento: no prometer agua caliente.

**Cojín térmico USB para asiento (sin espaldar)** — Corta: Almohadilla térmica eléctrica para el asiento, con 5 niveles de calentamiento y alimentación USB. Larga: cable de unos 150 cm, 44 × 38,5 cm, fondo antideslizante, uso universal, color negro. Incluye el cojín y el cable de carga. **No incluye espaldar.**

## Lo que NO se debe decir hasta medirlo

- **Fuente:** «silenciosa», capacidad en litros, el argumento del «agua que fluye con iones de oxígeno», beneficios de salud o renales.
- **Regadera:** agua caliente, horas de batería, apta para niños, higiene médica.
- **Cojín:** temperaturas en grados, apagado automático o seguridad, alivio de dolores.

## Pruebas obligatorias con la muestra antes de publicar

- **Fuente:** ruido real, capacidad real, si trae filtro y cómo se cambia, duración de la bomba encendida, funcionamiento con cargador común de 5 V / 1 A.
- **Regadera:** tiempo de carga y de uso por carga, caudal, funcionamiento con agua fría, si el cable de carga viene incluido.
- **Cojín:** potencia y temperatura al tacto en cada nivel (sin prometer grados), si funciona con el puerto del carro o necesita cargador (cuántos amperios), si trae apagado automático.

## Imágenes comerciales

Los slides del home usan renders de IA como escena. **No son la foto del producto**: la regadera se muestra con manguera de metal corrugado y la ficha dice PVC; el cojín muestra un solo botón y la ficha habla de 5 niveles; la fuente muestra marcas MAX/MIN que la ficha no confirma, y lleva la marca NPET. Para la ficha del producto y los anuncios: fotos propias, o del proveedor solo con permiso escrito.

Medidas, variantes por tamaño de pantalla y comando de preparación: `docs/homepage-hero.md`. Los tres productos tienen imagen para los cuatro tamaños.

## Preguntas legales sin verificar (confirmar, no asumir)

- ¿Un cojín eléctrico USB vendido en Colombia necesita certificación de conformidad (reglamentos técnicos de la SIC / RETIE u otro)? ¿Qué pide el proveedor?
- ¿Garantía y devolución del proveedor para cada producto? Pedirlas **por escrito**.
- ¿El proveedor autoriza por escrito el uso de sus fotos?
- ¿Alguna restricción para vender la fuente como producto de mascotas?

## Decisiones que solo puede tomar la dueña

1. Precios finales (contra entrega y pago adelantado) y si se muestran los dos.
2. Cuándo verificar el contrato de SKU y, si da luz verde, si se renombran.
3. Categorías definitivas y si se crean Exteriores y Carro y viaje.
4. Cómo se mantiene el stock fresco dado que el cron de inventario de Dropify está deshabilitado.
5. Cuándo hacer la prueba con muestras y cuándo publicar (autorización explícita).
6. Si se reemplazan los renders del home por fotos reales antes de abrir la tienda.
