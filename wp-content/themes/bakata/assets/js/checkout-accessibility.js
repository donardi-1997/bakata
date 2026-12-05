(() => {
  'use strict';

  const ownedErrorIds = new WeakMap();

  function visible(element) {
    const style = window.getComputedStyle(element);
    return style.display !== 'none'
      && style.visibility !== 'hidden'
      && element.getClientRects().length > 0;
  }

  function removeDescription(field, id) {
    if (!id) return;

    if (ownedErrorIds.get(field) === id) {
      ownedErrorIds.delete(field);
    }

    const current = (field.getAttribute('aria-describedby') || '').trim();
    const ids = current.split(/\s+/).filter(Boolean);
    const next = ids.filter(existingId => existingId !== id).join(' ');

    if (next === current) return;
    if (next) field.setAttribute('aria-describedby', next);
    else field.removeAttribute('aria-describedby');
  }

  function syncField(field) {
    const previousId = ownedErrorIds.get(field);
    const errorId = field.getAttribute('aria-errormessage');
    const invalid = field.getAttribute('aria-invalid') === 'true';
    const matches = errorId
      ? Array.from(document.querySelectorAll('[id]')).filter(element => element.id === errorId)
      : [];
    const target = matches.length === 1 ? matches[0] : null;
    const shouldDescribe = invalid && target && visible(target);

    let ids = (field.getAttribute('aria-describedby') || '')
      .trim()
      .split(/\s+/)
      .filter(Boolean);

    if (previousId && previousId !== (shouldDescribe ? errorId : null)) {
      ids = ids.filter(id => id !== previousId);
      ownedErrorIds.delete(field);
    }

    if (shouldDescribe && !ids.includes(errorId)) {
      ids.push(errorId);
      ownedErrorIds.set(field, errorId);
    } else if (shouldDescribe && ids.includes(errorId) && previousId === errorId) {
      ownedErrorIds.set(field, errorId);
    }

    const next = ids.join(' ');
    if (next !== (field.getAttribute('aria-describedby') || '').trim()) {
      if (next) field.setAttribute('aria-describedby', next);
      else field.removeAttribute('aria-describedby');
    }
  }

  function scan(root) {
    if (root instanceof Element && root.matches('[aria-errormessage]')) {
      syncField(root);
    }
    if (root.querySelectorAll) {
      root.querySelectorAll('[aria-errormessage]').forEach(syncField);
    }
  }

  function syncAll() {
    document.querySelectorAll('[aria-errormessage]').forEach(syncField);
  }

  function start() {
    scan(document);
    new MutationObserver(records => {
      for (const record of records) {
        if (record.type === 'attributes') {
          if (record.attributeName === 'aria-errormessage') {
            const previousErrorId = record.oldValue;
            const currentErrorId = record.target.getAttribute('aria-errormessage');
            if (previousErrorId && previousErrorId !== currentErrorId) {
              removeDescription(record.target, previousErrorId);
            }
            syncField(record.target);
          } else if (record.target.matches('[aria-errormessage]')) {
            syncField(record.target);
          } else if (['id', 'hidden', 'class', 'style'].includes(record.attributeName)) {
            syncAll();
          }
        } else {
          syncAll();
        }
      }
    }).observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeOldValue: true,
      attributeFilter: ['aria-invalid', 'aria-errormessage', 'aria-describedby', 'hidden', 'class', 'style'],
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();
