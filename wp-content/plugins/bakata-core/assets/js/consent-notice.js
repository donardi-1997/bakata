/* Consent notice behaviour. The cookie, its purposes and the data attributes are shared with Runtime.php and other code. */
(function () {
  'use strict';

  function init() {
    var card = document.getElementById('bakata-consent');
    var panel = card && card.querySelector('[data-bakata-consent-options]');
    if (!card || !panel) return;
    var opener = document.getElementById('bakata-consent-open');
    var configure = card.querySelector('[data-bakata-consent=configure]');
    var close = card.querySelector('[data-bakata-consent=close]');
    var root = document.documentElement;
    var reopened = false;
    var observer = null;

    function choices() {
      return Object.fromEntries(['analytics', 'advertising', 'clarity'].map(function (k) {
        return [k, card.querySelector('[data-bakata-choice=' + k + ']').checked];
      }));
    }

    function save(v) {
      document.cookie = 'bakata_consent=' + encodeURIComponent(JSON.stringify(v)) + ';path=/;max-age=31536000;SameSite=Lax';
      location.reload();
    }

    // Keep the end of the page clear of the fixed card: the page grows at its end, so nothing above moves.
    function reserve() {
      root.style.setProperty('--bakata-consent-h', Math.ceil(card.getBoundingClientRect().height) + 'px');
    }

    function show() {
      card.hidden = false;
      root.classList.add('bakata-consent-open');
      reserve();
      if (window.ResizeObserver && !observer) {
        observer = new ResizeObserver(reserve);
        observer.observe(card);
      }
    }

    function hide() {
      card.hidden = true;
      // Unsaved selections are dropped: the boxes go back to the stored choice the server rendered.
      card.querySelectorAll('[data-bakata-choice]').forEach(function (box) { box.checked = box.defaultChecked; });
      root.classList.remove('bakata-consent-open');
      root.style.removeProperty('--bakata-consent-h');
      if (observer) { observer.disconnect(); observer = null; }
    }

    function setOptions(open) {
      panel.hidden = !open;
      if (configure) configure.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    // The footer link lives in the footer area of the page when the theme has one.
    if (opener) {
      // A selector list returns the first match in document order, which is the outer <footer>: ask for the band first.
      var bottom = document.querySelector('.bk-footer-bottom') || document.querySelector('footer');
      if (bottom) bottom.appendChild(opener);
      opener.hidden = false;
      opener.addEventListener('click', function () {
        reopened = true;
        if (close) close.hidden = false;
        setOptions(true);
        show();
        var first = card.querySelector('[data-bakata-choice]');
        if (first) first.focus();
      });
    }

    if (configure) configure.addEventListener('click', function () {
      setOptions(panel.hidden);
      if (!panel.hidden) {
        var first = card.querySelector('[data-bakata-choice]');
        if (first) first.focus();
      }
    });
    if (close) close.addEventListener('click', function () {
      hide();
      if (opener) opener.focus();
    });
    card.querySelector('[data-bakata-consent=all]').addEventListener('click', function () { save({analytics: true, advertising: true, clarity: true}); });
    card.querySelector('[data-bakata-consent=none]').addEventListener('click', function () { save({analytics: false, advertising: false, clarity: false}); });
    card.querySelector('[data-bakata-consent=save]').addEventListener('click', function () { save(choices()); });

    // Escape only closes what the visitor opened; it never chooses for them.
    card.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      if (reopened) {
        e.preventDefault();
        hide();
        if (opener) opener.focus();
      } else if (!panel.hidden) {
        e.preventDefault();
        setOptions(false);
        if (configure) configure.focus();
      }
    });

    if (card.hasAttribute('data-bakata-first')) show();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
