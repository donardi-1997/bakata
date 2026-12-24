/* Bakatá home: arrows for the scroll-snap strips and scroll reveal. Both are optional enhancements. */
(function () {
  'use strict';
  var reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function enhance(box) {
    var track = box.querySelector('.bk-carousel__track');
    var head = box.closest('.bk-catalog-section');
    head = head && head.querySelector('.bk-section-heading');
    if (!track || !head) { return; }
    var wrap = document.createElement('div');
    wrap.className = 'bk-carousel__arrows';
    function btn(label, glyph) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'bk-carousel__btn';
      b.setAttribute('aria-label', label);
      b.textContent = glyph;
      wrap.appendChild(b);
      return b;
    }
    var prev = btn('Anterior', '\u2039');
    var next = btn('Siguiente', '\u203A');
    head.appendChild(wrap);

    function step() {
      var first = track.firstElementChild;
      var gap = parseFloat(window.getComputedStyle(track).columnGap) || 0;
      return first ? first.getBoundingClientRect().width + gap : track.clientWidth;
    }
    function update() {
      var max = track.scrollWidth - track.clientWidth - 1;
      wrap.hidden = max <= 0;
      prev.disabled = track.scrollLeft <= 0;
      next.disabled = track.scrollLeft >= max;
    }
    function scrollBy(dir) {
      track.scrollBy({ left: dir * step(), behavior: reduce ? 'auto' : 'smooth' });
    }
    prev.addEventListener('click', function () { scrollBy(-1); });
    next.addEventListener('click', function () { scrollBy(1); });
    track.addEventListener('scroll', function () { window.requestAnimationFrame(update); }, { passive: true });
    window.addEventListener('resize', update);
    update();
  }

  Array.prototype.forEach.call(document.querySelectorAll('[data-bk-carousel]'), enhance);

  if (reduce || !('IntersectionObserver' in window)) { return; }
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting) { e.target.classList.add('is-in'); io.unobserve(e.target); }
    });
  }, { threshold: 0.12 });
  Array.prototype.forEach.call(document.querySelectorAll('.bk-home .bk-catalog-section, .bk-home .bk-editorial'), function (n) {
    if (n.getBoundingClientRect().top < window.innerHeight) { return; }
    n.classList.add('bk-reveal');
    io.observe(n);
  });
}());
