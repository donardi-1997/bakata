/*
 * «Ocultar menú» on every Bakatá Intelligence page: folds the header band and the module navigation.
 * One choice for all sections, remembered in this browser. AdminCharts::header() prints the markup
 * and applies the remembered choice before the page is painted.
 */
(() => {
  'use strict';
  const button = document.querySelector('[data-bk-menu]');
  if (!button) return;
  const page = button.closest('.bk-intel');
  const KEY = 'bkwa:menu-collapsed';
  const fold = (folded) => {
    page.classList.toggle('is-menu-collapsed', folded);
    button.setAttribute('aria-expanded', String(!folded));
  };
  page.dataset.bkMenuReady = '1';
  page.classList.add('has-bk-menu');
  fold(page.classList.contains('is-menu-collapsed'));
  button.addEventListener('click', () => {
    const folded = !page.classList.contains('is-menu-collapsed');
    fold(folded);
    try { folded ? localStorage.setItem(KEY, '1') : localStorage.removeItem(KEY); } catch { /* not remembered */ }
  });
})();
