/* Bakatá: header button that switches light/dark. The choice is a visitor preference saved on this device only. */
(function () {
  var root = document.documentElement;
  var key = 'bakata-theme';
  var query = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  var holder = document.querySelector('.bk-header-actions');
  if (!holder) { return; }
  function isDark() {
    var chosen = root.getAttribute('data-theme');
    return chosen ? chosen === 'dark' : !!(query && query.matches);
  }
  var icon = function (cls, body) {
    return '<svg class="bk-icon ' + cls + '" aria-hidden="true" focusable="false" viewBox="0 0 24 24">' + body + '</svg>';
  };
  var button = document.createElement('button');
  button.type = 'button';
  button.className = 'bk-header-control bk-theme-toggle';
  button.setAttribute('aria-label', 'Modo oscuro');
  button.innerHTML = icon('bk-theme-moon', '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>') +
    icon('bk-theme-sun', '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>');
  function sync() { button.setAttribute('aria-pressed', isDark() ? 'true' : 'false'); }
  button.addEventListener('click', function () {
    var next = isDark() ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    try { window.localStorage.setItem(key, next); } catch (error) { /* private mode: the choice lasts for this page only */ }
    sync();
  });
  if (query && query.addEventListener) { query.addEventListener('change', sync); }
  holder.appendChild(button);
  sync();
})();
