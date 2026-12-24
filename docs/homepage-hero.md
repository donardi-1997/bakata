# Homepage · hero Bakatá

El hero es un carrusel de tres diapositivas curadas (dirección «Mascotas primero», artboard `design/home-bakata/01-mascotas-primero.html`). El copy y los CTA se renderizan como HTML real; el shortcode `bakata_hero` se registra en `inc/store-hero.php`.

- **Contrato SEO/CI:** un único `h1` visible («Pequeños cambios. Grandes días.») sobre el carrusel; los títulos de diapositiva son `h2`. La diapositiva 1 lleva el CTA `bk-button bk-hero__cta` y la única imagen `eager`/`fetchpriority=high`; las demás son `lazy`.
- **Imágenes:** `assets/images/home/hero-fuente.svg`, `hero-regadera.svg`, `hero-cojin.svg` son marcadores genéricos que se reemplazan por las imágenes reales del producto (mismo nombre o ajustando el arreglo `$slides`). `hero-editorial.webp` ya no se usa en el home; se conserva porque `scripts/product-fixtures-ci.php` y CI la usan como fuente de galería.
- **Destinos:** cada CTA enlaza al producto publicado con el slug indicado (`fuente-de-agua-para-mascotas`, `regadera-portatil-recargable`, `cojin-para-asiento-con-calefaccion`; son los slugs que WordPress genera al publicar los títulos actuales de Dropify; si se edita un título antes de publicar, ajustar el arreglo `$slides` o usar el filtro `bakata_home_hero_slides`) y, si no existe o no está publicado, a la tienda. El tema no codifica productos ni precios.
- **Sin JavaScript** la pista es un contenedor `scroll-snap` navegable con teclado y táctil. `assets/js/home-hero.js` añade puntos, anterior/siguiente, pausa/reanudar y autoplay de 6 s; el autoplay se detiene con hover, foco, pestaña oculta o pausa del usuario, y no existe con `prefers-reduced-motion`. Las diapositivas fuera de vista quedan `inert`.
- Se retiró el buscador del hero: el buscador del header (`bk-header-search`) es el único punto de búsqueda de productos.

CI comprueba la sección, el CTA y `assets/images/home/hero-` en la salida de WordPress. Revisar en navegador anchos 320/375/768/1024/1440, contraste efectivo, foco visible y reducción de movimiento.
