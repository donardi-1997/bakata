# Homepage · hero Bakatá

El hero es un carrusel de tres diapositivas curadas (dirección «Mascotas primero», artboard `design/home-bakata/01-mascotas-primero.html`). El copy y los CTA se renderizan como HTML real; el shortcode `bakata_hero` se registra en `inc/store-hero.php`.

- **Contrato SEO/CI:** un único `h1` visible («Pequeños cambios. Grandes días.») sobre el carrusel; los títulos de diapositiva son `h2`. La diapositiva 1 lleva el CTA `bk-button bk-hero__cta` y la única imagen `eager`/`fetchpriority=high`; las demás son `lazy`.
- **Imágenes:** cada slide usa sus escenas `hero-*.webp`. Los dibujos `hero-fuente.svg`, `hero-regadera.svg` y `hero-cojin.svg` solo aparecen si falta una escena (y el de la fuente, en la tarjeta editorial). `hero-editorial.webp` ya no se usa en el home; se conserva porque `scripts/product-fixtures-ci.php` y CI la usan como fuente de galería.
- **Escenas adaptativas:** cada diapositiva declara en `$slides` su `layout` (`full` o `right`). El tema usa las variantes que encuentra en disco, llamadas `hero-{producto}-{variante}.webp`: basta con agregar el archivo. Sin ninguna, el slide vuelve al recorte SVG.

  | Variante | Viewport | Marco | Archivo |
  |---|---|---|---|
  | `desktop` | ≥ 1200 px | 1104 × 622 | 1600 × 901 |
  | `laptop` | 901–1199 px | 860 × 586 | 1290 × 879 |
  | `tablet` | 601–900 px | 645 × 757 | 968 × 1136 |
  | `mobile` | ≤ 600 px | 326 × 902 | 652 × 1804 |
  | `portrait` | mitad derecha del layout `right` (≥ 901 px) | 58 % del ancho | 900 × 1125 |

  `full` pone la escena a todo el marco (fuente y regadera). `right` usa la vertical a la derecha en pantallas anchas, cuando el producto ocupa casi todo el ancho de la horizontal y el texto lo taparía (cojín). Las proporciones son mínimas: con texto más largo o ampliado al 200 % el marco crece, y el script reserva el alto real de los controles.
- **Preparar imágenes nuevas:** `python scripts/prepare-home-hero-image.py --slot regadera --variant desktop=a.png --variant laptop=b.png --variant tablet=c.png --variant mobile=d.png`. Para el cojín (`right`) las variantes son `portrait`, `tablet` y `mobile`. Ajusta medida y peso, respeta la rotación de las fotos de celular y avisa si el recorte supera el 3 %. `--anchor 1` conserva la parte de abajo; `0`, la de arriba. La primera diapositiva respeta el tope de 128 KB que mide CI; las demás cargan en diferido y admiten hasta 1,75 veces más.
- **Destinos:** cada CTA enlaza al producto con el slug indicado (`fuente-de-agua-para-mascotas`, `regadera-portatil-recargable`, `cojin-para-asiento-con-calefaccion`; son los slugs que WordPress genera al publicar los títulos actuales de Dropify; si se edita un título antes de publicar, ajustar el arreglo `$slides` o usar el filtro `bakata_home_hero_slides`) solo si una visita puede abrirlo: publicado, visible en el catálogo y sin contraseña, la misma regla de los carruseles (`bakata_is_home_product`). Si no, enlaza a la tienda. El tema no codifica productos ni precios.
- **Sin JavaScript** la pista es un contenedor `scroll-snap` navegable con teclado y táctil. `assets/js/home-hero.js` añade puntos, anterior/siguiente, pausa/reanudar y autoplay de 6 s; el autoplay se detiene con hover, foco, pestaña oculta o pausa del usuario, y no existe, ni tampoco el botón de pausa, con `prefers-reduced-motion`; si la preferencia cambia con la página abierta, el carrusel la sigue. Las diapositivas fuera de vista quedan `inert`.
- Se retiró el buscador del hero: el buscador del header (`bk-header-search`) es el único punto de búsqueda de productos.

CI comprueba la sección, el CTA y `assets/images/home/hero-` en la salida de WordPress. Revisar en navegador anchos 320/375/768/1024/1440, contraste efectivo, foco visible y reducción de movimiento.
