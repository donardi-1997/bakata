/*
 * Product image viewer. Progressive enhancement of the gallery WooCommerce renders:
 * without this script every picture is already in the page. The script adds the
 * stage, previous/next, counter, thumbnails, swipe, arrow keys and a full-screen
 * dialog with zoom. Controls that do not apply (one picture) are never created.
 */
(function () {
  'use strict';

  var LABELS = {
    group: 'Fotos del producto',
    prev: 'Foto anterior',
    next: 'Foto siguiente',
    zoom: 'Acercar',
    close: 'Cerrar',
    dialog: 'Fotos ampliadas',
    zoomed: 'Foto ampliada',
    hint: 'Ampliar',
    open: 'Ampliar foto'
  };
  var SWIPE_MIN = 40;

  function create(tag, className, attrs) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    Object.keys(attrs || {}).forEach(function (name) { node.setAttribute(name, attrs[name]); });
    return node;
  }

  function button(className, label, text) {
    var node = create('button', className, { type: 'button', 'aria-label': label });
    node.textContent = text;
    return node;
  }

  function counterText(index, total) { return (index + 1) + ' de ' + total; }

  function init(root) {
    if (root.hasAttribute('data-bk-ready')) { return; }
    var track = root.querySelector('.woocommerce-product-gallery__wrapper');
    var slides = Array.prototype.filter.call(
      root.querySelectorAll('.woocommerce-product-gallery__image'),
      function (slide) { return slide.querySelector('img'); }
    );
    if (!track || !slides.length) { return; }

    var total = slides.length;
    var many = total > 1;
    var current = 0;
    var canDialog = typeof HTMLDialogElement === 'function';
    var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

    function image(i) { return slides[i].querySelector('img'); }
    function link(i) { return slides[i].querySelector('a'); }
    function altOf(i) { return image(i).getAttribute('alt') || ''; }
    function largeOf(i) {
      var img = image(i);
      var anchor = link(i);
      return img.getAttribute('data-large_image') || (anchor && anchor.getAttribute('href')) || img.currentSrc || img.src;
    }
    // WooCommerce crops its thumbnails to a square: a tall or wide picture uses the whole one.
    function thumbOf(i) {
      var img = image(i);
      var square = img.getAttribute('data-large_image_width') === img.getAttribute('data-large_image_height');
      return (square && slides[i].getAttribute('data-thumb')) || img.getAttribute('src');
    }

    // Stage: the native track moves inside a square, positioned frame.
    var stage = create('div', 'bk-gallery__stage');
    track.parentNode.insertBefore(stage, track);
    stage.appendChild(track);
    root.setAttribute('role', 'group');
    root.setAttribute('aria-label', LABELS.group);

    var prev, next, count, strip, thumbs = [];
    if (many) {
      prev = button('bk-gallery__arrow bk-gallery__arrow--prev', LABELS.prev, '\u2039');
      next = button('bk-gallery__arrow bk-gallery__arrow--next', LABELS.next, '\u203A');
      count = create('span', 'bk-gallery__count', { 'aria-live': 'polite', 'aria-atomic': 'true' });
      stage.appendChild(prev);
      stage.appendChild(next);
      stage.appendChild(count);
      strip = create('div', 'bk-gallery__thumbs');
      slides.forEach(function (slide, i) {
        var thumb = create('button', '', { type: 'button' });
        var img = create('img', '', { alt: '', width: '68', height: '68', decoding: 'async' });
        thumb.appendChild(img);
        thumb.addEventListener('click', function () { go(i); });
        thumbs.push(thumb);
        strip.appendChild(thumb);
      });
      root.appendChild(strip);
    }
    if (canDialog) {
      stage.appendChild(create('span', 'bk-gallery__hint', { 'aria-hidden': 'true' })).textContent = LABELS.hint;
    }

    // Dialog: full-screen viewer with zoom.
    var dialog, view, big, dialogCount, zoom, dialogPrev, dialogNext, zoomed = false;
    if (canDialog) {
      dialog = create('dialog', 'bk-viewer', { 'aria-label': LABELS.dialog });
      var bar = create('div', 'bk-viewer__bar');
      if (many) { dialogCount = create('span', 'bk-viewer__count', { 'aria-live': 'polite', 'aria-atomic': 'true' }); bar.appendChild(dialogCount); }
      var closeButton = button('bk-viewer__close', LABELS.close, LABELS.close + ' \u2715');
      closeButton.setAttribute('aria-label', LABELS.close);
      bar.appendChild(closeButton);
      view = create('div', 'bk-viewer__view', { role: 'group', 'aria-label': LABELS.zoomed, tabindex: '0' });
      big = create('img', '', { alt: '' });
      view.appendChild(big);
      var actions = create('div', 'bk-viewer__actions');
      zoom = create('button', 'bk-viewer__zoom', { type: 'button', 'aria-pressed': 'false' });
      zoom.textContent = LABELS.zoom;
      if (many) {
        dialogPrev = button('bk-viewer__arrow', LABELS.prev, '\u2039');
        dialogNext = button('bk-viewer__arrow', LABELS.next, '\u203A');
        actions.appendChild(dialogPrev);
      }
      actions.appendChild(zoom);
      if (many) { actions.appendChild(dialogNext); }
      dialog.appendChild(bar);
      dialog.appendChild(view);
      dialog.appendChild(actions);
      root.appendChild(dialog);

      closeButton.addEventListener('click', function () { dialog.close(); });
      zoom.addEventListener('click', function () { setZoom(!zoomed); });
      big.addEventListener('click', function () { setZoom(!zoomed); });
      if (many) {
        dialogPrev.addEventListener('click', function () { go(current - 1); });
        dialogNext.addEventListener('click', function () { go(current + 1); });
      }
      dialog.addEventListener('keydown', function (event) {
        if (many && event.key === 'ArrowRight') { event.preventDefault(); go(current + 1); }
        if (many && event.key === 'ArrowLeft') { event.preventDefault(); go(current - 1); }
      });
      // Escape, the close button and any other way of closing land here.
      dialog.addEventListener('close', function () {
        setZoom(false);
        var anchor = link(current);
        if (anchor) { anchor.focus(); }
      });
    }

    function setZoom(on) {
      zoomed = on;
      view.classList.toggle('is-zoomed', on);
      zoom.setAttribute('aria-pressed', on ? 'true' : 'false');
      if (on) {
        window.requestAnimationFrame(function () {
          view.scrollLeft = (view.scrollWidth - view.clientWidth) / 2;
          view.scrollTop = (view.scrollHeight - view.clientHeight) / 2;
        });
      }
    }

    function sync() {
      slides.forEach(function (slide, i) { slide.hidden = i !== current; });
      slides.forEach(function (slide, i) {
        var anchor = link(i);
        if (anchor && canDialog) {
          anchor.setAttribute('aria-haspopup', 'dialog');
          anchor.setAttribute('aria-label', LABELS.open + (altOf(i) ? ': ' + altOf(i) : ''));
        }
      });
      if (many) {
        count.textContent = counterText(current, total);
        thumbs.forEach(function (thumb, i) {
          var img = thumb.firstChild;
          var src = thumbOf(i);
          if (img.getAttribute('src') !== src) { img.setAttribute('src', src); }
          thumb.setAttribute('aria-label', 'Foto ' + (i + 1) + ' de ' + total + (altOf(i) ? ': ' + altOf(i) : ''));
          if (i === current) { thumb.setAttribute('aria-current', 'true'); } else { thumb.removeAttribute('aria-current'); }
        });
        var active = thumbs[current];
        strip.scrollTo({ left: Math.max(0, active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2), behavior: reduceMotion.matches ? 'auto' : 'smooth' });
      }
      if (canDialog) {
        big.setAttribute('src', largeOf(current));
        big.setAttribute('alt', altOf(current));
        if (many) { dialogCount.textContent = counterText(current, total); }
      }
    }

    function go(index) {
      current = (index + total) % total;
      if (canDialog) { setZoom(false); }
      sync();
    }

    function openDialog() {
      sync();
      dialog.showModal();
    }

    // Open the dialog from the picture; the plain link still works without it.
    if (canDialog) {
      slides.forEach(function (slide, i) {
        var anchor = link(i);
        if (!anchor) { return; }
        anchor.addEventListener('click', function (event) {
          event.preventDefault();
          openDialog();
        });
      });
    }

    if (many) {
      prev.addEventListener('click', function () { go(current - 1); });
      next.addEventListener('click', function () { go(current + 1); });

      root.addEventListener('keydown', function (event) {
        if (event.altKey || event.ctrlKey || event.metaKey || (dialog && dialog.contains(event.target))) { return; }
        if (event.key === 'ArrowRight') { event.preventDefault(); go(current + 1); }
        if (event.key === 'ArrowLeft') { event.preventDefault(); go(current - 1); }
      });

      // Swipe: horizontal drags change the picture and never count as a click.
      var startX = null;
      var swiped = false;
      // A native image drag would cancel the pointer events of a mouse swipe.
      stage.addEventListener('dragstart', function (event) { event.preventDefault(); });
      stage.addEventListener('pointerdown', function (event) {
        if ((event.pointerType === 'mouse' && event.button !== 0) || event.target.closest('button')) { return; }
        startX = event.clientX;
        swiped = false;
      });
      stage.addEventListener('pointerup', function (event) {
        if (startX === null) { return; }
        var distance = event.clientX - startX;
        startX = null;
        if (Math.abs(distance) >= SWIPE_MIN) {
          swiped = true;
          go(current + (distance < 0 ? 1 : -1));
        }
      });
      stage.addEventListener('pointercancel', function () { startX = null; });
      stage.addEventListener('click', function (event) {
        if (swiped) { event.preventDefault(); event.stopPropagation(); swiped = false; }
      }, true);
    }

    // Variation swaps: WooCommerce rewrites the first picture in place. Follow it.
    var observer = new MutationObserver(function () {
      go(0);
    });
    observer.observe(slides[0], {
      attributes: true,
      subtree: true,
      attributeFilter: ['src', 'srcset', 'alt', 'data-large_image', 'data-thumb']
    });

    root.setAttribute('data-bk-ready', '');
    sync();
  }

  function initAll(scope) {
    Array.prototype.forEach.call((scope || document).querySelectorAll('.bk-gallery'), init);
  }

  initAll(document);

  // WooCommerce can replace the whole gallery when a variation has its own pictures.
  var host = document.querySelector('.bk-product-detail');
  if (host && 'MutationObserver' in window) {
    new MutationObserver(function (records) {
      var added = records.some(function (record) {
        return Array.prototype.some.call(record.addedNodes, function (node) {
          return node.nodeType === 1 && (node.matches('.bk-gallery') || node.querySelector('.bk-gallery'));
        });
      });
      if (added) { initAll(host); }
    }).observe(host, { childList: true, subtree: true });
  }
}());
