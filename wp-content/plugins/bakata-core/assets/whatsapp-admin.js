/*
 * WhatsApp operator panel: progressive enhancement, no dependencies.
 * Every action is a plain form or link that also works without this file. The script keeps the
 * inbox up to date, swaps chats without reloading wp-admin and protects what is being typed.
 */
(() => {
  'use strict';
  const app = document.querySelector('[data-wa-app]');
  if (!app) return;
  app.classList.add('has-js');

  const $ = (selector, root = app) => root.querySelector(selector);
  const $$ = (selector, root = app) => [...root.querySelectorAll(selector)];
  const store = {
    get(key) { try { return sessionStorage.getItem(key) || ''; } catch { return ''; } },
    set(key, value) { try { value ? sessionStorage.setItem(key, value) : sessionStorage.removeItem(key); } catch { /* private mode */ } },
  };
  const inbox = () => $('[data-wa-inbox]');
  const chat = () => $('[data-wa-chat]');
  const thread = () => $('[data-wa-thread]');
  const composer = () => $('[data-wa-composer]');
  const say = (text) => { const live = $('[data-wa-say]'); if (live) live.textContent = text; };

  /** The panel ends where the window ends, whatever notices WordPress prints above it. */
  function fit() { app.style.setProperty('--wa-top', Math.round(app.getBoundingClientRect().top + window.scrollY) + 'px'); }
  if (inbox() || $('[data-wf]')) {
    fit();
    window.addEventListener('resize', fit);
    window.addEventListener('load', fit);
    document.addEventListener('click', (event) => { if (event.target.closest('.notice-dismiss')) setTimeout(fit, 400); });
  }

  // ---------------------------------------------------------------- Typing

  const draftOf = (chatId) => 'bkwa:draft:' + (chatId || '0');
  const draftKey = () => draftOf(inbox()?.dataset.chat);

  function grow(area) {
    area.style.height = 'auto';
    area.style.height = Math.min(area.scrollHeight + 2, 224) + 'px';
    const counter = $('[data-wa-counter]');
    const max = area.maxLength;
    if (!counter || max <= 0) return;
    counter.hidden = area.value.length < max * 0.8;
    counter.textContent = area.value.length.toLocaleString('es-CO') + ' de ' + max.toLocaleString('es-CO') + ' caracteres';
    counter.classList.toggle('is-over', area.value.length >= max);
  }

  /** With a file the text is its caption and may be empty. Shows what was picked and stops what the server would refuse. */
  function attach() {
    const form = composer();
    const input = form && $('input[type="file"]', form);
    if (!input) return;
    const file = input.files[0];
    const area = $('textarea', form);
    area.required = !file;
    const line = $('[data-wa-picked]', form);
    let problem = '';
    if (file) {
      const mb = (bytes) => (Math.floor(bytes / 104857.6) / 10).toLocaleString('es-CO') + ' MB';
      const size = file.size < 1048576 ? Math.max(1, Math.round(file.size / 1024)).toLocaleString('es-CO') + ' KB' : mb(file.size);
      const limits = input.dataset;
      const max = Number(limits.maxVideo); // the browser's type is only a hint: format and per-type limits are the server's
      const server = Number(limits.maxServer);
      if (server && file.size > server) problem = 'Supera lo que el servidor acepta hoy (' + mb(server) + ').';
      else if (file.size > max) problem = 'Supera el límite de ' + mb(max) + '.';
      const text = file.name + ' · ' + size + (problem ? '. ' + problem : '');
      if (line.textContent !== text) line.textContent = text; // typing must not announce it again
    } else line.textContent = '';
    thumbnail($('[data-wa-thumb]', form), file);
    $('[data-wa-preview]', form).hidden = !file;
    line.classList.toggle('is-over', problem !== '');
    // Reported on the message field: the file field is tucked inside the attach menu.
    const long = file && [...area.value.trim()].length > Number(input.dataset.maxCaption);
    area.setCustomValidity(problem || (long ? 'El texto que acompaña un archivo no puede pasar de 1.024 caracteres.' : ''));
  }

  function thumbnail(image, file) {
    if (image.file === file) return;
    image.file = file;
    if (image.src) URL.revokeObjectURL(image.src);
    const picture = Boolean(file && file.type.startsWith('image/'));
    if (picture) image.src = URL.createObjectURL(file);
    else image.removeAttribute('src');
    image.hidden = !picture;
  }

  function write(text) {
    const area = $('textarea', composer() || undefined);
    if (!composer() || !area) return false;
    const [start, end] = [area.selectionStart, area.selectionEnd];
    const before = area.value.slice(0, start);
    const glue = before && !/\s$/.test(before) ? ' ' : '';
    area.setRangeText(glue + text, start, end, 'end');
    area.dispatchEvent(new Event('input', { bubbles: true }));
    area.focus();
    return true;
  }

  const takeForm = () => $('.bk-wa-actions input[name="mode"][value="human"]')?.form;
  /** An AI draft needs a person in charge: when nobody is, the same button takes the chat first. */
  function drafts() {
    const usable = composer() || (takeForm() && chat()?.dataset.window === 'open');
    $$('[data-wa-draft]').forEach((button) => { button.hidden = !usable; button.textContent = composer() ? 'Usar como respuesta' : 'Tomar chat y usar'; });
  }

  async function useDraft(text) {
    const form = !composer() && takeForm();
    if (form) await submit(form);
    if (write(text)) say('Borrador copiado. Revísalo antes de enviarlo.');
  }

  /** After any render: restore an unsent text, clean the address bar and show the newest message. */
  function settle({ focus = '', kept = false } = {}) {
    const box = inbox();
    const notice = $('[data-wa-notice]');
    const url = new URL(location.href);
    if (url.searchParams.has('bcc_notice')) {
      url.searchParams.delete('bcc_notice');
      history.replaceState(history.state, '', url);
    }
    shown = address();
    if (!box) return;
    // A plain page load after sending: with this script the text was already cleared, keeping what was typed meanwhile.
    if (notice?.dataset.waNotice === 'reply_sent' && !kept) store.set(draftKey(), '');
    const area = composer() && $('textarea', composer());
    if (!area && store.get(draftKey()) && chat()) {
      const note = document.createElement('p');
      note.className = 'bk-wa-hint';
      note.textContent = 'Tienes un texto sin enviar en este chat. Aparecerá aquí cuando lo tomes.';
      $('.bk-wa-foot')?.append(note);
    }
    if (area) {
      if (!area.value) area.value = store.get(draftKey());
      grow(area);
      attach();
    }
    drafts();
    const list = thread();
    if (list && !('history' in (chat()?.dataset || {}))) list.scrollTop = list.scrollHeight;
    if (focus === 'composer' && area) area.focus();
    else if (focus) chat()?.focus({ preventScroll: true });
    markRead();
  }

  // ---------------------------------------------------------------- Opening chats and sending forms without a full reload

  let visit = 0;
  /** Read as an attribute: a field called "action" hides the form property of the same name. */
  const endpoint = (form) => form.getAttribute('action');
  const address = () => location.pathname + location.search;
  let shown = address();

  /** Replaces the work area with the one in a freshly rendered page. False when the page is not ours (for example, the login). */
  function swap(html) {
    const page = new DOMParser().parseFromString(html, 'text/html');
    const next = page.querySelector('[data-wa-app]');
    const fresh = next?.querySelector('[data-wa-inbox]');
    const current = inbox();
    if (!fresh || !current) return false;
    const listTop = $('[data-wa-rows]')?.scrollTop || 0;
    current.replaceWith(fresh);
    const tabs = next.querySelector('.bk-wa-tabs');
    if (tabs) $('.bk-wa-tabs')?.replaceWith(tabs);
    app.classList.toggle('has-chat', next.classList.contains('has-chat'));
    const rows = $('[data-wa-rows]');
    if (rows) rows.scrollTop = listTop;
    return true;
  }

  async function load(url, { push = true, focus = 'chat' } = {}) {
    const id = ++visit;
    app.classList.add('is-busy');
    try {
      const response = await fetch(url, { credentials: 'same-origin' });
      const html = await response.text();
      if (id !== visit) return;
      if (!response.ok || !swap(html)) { location.assign(url); return; }
      if (push) history.pushState({ wa: true }, '', response.url);
      settle({ focus });
      schedule(4000);
    } catch {
      if (id === visit) location.assign(url);
    } finally {
      if (id === visit) app.classList.remove('is-busy');
    }
  }

  async function submit(form, submitter) {
    if (form.dataset.busy) return;
    form.dataset.busy = '1';
    const buttons = $$('button[type="submit"]', form);
    buttons.forEach((button) => { button.disabled = true; });
    const reply = form.matches('[data-wa-composer]');
    const from = inbox().dataset.chat;
    const sent = reply ? form.elements.body.value : '';
    const id = ++visit;
    if (reply && form.elements.attachment?.files.length) say('Subiendo el archivo…');
    try {
      const response = await fetch(endpoint(form), { method: 'POST', body: new FormData(form), credentials: 'same-origin' });
      const html = await response.text();
      const done = new URL(response.url).searchParams.get('bcc_notice') === 'reply_sent';
      if (reply && done) {
        // What was typed while it was being sent stays: it is the beginning of the next message.
        const now = id === visit ? form.elements.body.value : store.get(draftOf(from));
        store.set(draftOf(from), now.startsWith(sent) ? now.slice(sent.length).trimStart() : now);
      }
      if (id !== visit) { // the operator is already in another chat: never take them back, nor touch what they type there
        const lost = reply && !done;
        if (lost) offline('No se envió tu respuesta en el chat anterior. El texto quedó guardado allí.');
        schedule(lost ? 8000 : 400); // the next pass clears the bar
        return;
      }
      // The web server can refuse a big upload before WordPress sees it.
      if (response.status === 413) { offline('No se envió: el archivo es más grande de lo que el servidor acepta.'); schedule(8000); return; }
      if (response.status === 403) { offline('Tu sesión venció. Tu texto sigue aquí: recarga la página para continuar.', true); return; }
      if (!response.ok || !swap(html)) throw new Error('unexpected page');
      history.replaceState({ wa: true }, '', response.url);
      const took = form.elements.mode?.value === 'human';
      settle({ focus: reply || took ? 'composer' : 'chat', kept: true });
      say($('[data-wa-notice]')?.textContent || 'Listo.');
      if (id === visit) schedule(2000);
    } catch {
      offline(id === visit ? 'No se pudo completar la acción. Revisa tu conexión e inténtalo de nuevo.' : 'No se pudo completar la acción en el chat anterior. Vuelve a él para intentarlo de nuevo.');
      schedule(4000);
    } finally {
      delete form.dataset.busy;
      buttons.forEach((button) => { button.disabled = false; });
      submitter?.focus?.({ preventScroll: true });
    }
  }

  // ---------------------------------------------------------------- Live updates

  const EVERY = 10000;
  let timer = 0;
  let failures = 0;
  let expired = false;

  function schedule(delay = EVERY) {
    clearTimeout(timer);
    if (inbox() && !expired) timer = setTimeout(refresh, delay);
  }

  function offline(text, reload = false) {
    let bar = $('.bk-wa-offline');
    if (!text) { bar?.remove(); return; }
    if (!bar) {
      bar = document.createElement('p');
      bar.className = 'bk-wa-offline';
      bar.setAttribute('role', 'alert');
      (inbox() || app).append(bar);
    }
    bar.textContent = text + ' ';
    if (reload) {
      const link = document.createElement('a');
      link.href = location.href;
      link.textContent = 'Recargar';
      bar.append(link);
    }
  }

  async function post(action, fields) {
    const box = inbox();
    const body = new FormData();
    for (const [key, value] of Object.entries({ action, nonce: box.dataset.nonce, ...fields })) body.append(key, value);
    const response = await fetch(box.dataset.ajax, { method: 'POST', body, credentials: 'same-origin' });
    if (response.status === 403 || response.status === 400) throw Object.assign(new Error('expired'), { expired: true });
    if (!response.ok) throw new Error('failed');
    const json = await response.json();
    if (!json?.success) throw Object.assign(new Error('expired'), { expired: true });
    return json.data;
  }

  const keyOf = (node) => (node.dataset.id ? 'm' + node.dataset.id : node.matches('h3') ? 'd' + node.textContent : node.className);

  /** Minimal changes, so a screen reader hears only what is new and the reader keeps the place. */
  function patch(target, html) {
    const template = document.createElement('template');
    template.innerHTML = html;
    let incoming = [...template.content.children];
    let cursor = target.firstElementChild;
    const first = incoming.find((node) => node.dataset.id);
    const known = first && target.querySelector('[data-id="' + first.dataset.id + '"]');
    if (target.dataset.extended && known) { // older messages were loaded above: leave them alone
      incoming = incoming.slice(incoming.indexOf(first));
      cursor = known;
    }
    const keys = new Set(incoming.map(keyOf));
    for (let node = cursor; node;) { const next = node.nextElementSibling; if (!keys.has(keyOf(node))) { if (node === cursor) cursor = next; node.remove(); } node = next; }
    for (const node of incoming) {
      if (cursor && keyOf(cursor) === keyOf(node)) {
        const next = cursor.nextElementSibling;
        if (!cursor.isEqualNode(node)) cursor.replaceWith(node);
        cursor = next;
      } else target.insertBefore(node, cursor);
    }
  }

  function apply(data) {
    const box = inbox();
    const pane = chat();
    for (const [key, value] of Object.entries(data.counts || {})) $$('[data-wa-count="' + key + '"]').forEach((node) => { node.textContent = value; });
    const badge = $('[data-wa-tab="bandeja"] .bk-wa-count');
    const waiting = data.counts?.waiting ?? 0;
    if (badge) {
      if (Number(badge.textContent) < waiting) say(waiting === 1 ? 'Un cliente espera respuesta.' : waiting + ' clientes esperan respuesta.');
      badge.textContent = waiting;
      badge.hidden = waiting === 0;
    }
    if (data.rows !== undefined) {
      const rows = $('[data-wa-rows]');
      const focused = rows.contains(document.activeElement) ? document.activeElement.dataset.id : '';
      const top = rows.scrollTop;
      rows.innerHTML = data.rows; // rendered and escaped by the server
      rows.scrollTop = top;
      if (focused) rows.querySelector('[data-id="' + focused + '"]')?.focus({ preventScroll: true });
      box.dataset.rowsSig = data.rowsSig;
    }
    if (!pane) return;
    if (data.gone || (data.mode && data.mode !== pane.dataset.mode) || data.open === false && composer()) {
      // Someone else took, released or closed this chat. A text being typed is kept in this browser.
      load(location.href, { push: false, focus: '' });
      return;
    }
    if (data.window) {
      const line = $('[data-wa-window]');
      if (line && data.open) { line.className = 'bk-wa-window is-' + data.window.tone; line.lastElementChild.textContent = data.window.text; }
      if (!data.window.open && composer()) { load(location.href, { push: false, focus: '' }); return; }
    }
    if (data.thread !== undefined && !('history' in pane.dataset)) {
      const list = thread();
      const atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 90;
      const newer = data.last > Number(pane.dataset.last);
      patch(list, data.thread);
      pane.dataset.threadSig = data.threadSig;
      pane.dataset.last = data.last;
      drafts();
      if (atEnd) list.scrollTop = list.scrollHeight;
      else if (newer) $('[data-wa-jump]').hidden = false;
    }
    if (data.unread !== undefined) pane.dataset.unread = data.unread;
    markRead();
  }

  async function refresh() {
    const box = inbox();
    if (!box || document.hidden) return;
    const id = visit;
    try {
      const data = await post('bakata_bcc_live', { chat: box.dataset.chat, query: box.dataset.query, rows_sig: box.dataset.rowsSig, thread_sig: chat()?.dataset.threadSig || '' });
      if (id !== visit) return; // the operator moved on while this was in flight
      offline(''); // whatever it said, the store answers again
      failures = 0;
      apply(data);
    } catch (error) {
      if (error.expired) { expired = true; offline('Tu sesión venció y los chats ya no se actualizan.', true); return; }
      failures += 1;
      if (failures > 1) offline('Sin conexión con la tienda. Se vuelve a intentar sola.');
    } finally {
      schedule(Math.min(EVERY * 2 ** failures, 120000));
    }
  }

  let reading = 0;
  /** Only while the operator is really looking at the newest messages. */
  function markRead() {
    clearTimeout(reading);
    const pane = chat();
    if (!pane || !Number(pane.dataset.unread) || document.hidden || 'history' in pane.dataset) return;
    reading = setTimeout(async () => {
      const list = thread();
      if (chat() !== pane || document.hidden || list.scrollHeight - list.scrollTop - list.clientHeight > 90) return;
      try {
        const data = await post('bakata_bcc_read', { chat: inbox().dataset.chat, last: pane.dataset.last });
        pane.dataset.unread = 0;
        inbox().dataset.rowsSig = ''; // the list has to lose the badge on the next pass
        if (data?.counts) apply({ counts: data.counts });
        schedule(400);
      } catch { /* the next pass tries again */ }
    }, 900);
  }

  async function older(link) {
    const list = thread();
    link.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(link.href, { credentials: 'same-origin' });
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const nodes = [...(page.querySelector('[data-wa-thread]')?.children || [])].filter((node) => !('waRecent' in node.dataset));
      if (!response.ok || !nodes.length) throw new Error('failed');
      const height = list.scrollHeight;
      const top = list.scrollTop;
      link.parentElement.remove();
      const day = [...list.children].find((node) => node.matches('h3'));
      if (day && nodes.filter((node) => node.matches('h3')).pop()?.textContent === day.textContent) day.remove();
      list.prepend(...nodes);
      list.dataset.extended = '1';
      list.scrollTop = top + list.scrollHeight - height;
      list.focus({ preventScroll: true });
    } catch { location.assign(link.href); }
  }

  // ---------------------------------------------------------------- Events (delegated, so they survive every swap)

  const plain = (event) => event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

  app.addEventListener('click', (event) => {
    const link = event.target.closest('a');
    if (link && inbox()?.contains(link) && plain(event) && !event.defaultPrevented) {
      const url = new URL(link.href);
      if (link.closest('.bk-wa-older') && !('waRecent' in link.parentElement.dataset)) { event.preventDefault(); older(link); return; }
      if (url.origin === location.origin && url.searchParams.get('page') === new URL(location.href).searchParams.get('page') && !url.searchParams.has('view') && !url.hash) {
        event.preventDefault();
        load(link.href, { focus: link.closest('.bk-wa-list') && !url.searchParams.has('conversation_id') ? '' : 'chat' });
        return;
      }
    }
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.waInsert !== undefined) { write(button.dataset.waInsert); button.closest('details').open = false; }
    else if ('waDrop' in button.dataset) { const input = $('input[type="file"]', composer()); input.value = ''; attach(); $('[data-wa-plus] > summary').focus(); say('Archivo quitado.'); }
    else if (button.dataset.waDraft !== undefined) useDraft(button.dataset.waDraft);
    else if ('waJump' in button.dataset) { const list = thread(); list.scrollTop = list.scrollHeight; button.hidden = true; markRead(); }
    else if ('waAdd' in button.dataset) addRow();
    else if ('waRemove' in button.dataset) removeRow(button);
  });

  app.addEventListener('submit', (event) => {
    const form = event.target;
    if (form.dataset.waConfirm && !window.confirm(form.dataset.waConfirm)) { event.preventDefault(); return; }
    dirty = false;
    if (!inbox()?.contains(form)) { guardDouble(form); return; }
    event.preventDefault();
    if (form.method === 'get') { load(endpoint(form) + '?' + new URLSearchParams(new FormData(form)), { focus: '' }); return; }
    // Erasing leaves the chat, so it takes the ordinary route to its own page.
    if (form.elements.action?.value === 'bakata_bcc_erase') { form.submit(); return; }
    submit(form, event.submitter);
  });

  /** A second click on an ordinary form does nothing while the first one travels. */
  function guardDouble(form) { setTimeout(() => $$('button[type="submit"]', form).forEach((button) => { button.disabled = true; })); }
  window.addEventListener('pageshow', (event) => { if (event.persisted) $$('button[type="submit"]').forEach((button) => { button.disabled = false; }); });

  app.addEventListener('input', (event) => {
    if (event.target.closest('[data-wa-composer]')) {
      if (event.target.matches('textarea')) { store.set(draftKey(), event.target.value); grow(event.target); }
      attach();
    }
    else if (event.target.closest('[data-wa-faq], [data-wa-templates], .bk-wa-settings')) dirty = true;
  });

  app.addEventListener('change', (event) => {
    if (!event.target.matches('[data-wa-composer] input[type="file"]')) return;
    attach();
    event.target.closest('details').open = false;
    $('textarea', composer()).focus();
  });

  app.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && event.target.closest('[data-wa-composer]')) {
      event.preventDefault();
      event.target.form.requestSubmit();
    } else if (event.key === 'Escape') {
      const open = event.target.closest('.bk-wa-plus[open], .bk-wa-quick[open], .bk-wa-filters[open]');
      if (open) { open.open = false; open.querySelector('summary').focus(); }
      else if (location.hash === '#wa-contact') { location.hash = 'wa-chat'; $('.bk-wa-info')?.focus(); }
    }
  });

  app.addEventListener('scroll', (event) => {
    if (event.target !== thread()) return;
    const list = event.target;
    if (list.scrollHeight - list.scrollTop - list.clientHeight < 60) { $('[data-wa-jump]').hidden = true; markRead(); }
  }, true);

  document.addEventListener('visibilitychange', () => { if (!document.hidden) { schedule(200); markRead(); } });
  window.addEventListener('popstate', () => { if (inbox() && address() !== shown) load(location.href, { push: false, focus: '' }); });

  // ---------------------------------------------------------------- Frequent answers, templates and unsaved changes

  let dirty = false;
  let rowNumber = Date.now();
  window.addEventListener('beforeunload', (event) => { if (dirty) event.preventDefault(); });

  function addRow() {
    const holder = document.createElement('template');
    holder.innerHTML = $('[data-wa-rowtemplate]').innerHTML.replaceAll('__i__', String(rowNumber++));
    const row = holder.content.firstElementChild;
    $('[data-wa-rowlist]').append(row);
    $('input[type="text"]', row).focus();
    dirty = true;
  }

  function removeRow(button) {
    const row = button.closest('li');
    const next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    dirty = true;
    (next ? $('input[type="text"]', next) : $('[data-wa-add]'))?.focus();
    say('Respuesta quitada. Falta guardar.');
  }

  const templates = $('[data-wa-templates]');
  if (templates) {
    const sync = () => templates.classList.toggle('is-all', templates.elements.templates_mode.value === 'all');
    templates.addEventListener('change', (event) => {
      // Marking one template says the operator wants a selection.
      if (event.target.name === 'allowed[]' && event.target.checked) templates.elements.templates_mode.value = 'selected';
      dirty = true;
      sync();
    });
    sync();
  }

  settle();
  schedule();
})();
