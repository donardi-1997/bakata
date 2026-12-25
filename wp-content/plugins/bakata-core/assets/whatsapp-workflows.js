/*
 * WhatsApp automations: canvas editor, no dependencies.
 * The server owns validation, storage and simulation; this file draws the graph and edits it in memory.
 * Whatever the pointer does on the canvas can also be done with the keyboard from the side panel.
 */
(() => {
  'use strict';
  const root = document.querySelector('[data-wf]');
  if (!root) return;
  const data = JSON.parse(root.querySelector('[data-wf-data]').textContent);
  const { types } = data;
  const W = 224;
  const H = 76;
  const GRID = 10;
  const STEP_X = 300;
  const part = (name) => root.querySelector('[data-wf-' + name + ']');
  const canvas = part('canvas');
  const world = part('world');
  const edgesLayer = part('edges');
  const nodesLayer = part('nodes');
  const panel = part('panel');
  const nameInput = root.querySelector('#wf-name');

  // ---------------------------------------------------------------- Small DOM helpers (text only, never HTML from data)

  const SVG = 'http://www.w3.org/2000/svg';
  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === false || value === null || value === undefined) continue;
      if (key === 'text') node.textContent = value;
      else if (key === 'class') node.className = value;
      else if (key === 'top') node.style.top = value + 'px';
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : value);
    }
    node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
    return node;
  }
  function svg(tag, attributes) {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  }
  function icon(name) {
    const node = svg('svg', { class: 'bk-wa-icon', 'aria-hidden': 'true', focusable: 'false' });
    node.append(svg('use', { href: '#wa-i-' + name }));
    return node;
  }
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const snap = (value) => Math.max(0, Math.round(value / GRID) * GRID);
  const short = (text, max = 90) => { const clean = String(text ?? '').replace(/\s+/g, ' ').trim(); return clean.length > max ? clean.slice(0, max - 1) + '…' : clean; };

  // ---------------------------------------------------------------- State

  const normalize = (raw) => ({ version: 1, edges: raw.edges || [], nodes: (raw.nodes || []).map((step) => ({ ...step, config: Array.isArray(step.config) ? {} : { ...step.config } })) });
  let graph = normalize(data.graph);
  let problems = data.problems;
  let revision = data.revision;
  let active = data.status === 'active';
  let selected = '';
  let mode = ''; // what the side panel shows: step, pick, test, runs or problems
  let pick = null; // where a new step goes
  let marks = null; // steps travelled by a test or by a run: id => order
  let travelled = new Set();
  let insist = false; // after trying to activate, every missing field is pointed out
  const touched = new Set();
  const view = { x: 40, y: 40, z: 1 };
  const undo = [];
  const redo = [];
  let lastTag = '';
  let lastTime = 0;
  const sample = { text: 'Hola, ¿a qué hora atienden?', name: 'Laura Méndez', tags: '', mode: 'ai', within_hours: true, window_open: true, is_new: true, order_id: 1042, order_total: 90000 };

  const step = (id) => graph.nodes.find((item) => item.id === id);
  const outs = (item) => Object.entries(types[item.type].outputs);
  const isTrigger = (item) => item.type.startsWith('trigger.');
  const trigger = () => graph.nodes.find(isTrigger);
  const edgeOf = (id, out) => graph.edges.find((edge) => edge.from === id && edge.out === out);
  const edgeKey = (edge) => edge.from + ':' + edge.out;
  const snapshot = () => JSON.stringify([graph, nameInput.value.trim()]);
  let saved = snapshot();
  const dirty = () => snapshot() !== saved;

  function reaches(from, to) {
    const seen = new Set([from]);
    const queue = [from];
    while (queue.length) {
      const id = queue.pop();
      if (id === to) return true;
      for (const edge of graph.edges) if (edge.from === id && !seen.has(edge.to)) { seen.add(edge.to); queue.push(edge.to); }
    }
    return false;
  }

  const optionLabel = (item, field) => types[item.type].fields.find((candidate) => candidate.name === field).options[item.config[field]] || '';
  const userName = (id) => data.users.find((user) => user.id === Number(id))?.name || '';
  const UNITS = { minutes: ['minuto', 'minutos'], hours: ['hora', 'horas'], days: ['día', 'días'] };
  const SUMMARY = {
    'trigger.message': (c) => (c.words ? 'Con: ' + c.words : 'Cualquier mensaje') + (c.first_only ? ' · solo el primero' : ''),
    'trigger.conversation': () => 'Con el primer mensaje del chat',
    'trigger.waiting': (c) => c.minutes + ' minutos sin respuesta',
    'trigger.tag': (c) => (c.tag ? '«' + c.tag + '»' : 'Falta la etiqueta'),
    'trigger.order': (c, item) => 'Pasa a «' + optionLabel(item, 'status') + '»',
    'trigger.shipping': (c, item) => optionLabel(item, 'stage'),
    'logic.if': (c, item) => optionLabel(item, 'check') + (data.plainChecks.includes(c.check) ? '' : ': ' + (c.check === 'mode_is' ? data.modes[c.value] || '…' : c.value || '…')),
    'logic.wait': (c) => c.amount + ' ' + UNITS[c.unit][Number(c.amount) === 1 ? 0 : 1] + (c.stop_on_reply ? ' · se cancela si escribe' : ''),
    'action.reply': (c) => c.text || 'Falta el mensaje',
    'action.template': (c) => (c.template ? c.template.split(':')[0] : 'Falta la plantilla'),
    'action.tag': (c) => (c.operation === 'remove' ? 'Quitar ' : 'Agregar ') + (c.tag ? '«' + c.tag + '»' : 'una etiqueta'),
    'action.mode': (c) => data.modes[c.mode] + (c.mode === 'human' && userName(c.assignee) ? ': ' + userName(c.assignee) : ''),
    'action.close': () => 'Si vuelve a escribir, se abre uno nuevo',
    'action.notify': (c) => (userName(c.user) || 'Falta a quién') + (c.text ? ': ' + c.text : ''),
  };
  const summary = (item) => short(SUMMARY[item.type](item.config, item));

  // ---------------------------------------------------------------- History and changes

  /** Saves the state before a change. Typing in one field is a single step back. */
  function remember(tag = '') {
    const now = Date.now();
    if (tag && tag === lastTag && now - lastTime < 1500) { lastTime = now; return; }
    undo.push(JSON.stringify(graph));
    if (undo.length > 100) undo.shift();
    redo.length = 0;
    lastTag = tag;
    lastTime = now;
  }

  function travel(from, to) {
    if (!from.length) return;
    to.push(JSON.stringify(graph));
    graph = JSON.parse(from.pop());
    lastTag = '';
    if (selected && !step(selected)) { selected = ''; if (mode === 'step') mode = ''; }
    changed(true);
  }

  function changed(refreshPanel = false) {
    // The picker closes when the line or the step it was going to use is no longer there.
    if (mode === 'pick' && pick && ((pick.edge && !graph.edges.some((edge) => edgeKey(edge) === pick.edge)) || (pick.from && !step(pick.from)))) { pick = null; mode = ''; refreshPanel = true; }
    clearMarks();
    draw();
    if (refreshPanel || mode === 'test') drawPanel(true); // a result about the previous drawing goes away
    showState();
    check();
  }

  function showState(text = '', tone = '') {
    const note = part('saved');
    const pending = dirty();
    note.textContent = text || (pending ? 'Cambios sin guardar' : 'Todo guardado');
    note.className = 'bk-wa-note' + (tone ? ' is-' + tone : pending ? ' is-dirty' : '');
    const button = (name) => root.querySelector('[data-wf-do="' + name + '"]');
    button('undo').disabled = !undo.length;
    button('redo').disabled = !redo.length;
    button('save').disabled = !pending;
    button('save').classList.toggle('is-pending', pending);
    button('tidy').disabled = graph.nodes.length < 2;
    button('toggle').querySelector('span').textContent = active ? 'Pausar' : 'Activar';
    button('toggle').querySelector('use').setAttribute('href', active ? '#wa-i-pause' : '#wa-i-bolt');
    const pill = button('problems');
    pill.hidden = !problems.length || !graph.nodes.length;
    pill.textContent = problems.length === 1 ? 'Falta 1 cosa para activarla' : 'Faltan ' + problems.length + ' cosas para activarla';
  }

  // ---------------------------------------------------------------- Drawing

  const portY = (count, index) => (count === 1 ? H / 2 : index === 0 ? 20 : 56);
  function start(item, out) { const list = outs(item); return [item.x + W, item.y + portY(list.length, list.findIndex(([key]) => key === out))]; }
  const end = (item) => [item.x, item.y + H / 2];
  function curve([x1, y1], [x2, y2]) {
    const bend = Math.max(40, Math.abs(x2 - x1) / 2, x2 < x1 ? 140 : 0);
    return `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
  }

  const midsLayer = el('div', { class: 'bk-wf__mids' });
  nodesLayer.before(midsLayer);

  function paint(item, errors) {
    let box = nodesLayer.querySelector('[data-node="' + item.id + '"]');
    if (!box) {
      box = el('div', { class: 'bk-wf-node', role: 'listitem', 'data-node': item.id }, el('button', { type: 'button', class: 'bk-wf-node__card' }));
      nodesLayer.append(box);
    }
    const type = types[item.type];
    const order = marks?.get(item.id);
    box.className = 'bk-wf-node is-' + type.group + (item.id === selected ? ' is-selected' : '') + (errors && !marks ? ' is-broken' : '') + (order ? ' is-done' : '');
    box.style.transform = `translate(${item.x}px,${item.y}px)`;
    const card = box.firstElementChild;
    card.setAttribute('aria-pressed', String(item.id === selected));
    const list = outs(item);
    const signature = JSON.stringify([item.type, summary(item), errors, order, list.map(([out]) => Boolean(edgeOf(item.id, out)))]);
    if (box.dataset.signature === signature) return;
    box.dataset.signature = signature;
    const state = errors ? 'Falta información' : order ? 'Paso ' + order + ' del recorrido' : '';
    card.replaceChildren(el('span', { class: 'bk-wf-icon is-' + type.group }, icon(type.icon)), el('span', { class: 'bk-wf-node__text' }, el('strong', { text: type.label }), ' ', el('span', { text: summary(item) })), state ? el('span', { class: 'screen-reader-text', text: ' ' + state }) : '');
    while (card.nextSibling) card.nextSibling.remove();
    if (!isTrigger(item)) box.append(el('span', { class: 'bk-wf-port is-in' }));
    list.forEach(([out, label], index) => {
      const y = portY(list.length, index);
      box.append(el('span', { class: 'bk-wf-port is-out', 'data-out': out, top: y - 6, title: 'Arrastra hasta otro paso para conectarlos' }, label ? el('span', { class: 'bk-wf-port__label', text: label }) : null));
      if (!edgeOf(item.id, out)) box.append(el('button', { type: 'button', class: 'bk-wf-add', 'data-add': out, top: y - 13, 'aria-label': label ? 'Agregar un paso cuando es «' + label + '»' : 'Agregar un paso después de «' + type.label + '»' }, icon('plus')));
    });
    if (order || errors) box.append(el('span', { class: 'bk-wf-node__mark', 'aria-hidden': 'true', text: order ? String(order) : '!' }));
  }

  function draw() {
    const wrong = new Map();
    for (const problem of problems) if (problem.node) wrong.set(problem.node, (wrong.get(problem.node) || 0) + 1);
    const focused = document.activeElement;
    for (const item of graph.nodes) paint(item, wrong.get(item.id) || 0);
    for (const box of [...nodesLayer.children]) if (!step(box.dataset.node)) box.remove();
    // The keyboard walks the steps from left to right, as they are read.
    const order = [...graph.nodes].sort((a, b) => a.x - b.x || a.y - b.y).map((item) => item.id);
    if (order.join() !== [...nodesLayer.children].map((box) => box.dataset.node).join()) {
      for (const id of order) nodesLayer.append(nodesLayer.querySelector('[data-node="' + id + '"]'));
      if (nodesLayer.contains(focused)) focused.focus({ preventScroll: true });
    }
    canvas.classList.toggle('is-tested', Boolean(marks));
    drawEdges();
    drawStart();
  }

  function drawEdges(draft = null) {
    const shapes = [];
    const mids = [];
    for (const edge of graph.edges) {
      const from = step(edge.from);
      const to = step(edge.to);
      if (!from || !to) continue;
      const [a, b] = [start(from, edge.out), end(to)];
      const key = edgeKey(edge);
      shapes.push(svg('path', { class: 'bk-wf-edge' + (travelled.has(key) ? ' is-done' : ''), d: curve(a, b) }), svg('path', { class: 'bk-wf-edge__hit', d: curve(a, b), 'data-edge': key }));
      shapes.push(svg('path', { class: 'bk-wf-edge' + (travelled.has(key) ? ' is-done' : ''), d: `M${b[0] - 14} ${b[1] - 5}L${b[0] - 7} ${b[1]}L${b[0] - 14} ${b[1] + 5}` }));
      const tools = el('div', { class: 'bk-wf-mid', 'data-mid': key }, el('button', { type: 'button', class: 'bk-wf-add', tabindex: '-1', 'data-insert': key, title: 'Agregar un paso aquí', 'aria-label': 'Agregar un paso aquí' }, icon('plus')),
        el('button', { type: 'button', class: 'bk-wf-add is-cut', tabindex: '-1', 'data-cut': key, title: 'Quitar la conexión', 'aria-label': 'Quitar la conexión' }, icon('x')));
      tools.style.transform = `translate(${(a[0] + b[0]) / 2 - 26}px,${(a[1] + b[1]) / 2 - 12}px)`;
      mids.push(tools);
    }
    for (const item of graph.nodes) for (const [out] of outs(item)) if (!edgeOf(item.id, out)) { const [x, y] = start(item, out); shapes.push(svg('path', { class: 'bk-wf-stub', d: `M${x} ${y}h38` })); }
    if (draft) shapes.push(svg('path', { class: 'bk-wf-edge is-draft', d: curve(draft.from, draft.to) }));
    edgesLayer.replaceChildren(...shapes);
    if (!draft) midsLayer.replaceChildren(...mids);
  }

  function drawStart() {
    const current = canvas.querySelector('.bk-wf-start');
    if (graph.nodes.length) { current?.remove(); return; }
    if (!current) canvas.append(el('div', { class: 'bk-wf-start' }, el('button', { type: 'button', class: 'button button-primary button-hero', 'data-first': true }, icon('plus'), el('span', { text: 'Elige cómo empieza' })), el('p', { text: 'Por ejemplo, cuando llega un mensaje.' })));
  }

  function place() {
    world.style.transform = `translate(${view.x}px,${view.y}px) scale(${view.z})`;
    canvas.style.backgroundSize = 20 * view.z + 'px ' + 20 * view.z + 'px';
    canvas.style.backgroundPosition = view.x + 'px ' + view.y + 'px';
    part('zoom').textContent = Math.round(view.z * 100) + ' %';
  }

  function zoom(factor, x = canvas.clientWidth / 2, y = canvas.clientHeight / 2) {
    const next = clamp(view.z * factor, 0.3, 1.6);
    view.x = x - ((x - view.x) * next) / view.z;
    view.y = y - ((y - view.y) * next) / view.z;
    view.z = next;
    place();
  }

  function fit() {
    if (!graph.nodes.length) { Object.assign(view, { x: 40, y: 40, z: 1 }); place(); return; }
    const xs = graph.nodes.map((item) => item.x);
    const ys = graph.nodes.map((item) => item.y);
    const [left, top] = [Math.min(...xs), Math.min(...ys)];
    const width = Math.max(...xs) - left + W + 70; // room for the last "+"
    const height = Math.max(...ys) - top + H;
    view.z = clamp(Math.min((canvas.clientWidth - 60) / width, (canvas.clientHeight - 130) / height, 1), 0.3, 1);
    view.x = Math.max(30, (canvas.clientWidth - width * view.z) / 2) - left * view.z;
    view.y = Math.max(60, (canvas.clientHeight - height * view.z) / 2 - 10) - top * view.z;
    place();
  }

  /** First sight: everything when it can be read; otherwise the beginning, at a readable size. */
  function open() {
    fit();
    const first = trigger() || graph.nodes[0];
    if (!first || view.z >= 0.55) return;
    view.z = 0.85;
    view.x = 24 - first.x * view.z;
    view.y = canvas.clientHeight / 3 - first.y * view.z;
    place();
  }

  /** On a phone the panel covers the lower part of the canvas. */
  function covered() {
    const [box, over] = [canvas.getBoundingClientRect(), panel.getBoundingClientRect()];
    return !panel.hidden && over.width > box.width * 0.9 ? Math.max(0, box.bottom - over.top) : 0;
  }

  /** Brings a step into view without changing the zoom. */
  function reveal(item) {
    const [x, y] = [item.x * view.z + view.x, item.y * view.z + view.y];
    const [w, h] = [(W + 70) * view.z, H * view.z];
    const hidden = covered();
    const floor = canvas.clientHeight - (hidden ? hidden + 20 : 60);
    if (x < 20) view.x += 20 - x;
    else if (x + w > canvas.clientWidth - 10) view.x -= x + w - canvas.clientWidth + 10;
    if (y + h > floor) view.y -= y + h - floor;
    else if (y < (hidden ? 14 : 56)) view.y += (hidden ? 14 : 56) - y;
    place();
  }

  let toastTimer = 0;
  function toast(text) {
    const box = part('toast');
    box.textContent = text;
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, 6000);
  }

  // ---------------------------------------------------------------- Editing the graph

  function newId() { let number = graph.nodes.length + 1; while (step('n' + number)) number += 1; return 'n' + number; }
  const defaults = (type) => Object.fromEntries(types[type].fields.map((field) => [field.name, field.default]));
  const taken = (x, y) => graph.nodes.some((item) => Math.abs(item.x - x) < W + 20 && Math.abs(item.y - y) < H + 14);

  function connect(from, out, to) {
    const target = step(to);
    if (!target || from === to) return false;
    if (isTrigger(target)) { toast('El disparador solo puede ir al comienzo.'); return false; }
    if (reaches(to, from)) { toast('Ese paso ya ocurre antes. Conectarlo formaría un ciclo.'); return false; }
    remember();
    graph.edges = graph.edges.filter((edge) => !(edge.from === from && edge.out === out)).concat({ from, out, to });
    changed(true);
    return true;
  }

  function disconnect(key) {
    if (!graph.edges.some((edge) => edgeKey(edge) === key)) return;
    remember();
    graph.edges = graph.edges.filter((edge) => edgeKey(edge) !== key);
    changed(true);
  }

  function addStep(type, where) {
    if (graph.nodes.length >= data.maxNodes) { toast('Una automatización puede tener ' + data.maxNodes + ' pasos como máximo.'); return; }
    remember();
    const item = { id: newId(), type, x: 60, y: 140, config: defaults(type) };
    const first = outs(item)[0][0];
    if (where.edge) {
      const edge = graph.edges.find((candidate) => edgeKey(candidate) === where.edge);
      const next = step(edge.to);
      [item.x, item.y] = [next.x, next.y];
      for (const other of graph.nodes) if (reaches(edge.to, other.id)) other.x += STEP_X;
      graph.edges = graph.edges.filter((candidate) => candidate !== edge).concat({ from: edge.from, out: edge.out, to: item.id }, { from: item.id, out: first, to: edge.to });
    } else {
      const from = where.from && step(where.from);
      const orphan = where.first && graph.nodes.filter((other) => !graph.edges.some((edge) => edge.to === other.id)).sort((a, b) => a.x - b.x)[0];
      if (orphan) {
        if (orphan.x < STEP_X + 60) for (const other of graph.nodes) other.x += STEP_X;
        [item.x, item.y] = [orphan.x - STEP_X, orphan.y];
        graph.edges.push({ from: item.id, out: first, to: orphan.id });
      }
      if (where.x !== undefined) [item.x, item.y] = [snap(where.x), snap(where.y - H / 2)];
      else if (from) [item.x, item.y] = [from.x + STEP_X, snap(from.y + ({ yes: -60, no: 80 }[where.out] || 0))];
      while (taken(item.x, item.y)) item.y += H + 24;
      if (from) graph.edges = graph.edges.filter((edge) => !(edge.from === from.id && edge.out === where.out)).concat({ from: from.id, out: where.out, to: item.id });
    }
    graph.nodes.push(item);
    pick = null;
    selected = item.id;
    mode = 'step';
    changed(true);
    reveal(item);
    focusPanel();
  }

  /** Removing a step in the middle joins what was before with what comes after. */
  function removeStep(id) {
    const item = step(id);
    if (!item) return;
    remember();
    const after = graph.edges.filter((edge) => edge.from === id);
    const next = after.length === 1 ? after[0].to : '';
    graph.edges = graph.edges.filter((edge) => edge.from !== id).map((edge) => (edge.to === id ? { ...edge, to: next } : edge)).filter((edge) => edge.to);
    graph.nodes = graph.nodes.filter((other) => other.id !== id);
    selected = '';
    mode = '';
    changed(true);
    (nodesLayer.querySelector('.bk-wf-node__card') || canvas.querySelector('[data-first]'))?.focus({ preventScroll: true });
    toast('Paso eliminado. Puedes deshacerlo con Ctrl + Z.');
  }

  function duplicateStep(id) {
    const item = step(id);
    if (!item || graph.nodes.length >= data.maxNodes) return;
    remember();
    const copy = { ...item, id: newId(), config: { ...item.config }, y: item.y + H + 24 };
    while (taken(copy.x, copy.y)) copy.y += H + 24;
    graph.nodes.push(copy);
    selected = copy.id;
    changed(true);
    reveal(copy);
  }

  /** One column per level, one row per branch. */
  function tidy() {
    remember();
    const depth = new Map();
    const row = new Map();
    const level = (id, at) => { if (at > graph.nodes.length || (depth.get(id) ?? -1) >= at) return; depth.set(id, at); for (const edge of graph.edges) if (edge.from === id) level(edge.to, at + 1); };
    const assign = (id, at) => {
      row.set(id, at);
      let used = at;
      let first = true;
      for (const [out] of outs(step(id))) {
        const edge = edgeOf(id, out);
        if (!edge || row.has(edge.to)) continue;
        used = assign(edge.to, first ? used : used + 1);
        first = false;
      }
      return used;
    };
    const root0 = trigger();
    let last = -1;
    if (root0) { level(root0.id, 0); last = assign(root0.id, 0); }
    for (const item of graph.nodes) if (!row.has(item.id)) { level(item.id, 1); last = assign(item.id, last + 1); }
    for (const item of graph.nodes) { item.x = 60 + (depth.get(item.id) || 0) * STEP_X; item.y = 60 + row.get(item.id) * 120; }
    changed();
    fit();
  }

  function setField(item, name, value) {
    remember(item.id + ':' + name);
    item.config[name] = value;
    changed();
  }

  function select(id, focus = false) {
    selected = id;
    mode = id ? 'step' : '';
    pick = null;
    clearMarks();
    draw();
    drawPanel();
    if (id) reveal(step(id)); // the panel takes room from the canvas
    if (focus) focusPanel();
  }

  // ---------------------------------------------------------------- Side panel

  const head = (title, help, iconName = '', group = '') => el('div', { class: 'bk-wf-head' }, iconName ? el('span', { class: 'bk-wf-icon is-' + group }, icon(iconName)) : null, el('div', {}, el('h2', { text: title }), help ? el('p', { text: help }) : null),
    el('button', { type: 'button', class: 'bk-wf-close', 'aria-label': 'Cerrar el panel', onclick: closePanel }, icon('x')));
  const option = (value, label, current) => { const node = el('option', { value, text: label }); node.selected = String(value) === String(current); return node; };

  function closePanel() {
    const back = selected;
    select('');
    nodesLayer.querySelector('[data-node="' + back + '"] .bk-wf-node__card')?.focus({ preventScroll: true });
  }

  function focusPanel() {
    const field = panel.querySelector('.bk-wf-fields :is(input, select, textarea), .bk-wf-pick');
    if (matchMedia('(pointer: coarse)').matches || !field) panel.focus({ preventScroll: true });
    else field.focus({ preventScroll: true });
  }

  function drawPanel(keepFocus = false) {
    const before = document.activeElement;
    const id = keepFocus && panel.contains(before) ? before.id : '';
    const caret = id && typeof before.selectionStart === 'number' ? [before.selectionStart, before.selectionEnd] : null;
    const top = panel.scrollTop;
    panel.hidden = !mode;
    panel.replaceChildren(...(mode ? { step: stepPanel, pick: pickPanel, test: testPanel, runs: runsPanel, problems: problemsPanel }[mode]() : []));
    panel.scrollTop = keepFocus ? top : 0;
    const again = id && panel.querySelector('#' + CSS.escape(id));
    if (again) { again.focus({ preventScroll: true }); if (caret && typeof again.selectionStart === 'number') again.setSelectionRange(...caret); }
    fieldProblems();
  }

  /** Wraps a control with its label, help and problem line. */
  function field(name, label, control, help = '') {
    const id = 'wf-f-' + name;
    control.id = id;
    if (help) control.setAttribute('aria-describedby', id + '-h');
    return el('div', { class: 'bk-wf-field', 'data-field': name }, el('label', { for: id, text: label }), control, help ? el('small', { id: id + '-h', text: help }) : null);
  }

  function checkbox(name, label, checked, onchange) {
    const box = el('input', { type: 'checkbox', id: 'wf-f-' + name, onchange: (event) => onchange(event.target.checked) });
    box.checked = Boolean(checked);
    return el('label', { class: 'bk-wf-check', 'data-field': name }, box, el('span', { text: label }));
  }

  function tagInput(item, name) {
    const input = el('input', { type: 'text', maxlength: 40, list: 'wf-tags', autocomplete: 'off', oninput: (event) => setField(item, name, event.target.value) });
    input.value = item.config[name] || '';
    return input;
  }
  const tagList = () => el('datalist', { id: 'wf-tags' }, data.tags.map((tag) => el('option', { value: tag })));

  /** The value of a condition depends on what is being checked. */
  function conditionValue(item) {
    const value = item.config.value;
    if (item.config.check === 'has_tag') return field('value', 'Etiqueta', tagInput(item, 'value'));
    if (item.config.check === 'mode_is') return field('value', 'Quién atiende', el('select', { onchange: (event) => setField(item, 'value', event.target.value) }, Object.entries(data.modes).map(([key, label]) => option(key, label, value))));
    if (item.config.check === 'order_total_over') { const input = el('input', { type: 'number', min: 0, step: 1000, oninput: (event) => setField(item, 'value', event.target.value) }); input.value = value; return field('value', 'Valor en pesos', input); }
    const input = el('input', { type: 'text', oninput: (event) => setField(item, 'value', event.target.value) });
    input.value = value;
    return field('value', 'Palabras', input, 'Sepáralas con comas. Basta con que aparezca una.');
  }

  function textField(item, definition) {
    const area = el('textarea', { rows: definition.name === 'params' ? 3 : 5, maxlength: data.maxText, oninput: (event) => setField(item, definition.name, event.target.value) });
    area.value = item.config[definition.name] || '';
    const box = field(definition.name, definition.label, area, definition.help);
    if (!definition.variables) return box;
    const order = data.orderTriggers.includes(trigger()?.type);
    box.append(el('div', { class: 'bk-wf-vars', role: 'group', 'aria-label': 'Insertar un dato del cliente' }, Object.entries(data.variables).filter(([token]) => order || !data.orderVariables.includes(token)).map(([token, label]) => el('button', { type: 'button', text: '+ ' + label, onclick: () => {
      area.setRangeText('{{' + token + '}}', area.selectionStart, area.selectionEnd, 'end');
      area.focus();
      setField(item, definition.name, area.value);
    } }))));
    return box;
  }

  function control(item, definition) {
    const { name, type } = definition;
    const value = item.config[name];
    if (item.type === 'logic.if' && name === 'value') return conditionValue(item);
    if (type === 'toggle') return checkbox(name, definition.label, value, (checked) => setField(item, name, checked));
    if (type === 'textarea') return textField(item, definition);
    if (type === 'tag') return field(name, definition.label, tagInput(item, name), definition.help);
    if (type === 'number') {
      const input = el('input', { type: 'number', min: definition.min, max: definition.max, oninput: (event) => setField(item, name, Number(event.target.value) || definition.min),
        onchange: (event) => { const safe = clamp(Math.round(Number(event.target.value)) || definition.min, definition.min, definition.max); event.target.value = safe; setField(item, name, safe); } });
      input.value = value;
      return field(name, definition.label, input, definition.help);
    }
    if (type === 'select') {
      return field(name, definition.label, el('select', { onchange: (event) => {
        remember();
        if (item.type === 'logic.if' && name === 'check') item.config.value = event.target.value === 'mode_is' ? 'ai' : '';
        item.config[name] = event.target.value;
        changed(true);
      } }, Object.entries(definition.options).map(([key, label]) => option(key, label, value))), definition.help);
    }
    if (type === 'user') return field(name, definition.label, el('select', { onchange: (event) => setField(item, name, Number(event.target.value)) }, option(0, definition.required ? 'Elige una persona' : 'Sin asignar', value), data.users.map((user) => option(user.id, user.name, value))), definition.help);
    if (type === 'template') {
      const known = data.templates.some((template) => template.id === value);
      return field(name, definition.label, el('select', { onchange: (event) => setField(item, name, event.target.value) }, option('', data.templates.length ? 'Elige una plantilla' : 'Todavía no hay plantillas: tráelas de Meta', value), !known && value ? option(value, value + ' · ya no aparece en Meta', value) : null, data.templates.map((template) => option(template.id, template.label, value))), definition.help);
    }
    const input = el('input', { type: 'text', oninput: (event) => setField(item, name, event.target.value) });
    input.value = value || '';
    return field(name, definition.label, input, definition.help);
  }

  function stepPanel() {
    const item = step(selected);
    if (!item) { mode = ''; panel.hidden = true; return []; }
    const type = types[item.type];
    const fields = el('div', { class: 'bk-wf-fields', onfocusout: (event) => { const name = event.target.closest('[data-field]')?.dataset.field; if (name) { touched.add(item.id + ':' + name); fieldProblems(); } } });
    if (isTrigger(item)) {
      fields.append(field('type', 'Empieza cuando', el('select', { onchange: (event) => { remember(); item.type = event.target.value; item.config = defaults(item.type); changed(); drawPanel(true); } }, Object.entries(types).filter(([, candidate]) => candidate.group === 'trigger').map(([key, candidate]) => option(key, candidate.label, item.type)))));
    }
    for (const definition of type.fields) {
      const hidden = Object.entries(definition.hide_if || {}).some(([name, values]) => values.includes(item.config[name]));
      if (!hidden) fields.append(control(item, definition));
    }
    const next = el('div', { class: 'bk-wf-fields' }, outs(item).map(([out, label]) => {
      const current = edgeOf(item.id, out)?.to || '';
      const choices = graph.nodes.filter((other) => other.id !== item.id && !isTrigger(other) && !reaches(other.id, item.id));
      return field('next-' + out, label ? 'Si es «' + label + '», sigue con' : 'Después sigue con', el('select', { onchange: (event) => (event.target.value ? connect(item.id, out, event.target.value) : disconnect(item.id + ':' + out)) },
        option('', 'Nada: aquí termina', current), choices.map((other) => option(other.id, types[other.type].label + ' · ' + short(summary(other), 40), current))));
    }));
    return [head(type.label, type.help, type.icon, type.group), fields, tagList(), el('h3', { text: 'Conexiones' }), next,
      el('div', { class: 'bk-wf-foot' }, isTrigger(item) ? null : el('button', { type: 'button', class: 'button', onclick: () => duplicateStep(item.id) }, icon('copy'), el('span', { text: 'Duplicar' })),
        el('button', { type: 'button', class: 'button bk-wa-delete', onclick: () => removeStep(item.id) }, icon('trash'), el('span', { text: 'Eliminar paso' })))];
  }

  const GROUPS = { trigger: 'Cómo empieza', logic: 'Decidir y esperar', action: 'Qué hacer' };
  function pickPanel() {
    const groups = pick?.first || !trigger() ? ['trigger'] : ['action', 'logic'];
    const list = el('div', {});
    const fill = (query) => {
      const plain = (text) => text.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '');
      list.replaceChildren(...groups.flatMap((group) => {
        const found = Object.entries(types).filter(([, type]) => type.group === group && plain(type.label + ' ' + type.help).includes(plain(query)));
        return found.length ? [el('h3', { text: GROUPS[group] }), el('ul', { class: 'bk-wf-picks' }, found.map(([key, type]) => el('li', {}, el('button', { type: 'button', class: 'bk-wf-pick', onclick: () => addStep(key, pick || {}) },
          el('span', { class: 'bk-wf-icon is-' + group }, icon(type.icon)), el('span', {}, el('strong', { text: type.label }), el('small', { text: type.help }))))))] : [];
      }));
      if (!list.children.length) list.append(el('p', { class: 'bk-wa-note', text: 'Ningún paso coincide con esa búsqueda.' }));
    };
    fill('');
    const search = el('input', { type: 'search', placeholder: 'Buscar un paso', oninput: (event) => fill(event.target.value) });
    return [head(groups[0] === 'trigger' ? 'Elige cómo empieza' : 'Agregar un paso', ''), groups[0] === 'trigger' ? null : el('div', { class: 'bk-wf-fields' }, field('search', 'Buscar', search)), list].filter(Boolean);
  }

  function problemsPanel() {
    return [head(problems.length ? 'Qué falta' : 'Todo listo', problems.length ? 'Completa esto para poder activarla.' : 'Ya puedes activarla.'),
      el('ul', { class: 'bk-wf-picks' }, problems.map((problem) => el('li', {}, el('button', { type: 'button', class: 'bk-wf-pick', onclick: () => {
        if (!problem.node && !trigger()) { openPicker({ first: true }); return; }
        if (!problem.node) { select(''); if (graph.nodes.length) toast('Usa el botón «+» de un paso para agregar el siguiente.'); return; }
        select(problem.node);
        reveal(step(problem.node));
        const target = panel.querySelector(problem.field ? '[data-field="' + problem.field + '"] :is(input, select, textarea)' : '#wf-f-next-main, #wf-f-next-yes');
        (target || panel).focus({ preventScroll: true });
      } }, el('span', { class: 'bk-wf-icon is-logic' }, icon('alert')), el('span', {}, el('strong', { text: problem.message }), problem.node && step(problem.node) ? el('small', { text: types[step(problem.node).type].label }) : null)))))];
  }

  /** Points out a missing field once it has been visited, or all of them after trying to activate. */
  function fieldProblems() {
    if (mode !== 'step') return;
    for (const box of panel.querySelectorAll('[data-field]')) {
      const problem = problems.find((candidate) => candidate.node === selected && candidate.field === box.dataset.field);
      const visible = problem && (insist || touched.has(selected + ':' + box.dataset.field));
      box.classList.toggle('has-error', Boolean(visible));
      box.querySelector('.is-problem')?.remove();
      const input = box.querySelector('input, select, textarea');
      input?.toggleAttribute('aria-invalid', Boolean(visible));
      if (visible) input.after(el('small', { class: 'is-problem', text: problem.message }));
    }
  }

  // ---------------------------------------------------------------- Test and runs

  function clearMarks() { marks = null; travelled = new Set(); }
  function mark(entries) {
    marks = new Map();
    travelled = new Set();
    entries.forEach((entry, index) => {
      if (!marks.has(entry.node)) marks.set(entry.node, index + 1);
      if (entry.out && edgeOf(entry.node, entry.out)?.to === entries[index + 1]?.node) travelled.add(entry.node + ':' + entry.out);
    });
    draw();
  }

  function testPanel() {
    const kind = trigger()?.type;
    const checks = new Set(graph.nodes.filter((item) => item.type === 'logic.if').map((item) => item.config.check));
    const input = (name, label, type = 'text') => { const node = el('input', { type, oninput: (event) => { sample[name] = type === 'number' ? Number(event.target.value) : event.target.value; } }); node.value = sample[name]; return field(name, label, node); };
    const fields = el('div', { class: 'bk-wf-fields' });
    if (kind === 'trigger.message' || kind === 'trigger.conversation' || checks.has('text_contains')) fields.append(input('text', 'El cliente escribe'));
    fields.append(input('name', 'Nombre del cliente'));
    if (data.orderTriggers.includes(kind)) fields.append(input('order_total', 'Total del pedido, en pesos', 'number'));
    if (checks.has('has_tag')) fields.append(input('tags', 'Etiquetas que ya tiene, separadas con comas'));
    if (checks.has('mode_is')) fields.append(field('mode', 'Quién atiende el chat', el('select', { onchange: (event) => { sample.mode = event.target.value; } }, Object.entries(data.modes).map(([key, label]) => option(key, label, sample.mode)))));
    for (const [name, label] of [['within_hours', 'Estamos en horario de atención'], ['window_open', 'Escribió en las últimas 24 h'], ['is_new', 'Es un cliente nuevo']]) if (checks.has(name)) fields.append(checkbox(name, label, sample[name], (checked) => { sample[name] = checked; }));
    const result = el('div', { 'aria-live': 'polite' });
    const run = el('button', { type: 'button', class: 'button button-primary', onclick: async () => {
      run.disabled = true;
      const asked = JSON.stringify(graph);
      try {
        const { steps } = await call('test', { graph: asked, sample: JSON.stringify(sample) });
        if (asked !== JSON.stringify(graph) || !result.isConnected) return; // it arrived late: the drawing is another one
        mark(steps.filter((entry) => entry.status === 'ok'));
        result.replaceChildren(steps.length ? el('ol', { class: 'bk-wf-path' }, steps.map((entry) => el('li', { class: entry.status === 'ok' ? '' : 'is-stop', text: entry.detail }))) : el('p', { text: 'Agrega un disparador para poder probarla.' }));
      } catch (error) { result.replaceChildren(el('p', { class: 'is-problem', text: error.message })); }
      run.disabled = false;
    } }, icon('play'), el('span', { text: 'Ver qué haría' }));
    return [head('Probar', 'Simula el recorrido con un ejemplo. No envía mensajes ni cambia nada.', 'play', 'action'), fields, el('div', { class: 'bk-wf-foot' }, run), result];
  }

  function runsPanel() {
    const list = el('div', { 'aria-live': 'polite' }, el('p', { class: 'bk-wa-note', text: 'Cargando…' }));
    call('runs', {}).then(({ runs }) => {
      list.replaceChildren(...(runs.length ? runs.map((run) => el('details', { class: 'bk-wf-run', ontoggle: (event) => {
        if (!event.target.open) return;
        for (const other of list.children) if (other !== event.target) other.open = false;
        mark(run.steps);
      } }, el('summary', {}, el('strong', { text: run.who }), el('span', { class: 'bk-badge bk-tone-' + run.tone, text: run.status }), el('small', { text: run.when + (run.next ? ' · ' + run.next : '') })),
        run.edited ? el('p', { class: 'bk-wa-note', text: 'Se guardaron cambios después de esta ejecución: los pasos se muestran como están hoy.' }) : null,
        el('ol', { class: 'bk-wf-path' }, run.steps.map((entry) => el('li', {}, entry.text, el('small', { text: entry.result + ' · ' + entry.time })))),
        run.chat ? el('p', {}, el('a', { href: run.chat, text: 'Abrir el chat' })) : null)) : [el('p', { text: active ? 'Todavía no se ha ejecutado. Aparecerá aquí cuando ocurra lo que la inicia.' : 'Todavía no se ha ejecutado. Actívala para que empiece a trabajar.' })]));
    }).catch((error) => list.replaceChildren(el('p', { class: 'is-problem', text: error.message })));
    return [head('Ejecuciones', 'Las 30 más recientes. Abre una para ver su recorrido en el lienzo.', 'clock', 'action'), list];
  }

  // ---------------------------------------------------------------- Server

  async function call(operation, fields) {
    const body = new FormData();
    for (const [key, value] of Object.entries({ action: 'bakata_bcc_workflow', nonce: data.nonce, operation, workflow_id: data.id, ...fields })) body.append(key, value);
    let response;
    try { response = await fetch(data.ajax, { method: 'POST', body, credentials: 'same-origin' }); } catch { throw new Error('No hay conexión con la tienda. Inténtalo de nuevo.'); }
    const json = await response.json().catch(() => null);
    if (json?.success) return json.data;
    throw new Error(json?.data?.message || (response.status === 403 || response.status === 400 ? 'Tu sesión venció. Abre otra pestaña, inicia sesión y vuelve a guardar.' : 'La tienda no pudo responder. Inténtalo de nuevo.'));
  }

  let checkTimer = 0;
  /** Asks what is missing and refreshes the text version. Never writes. */
  function check() {
    clearTimeout(checkTimer);
    checkTimer = setTimeout(async () => {
      const asked = JSON.stringify(graph);
      try {
        const answer = await call('check', { graph: asked });
        if (asked !== JSON.stringify(graph)) return;
        problems = answer.problems;
        part('outline').innerHTML = answer.outline; // rendered and escaped by the server
        draw();
        fieldProblems();
        if (mode === 'problems') drawPanel();
        showState();
      } catch { /* saving reports the connection problem */ }
    }, 450);
  }

  function adoptStatus(state) {
    active = state.status === 'active';
    part('status').innerHTML = state.badge; // rendered and escaped by the server
  }
  function adopt(state) {
    adoptStatus(state);
    revision = state.revision;
    problems = state.problems;
    part('outline').innerHTML = state.outline;
  }

  let saving = null;
  function save() {
    if (saving) return saving;
    const sent = snapshot();
    showState('Guardando…');
    saving = call('save', { graph: JSON.stringify(graph), name: nameInput.value, revision }).then((state) => {
      adopt(state);
      if (snapshot() === sent) { graph = normalize(state.graph); nameInput.value = state.name; saved = snapshot(); } else saved = sent;
      draw();
      if (mode !== 'test' && mode !== 'runs') drawPanel(true);
      showState();
      if (state.turnedOff) toast('Se guardó y quedó en pausa, porque todavía falta información.');
      return true;
    }).catch((error) => { showState('No se guardó', 'error'); toast(error.message); return false; }).finally(() => { saving = null; });
    return saving;
  }

  async function toggle() {
    const wanted = !active;
    // Turning on saves first, as many times as it takes: what starts working is what is on screen.
    while (wanted && dirty()) if (!(await save())) return;
    try {
      const state = await call(wanted ? 'activate' : 'pause', { revision }); // the server refuses to turn on a drawing this screen does not show
      if (wanted) adopt(state);
      else adoptStatus(state); // pausing says nothing about the drawing, which someone else may have changed
      if (wanted && !active) { insist = true; selected = ''; mode = 'problems'; toast('Todavía no se puede activar: falta información.'); } else toast(active ? 'Automatización activa. Empieza a trabajar desde ahora.' : 'Automatización en pausa. Se cancelaron sus ejecuciones pendientes.');
      draw();
      if (mode === 'problems') drawPanel();
      showState();
    } catch (error) { toast(error.message); }
  }

  // ---------------------------------------------------------------- Pointer: pan, zoom, move and connect

  const pointers = new Map();
  let gesture = null;
  let swallow = false;
  const local = (event) => { const box = canvas.getBoundingClientRect(); return [event.clientX - box.left, event.clientY - box.top]; };
  const inWorld = (event) => { const [x, y] = local(event); return [(x - view.x) / view.z, (y - view.y) / view.z]; };
  const under = (event) => document.elementFromPoint(event.clientX, event.clientY)?.closest('.bk-wf-node')?.dataset.node || '';
  function spread() { const [a, b] = [...pointers.values()]; const [ax, ay] = local(a); const [bx, by] = local(b); return { size: Math.hypot(ax - bx, ay - by), x: (ax + bx) / 2, y: (ay + by) / 2 }; }

  canvas.addEventListener('pointerdown', (event) => {
    swallow = false;
    if (event.button > 1 || event.target.closest('.bk-wf__zoom, .bk-wf__problems, .bk-wf__toast, .bk-wf-mid, .bk-wf-start .button')) return;
    pointers.set(event.pointerId, event);
    if (pointers.size === 2) { gesture = { kind: 'pinch', ...spread() }; return; }
    const base = { sx: event.clientX, sy: event.clientY, moved: false, target: event.target };
    const box = event.target.closest('.bk-wf-node');
    const port = event.target.closest('[data-out], [data-add]');
    if (event.button === 0 && box && port) gesture = { ...base, kind: 'connect', from: box.dataset.node, out: port.dataset.out ?? port.dataset.add };
    else if (event.button === 0 && box) { const item = step(box.dataset.node); gesture = { ...base, kind: 'node', item, x: item.x, y: item.y }; }
    else { gesture = { ...base, kind: 'pan', x: view.x, y: view.y }; if (event.button === 1) event.preventDefault(); }
  });

  canvas.addEventListener('pointermove', (event) => {
    if (!pointers.has(event.pointerId)) {
      const key = event.target.dataset?.edge;
      if (key || !event.target.closest?.('.bk-wf-mid')) for (const tools of midsLayer.children) tools.classList.toggle('is-on', tools.dataset.mid === key);
      return;
    }
    pointers.set(event.pointerId, event);
    if (!gesture) return;
    if (gesture.kind === 'pinch') {
      if (pointers.size < 2) return;
      const now = spread();
      view.x += now.x - gesture.x;
      view.y += now.y - gesture.y;
      zoom(now.size / (gesture.size || 1), now.x, now.y);
      Object.assign(gesture, now, { moved: true });
      return;
    }
    const [dx, dy] = [event.clientX - gesture.sx, event.clientY - gesture.sy];
    if (!gesture.moved) {
      if (Math.hypot(dx, dy) < 5) return;
      gesture.moved = true;
      canvas.setPointerCapture(event.pointerId);
      if (gesture.kind === 'pan') canvas.classList.add('is-panning');
      if (gesture.kind === 'node') { remember(); nodesLayer.querySelector('[data-node="' + gesture.item.id + '"]').classList.add('is-dragging'); }
    }
    if (gesture.kind === 'pan') { view.x = gesture.x + dx; view.y = gesture.y + dy; place(); }
    else if (gesture.kind === 'node') {
      const { item } = gesture;
      [item.x, item.y] = [snap(gesture.x + dx / view.z), snap(gesture.y + dy / view.z)];
      nodesLayer.querySelector('[data-node="' + item.id + '"]').style.transform = `translate(${item.x}px,${item.y}px)`;
      drawEdges();
    } else {
      const target = under(event);
      for (const box of nodesLayer.children) box.classList.toggle('is-target', box.dataset.node === target && target !== gesture.from);
      drawEdges({ from: start(step(gesture.from), gesture.out), to: inWorld(event) });
    }
  });

  function release(event) {
    pointers.delete(event.pointerId);
    const done = gesture;
    if (!done || (done.kind === 'pinch' && pointers.size)) return;
    gesture = null;
    canvas.classList.remove('is-panning');
    swallow = done.moved;
    if (!done.moved && event.type === 'pointerup' && event.pointerType === 'touch') { tapped = true; press(done.target); return; }
    if (!done.moved || event.type === 'pointercancel') { if (done.moved) draw(); return; }
    if (done.kind === 'node') changed();
    if (done.kind !== 'connect') return;
    const target = under(event);
    draw();
    if (target && target !== done.from) connect(done.from, done.out, target);
    else if (!target) { const [x, y] = inWorld(event); openPicker({ from: done.from, out: done.out, x, y }); }
  }
  // After a quick drag the browser may keep the next tap to itself and never send its click, so taps are attended on
  // release. Cancelling "touchend" then avoids a late click on whatever the panel put under the finger.
  let tapped = false;
  canvas.addEventListener('touchend', (event) => { if (tapped) { event.preventDefault(); tapped = false; } }, { passive: false });
  canvas.addEventListener('pointerup', release);
  canvas.addEventListener('pointercancel', release);

  canvas.addEventListener('wheel', (event) => {
    event.preventDefault();
    if (event.ctrlKey || event.metaKey) { zoom(Math.exp(-event.deltaY / 300), ...local(event)); return; }
    view.x -= event.shiftKey && !event.deltaX ? event.deltaY : event.deltaX;
    view.y -= event.shiftKey ? 0 : event.deltaY;
    place();
  }, { passive: false });

  function openPicker(where) {
    pick = where;
    selected = where.from || '';
    mode = 'pick';
    clearMarks();
    draw();
    drawPanel();
    focusPanel();
  }

  function press(target) {
    const find = (selector) => target.closest(selector);
    const box = find('.bk-wf-node');
    if (find('[data-first]')) openPicker({ first: true });
    else if (find('[data-add]')) openPicker({ from: box.dataset.node, out: find('[data-add]').dataset.add });
    else if (find('[data-insert]')) openPicker({ edge: find('[data-insert]').dataset.insert });
    else if (find('[data-cut]')) disconnect(find('[data-cut]').dataset.cut);
    else if (target.dataset?.edge) for (const tools of midsLayer.children) tools.classList.toggle('is-on', tools.dataset.mid === target.dataset.edge);
    else if (box) select(box.dataset.node);
    else if (!find('.bk-wf__zoom, .bk-wf__problems, .bk-wf__toast') && mode !== 'test' && mode !== 'runs') select('');
  }
  canvas.addEventListener('click', (event) => { if (swallow) swallow = false; else press(event.target); });
  // Focusing a step outside the visible area must move the view, not scroll the clipped box. Only for the keyboard:
  // moving the canvas while a finger or the mouse is on it would make the tap land somewhere else.
  canvas.addEventListener('scroll', () => canvas.scrollTo(0, 0));
  nodesLayer.addEventListener('focusin', (event) => { const item = step(event.target.closest('.bk-wf-node')?.dataset.node); if (item && !gesture && event.target.matches(':focus-visible')) reveal(item); });

  // ---------------------------------------------------------------- Buttons and keyboard

  const ACTIONS = {
    undo: () => travel(undo, redo), redo: () => travel(redo, undo), save, toggle, fit, tidy, 'zoom-in': () => zoom(1.2), 'zoom-out': () => zoom(1 / 1.2),
    test: () => { selected = ''; mode = 'test'; clearMarks(); draw(); drawPanel(); fit(); focusPanel(); }, // the whole path has to be in sight
    runs: () => { selected = ''; mode = 'runs'; clearMarks(); draw(); drawPanel(); fit(); panel.focus({ preventScroll: true }); },
    problems: () => { selected = ''; mode = 'problems'; draw(); drawPanel(); panel.focus({ preventScroll: true }); },
  };
  root.addEventListener('click', (event) => { const button = event.target.closest('[data-wf-do]'); if (button) ACTIONS[button.dataset.wfDo]?.(); });

  // On the document: after dragging, the focus may be on the page itself and Ctrl + S must still save.
  document.addEventListener('keydown', (event) => {
    if (event.target !== document.body && !root.contains(event.target)) return;
    const typing = event.target.matches('input, textarea, select');
    const command = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    if (command && key === 's') { event.preventDefault(); if (dirty()) save(); return; }
    if (command && !typing && (key === 'z' || key === 'y')) { event.preventDefault(); if (key === 'y' || event.shiftKey) travel(redo, undo); else travel(undo, redo); return; }
    if (event.key === 'Escape' && mode) { event.preventDefault(); closePanel(); return; }
    const card = event.target.closest('.bk-wf-node__card');
    if (!card) return;
    const item = step(card.parentElement.dataset.node);
    const move = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] }[key];
    if (move) {
      event.preventDefault();
      remember('move:' + item.id);
      const size = event.shiftKey ? 50 : GRID;
      [item.x, item.y] = [snap(item.x + move[0] * size), snap(item.y + move[1] * size)];
      changed();
      reveal(item);
    } else if (key === 'delete' || key === 'backspace') { event.preventDefault(); removeStep(item.id); }
    else if (key === 'enter' || key === ' ') { event.preventDefault(); select(item.id, true); }
  });

  nameInput.addEventListener('input', () => showState());
  window.addEventListener('beforeunload', (event) => { if (dirty()) event.preventDefault(); });
  window.addEventListener('resize', place);

  root.querySelector('.bk-wf__outline').open = false; // open only for whoever cannot use the canvas
  draw();
  if (data.notice) toast(data.notice);
  if (data.insist && problems.length) { insist = true; mode = 'problems'; drawPanel(); }
  showState();
  requestAnimationFrame(open);
})();
