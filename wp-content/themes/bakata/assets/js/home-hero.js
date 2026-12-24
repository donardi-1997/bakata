/* Bakatá home hero: progressive enhancement of the scroll-snap track (controls, dots, autoplay). */
(function () {
  'use strict';
  var root = document.querySelector('[data-bk-hero]');
  if (!root) { return; }
  var track = root.querySelector('.bk-hero__track');
  var slides = Array.prototype.slice.call(root.querySelectorAll('.bk-hero__slide'));
  if (!track || slides.length < 2) { return; }

  var motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  var reduce = false;
  var INTERVAL = 6000;
  var index = 0, timer = null, userPaused = false, hovering = false, focused = false;

  function el(tag, cls, attrs) {
    var n = document.createElement(tag);
    n.className = cls;
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    return n;
  }

  var controls = el('div', 'bk-hero__controls');
  var dotsBox = el('div', 'bk-hero__dots', { role: 'group', 'aria-label': 'Elegir diapositiva' });
  var dots = slides.map(function (s, i) {
    var d = el('button', 'bk-hero__dot', { type: 'button', 'aria-label': 'Ir a la diapositiva ' + (i + 1) + ' de ' + slides.length });
    d.addEventListener('click', function () { go(i); });
    dotsBox.appendChild(d);
    return d;
  });
  var pause = el('button', 'bk-hero__ctrl', { type: 'button', 'aria-pressed': 'false' });
  var prev = el('button', 'bk-hero__ctrl bk-hero__ctrl--round', { type: 'button', 'aria-label': 'Diapositiva anterior' });
  var next = el('button', 'bk-hero__ctrl bk-hero__ctrl--round', { type: 'button', 'aria-label': 'Diapositiva siguiente' });
  prev.textContent = '\u2039';
  next.textContent = '\u203A';
  controls.appendChild(dotsBox);
  controls.appendChild(el('span', 'bk-hero__spacer', { 'aria-hidden': 'true' }));
  controls.appendChild(prev);
  controls.appendChild(next);
  root.appendChild(controls);
  function reserve() { root.style.setProperty('--bk-hero-controls', controls.offsetHeight + 'px'); }
  reserve();
  if ('ResizeObserver' in window) { new ResizeObserver(reserve).observe(controls); }

  // Nothing moves by itself under reduced motion, so there is nothing to pause: the button is only there otherwise.
  function followMotion() {
    reduce = motion.matches;
    if (!reduce) { controls.insertBefore(pause, prev); return; }
    if (pause === document.activeElement) { prev.focus({ preventScroll: true }); }
    pause.remove();
  }
  followMotion();

  function running() { return !userPaused && !hovering && !focused && !document.hidden && !reduce; }

  function render() {
    slides.forEach(function (s, i) {
      var on = i === index;
      if (on) { s.removeAttribute('inert'); s.removeAttribute('aria-hidden'); }
      else {
        if (s.contains(document.activeElement)) { track.focus({ preventScroll: true }); }
        s.setAttribute('inert', '');
        s.setAttribute('aria-hidden', 'true');
      }
      dots[i].setAttribute('aria-current', on ? 'true' : 'false');
    });
    pause.textContent = userPaused ? 'Reanudar' : 'Pausar';
    pause.setAttribute('aria-pressed', userPaused ? 'true' : 'false');
  }

  function schedule() {
    window.clearTimeout(timer);
    var on = running();
    root.classList.toggle('is-playing', on);
    track.setAttribute('aria-live', on ? 'off' : 'polite');
    if (on) { timer = window.setTimeout(function () { go(index + 1); }, INTERVAL); }
  }

  function go(i, fromScroll) {
    index = (i + slides.length) % slides.length;
    if (!fromScroll) {
      track.scrollTo({ left: slides[index].offsetLeft - track.offsetLeft, behavior: reduce ? 'auto' : 'smooth' });
    }
    render();
    schedule();
  }

  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        var i = slides.indexOf(e.target);
        if (e.isIntersecting && e.intersectionRatio >= 0.6 && i > -1 && i !== index) { go(i, true); }
      });
    }, { root: track, threshold: 0.6 });
    slides.forEach(function (s) { io.observe(s); });
  }

  pause.addEventListener('click', function () { userPaused = !userPaused; render(); schedule(); });
  prev.addEventListener('click', function () { go(index - 1); });
  next.addEventListener('click', function () { go(index + 1); });
  root.addEventListener('keydown', function (e) {
    if (e.code !== 'ArrowLeft' && e.code !== 'ArrowRight') { return; }
    if (!track.contains(e.target)) { return; }
    e.preventDefault();
    if (e.target === track) { go(e.code === 'ArrowLeft' ? index - 1 : index + 1); }
  });
  root.addEventListener('mouseenter', function () { hovering = true; schedule(); });
  root.addEventListener('mouseleave', function () { hovering = false; schedule(); });
  root.addEventListener('focusin', function () { focused = true; schedule(); });
  root.addEventListener('focusout', function () { focused = false; schedule(); });
  document.addEventListener('visibilitychange', schedule);
  // The visitor can change the system preference with the page open.
  if (motion.addEventListener) { motion.addEventListener('change', function () { followMotion(); schedule(); }); }

  root.classList.add('is-enhanced');
  render();
  schedule();
}());
