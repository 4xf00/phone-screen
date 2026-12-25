/* phoen-screen editor.
 *
 * The preview image comes from /api/preview, which renders with the same
 * renderer/render.py the device daemon uses, so what you see here is what
 * lands on the panel.
 */

const SIZE = { portrait: [1080, 2160], landscape: [2160, 1080] };

let state = {
  orientation: 'portrait',
  layout: null,
  selected: null,
  boxes: [],
};

const $ = (s) => document.querySelector(s);
const preview = $('#preview');
const overlay = $('#overlay');
const listEl = $('#element-list');
const propsEl = $('#props');
const statusEl = $('#status');

/* ---------- data ---------- */

async function loadLayout() {
  const r = await fetch('/api/layout');
  state.layout = await r.json();
  if (!state.layout.portrait) state.layout.portrait = { elements: [] };
  if (!state.layout.landscape) state.layout.landscape = { elements: [] };
}

function elements() {
  const sec = state.layout[state.orientation];
  if (!sec.elements) sec.elements = [];
  return sec.elements;
}

/* ---------- preview ---------- */

let previewTimer = null;

function schedulePreview(delay = 120) {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(refreshPreview, delay);
}

async function refreshPreview() {
  const payload = encodeURIComponent(JSON.stringify(state.layout));
  const url = `/api/preview?orientation=${state.orientation}&layout=${payload}&with_boxes=1`;
  const t0 = performance.now();
  try {
    const res = await fetch(url);
    const buf = await res.arrayBuffer();
    const bytes = new Uint8Array(buf);
    // the server sends the PNG, a newline, then a JSON trailer with the
    // element boxes computed by the shared renderer
    let split = -1;
    for (let i = bytes.length - 1; i >= 0 && i > bytes.length - 4096; i--) {
      if (bytes[i] === 10) { split = i; break; }
    }
    let boxes = [];
    if (split > 0) {
      try {
        boxes = JSON.parse(new TextDecoder().decode(bytes.slice(split + 1))).boxes || [];
      } catch (e) { boxes = []; }
      state.boxes = boxes;
    }
    const blob = new Blob([bytes.slice(0, split > 0 ? split : bytes.length)],
                          { type: 'image/png' });
    preview.src = URL.createObjectURL(blob);
    preview.onload = layoutOverlay;
    setStatus('渲染 ' + Math.round(performance.now() - t0) + 'ms');
  } catch (e) {
    setStatus('预览失败: ' + e.message, 'err');
  }
}

/* ---------- element list ---------- */

const TYPE_LABEL = { digits: '数字', text: '文本', rect: '矩形' };

function renderList() {
  listEl.innerHTML = '';
  const els = elements();
  if (!els.length) {
    const li = document.createElement('li');
    li.className = 'empty';
    li.textContent = '还没有元素';
    listEl.appendChild(li);
    return;
  }
  els.forEach((el, i) => {
    const li = document.createElement('li');
    li.className = el.id === state.selected ? 'sel' : '';
    const tag = document.createElement('span');
    tag.className = 'tag ' + el.type;
    tag.textContent = TYPE_LABEL[el.type] || el.type;
    const name = document.createElement('span');
    name.className = 'name';
    name.textContent = el.value || el.id;
    li.append(tag, name);
    li.onclick = () => { state.selected = el.id; renderList(); renderProps(); layoutOverlay(); };
    listEl.appendChild(li);
  });
}

/* ---------- properties ---------- */

function current() {
  return elements().find((e) => e.id === state.selected) || null;
}

function field(label, node) {
  const d = document.createElement('div');
  d.className = 'field';
  const l = document.createElement('label');
  l.textContent = label;
  d.append(l, node);
  return d;
}

function numInput(el, key, min, max, step = 1) {
  const i = document.createElement('input');
  i.type = 'number';
  i.value = el[key] ?? 0;
  if (min !== undefined) i.min = min;
  if (max !== undefined) i.max = max;
  i.step = step;
  i.oninput = () => { el[key] = Number(i.value); commit(); };
  return i;
}

function textInput(el, key) {
  const i = document.createElement('input');
  i.type = 'text';
  i.value = el[key] ?? '';
  i.oninput = () => { el[key] = i.value; commit(); };
  return i;
}

function colorInput(el, key) {
  const i = document.createElement('input');
  i.type = 'color';
  i.value = el[key] || '#ffffff';
  i.oninput = () => { el[key] = i.value; commit(); };
  return i;
}

function selectInput(el, key, options) {
  const s = document.createElement('select');
  options.forEach(([v, label]) => {
    const o = document.createElement('option');
    o.value = v; o.textContent = label;
    if (el[key] === v) o.selected = true;
    s.appendChild(o);
  });
  s.onchange = () => { el[key] = s.value; commit(); };
  return s;
}

function renderProps() {
  propsEl.innerHTML = '';
  const el = current();
  if (!el) {
    const d = document.createElement('div');
    d.className = 'empty';
    d.textContent = '选择一个元素';
    propsEl.appendChild(d);
    return;
  }
  propsEl.appendChild(field('内容 / 变量', textInput(el, 'value')));

  const row = document.createElement('div');
  row.className = 'field row';
  const a = document.createElement('div');
  a.appendChild(field('X', numInput(el, 'x', 0, 4000)));
  const b = document.createElement('div');
  b.appendChild(field('Y', numInput(el, 'y', 0, 4000)));
  row.append(a, b);
  propsEl.appendChild(row);

  propsEl.appendChild(field('颜色', colorInput(el, 'color')));

  if (el.type === 'digits') {
    propsEl.appendChild(field('高度 (px)', numInput(el, 'height', 40, 2000)));
    propsEl.appendChild(field('冒号颜色', colorInput(el, 'accent')));
  } else if (el.type === 'text') {
    propsEl.appendChild(field('字号', numInput(el, 'size', 8, 400)));
    propsEl.appendChild(field('对齐', selectInput(el, 'align',
      [['center', '居中'], ['left', '左'], ['right', '右']])));
    propsEl.appendChild(field('字体', selectInput(el, 'font',
      [['sans', '无衬线'], ['bold', '粗体'], ['mono', '等宽'], ['cjk', '中文']])));
  } else if (el.type === 'rect') {
    const r = document.createElement('div');
    r.className = 'field row';
    const a = document.createElement('div');
    a.appendChild(field('宽', numInput(el, 'w', 1, 4000)));
    const b = document.createElement('div');
    b.appendChild(field('高', numInput(el, 'h', 1, 400)));
    r.append(a, b);
    propsEl.appendChild(r);
  }

  const del = document.createElement('button');
  del.className = 'danger';
  del.textContent = '删除元素';
  del.onclick = () => {
    const arr = elements();
    const i = arr.findIndex((e) => e.id === el.id);
    if (i >= 0) arr.splice(i, 1);
    state.selected = null;
    commit();
  };
  const wrap = document.createElement('div');
  wrap.className = 'field';
  wrap.appendChild(del);
  propsEl.appendChild(wrap);
}

function commit() {
  renderList();
  schedulePreview();
  localSave();
}

function localSave() {
  try { localStorage.setItem('phoen-layout', JSON.stringify(state.layout)); } catch (e) {}
}

/* ---------- overlay: click + drag ---------- */

/* Bounding boxes come from the renderer's own metrics, so the overlay
 * matches the artwork exactly. The preview image is the source of truth
 * for pixels; the overlay only needs to hit the right element. */

function approxBox(el) {
  const [W, H] = SIZE[state.orientation];
  if (el.type === 'digits') {
    const text = el.value.replace(/\{[^}]+\}/g, '88:88');
    const n = text.length;
    const h = el.height || 700;
    const maxw = el.max_width || Math.round(W * 0.92);
    // mirror renderer.digits_metrics: ink width per char
    const ratio = 0.56, stroke = 0.11, gapR = 0.08, colonR = 0.16;
    let w = Math.round(h * ratio);
    let t = Math.max(4, Math.round(h * stroke));
    let gap = Math.max(4, Math.round(h * gapR));
    let cw = Math.round(h * colonR);
    let total = 0;
    for (const ch of text) {
      if (ch === ':') { total += cw - Math.floor(cw/3) - Math.floor(cw/3); }
      else {
        const segs = {0:'abcdef',1:'bc',2:'abged',3:'abgcd',4:'fgbc',5:'afgcd',6:'afgecd',7:'abc',8:'abcdefg',9:'abcdfg'}[ch] || '';
        let l = 0, r = 0;
        if (segs.includes('e')||segs.includes('f')) l = 0;
        else if (segs.includes('a')||segs.includes('d')||segs.includes('g')) l = t;
        else l = w - t;
        if (segs.includes('b')||segs.includes('c')) r = w;
        else r = w - t;
        total += r - l;
      }
    }
    total += gap * Math.max(0, text.length - 1);
    if (total > maxw) {
      const k = maxw / total;
      h = Math.max(24, Math.round(h * k));
      total = maxw;
    }
    return [el.x - total / 2, el.y, total, h];
  }
  if (el.type === 'rect') {
    const w = el.w || 800;
    const x = el.align === 'center' ? el.x - w / 2 : el.x;
    return [x, el.y, w, el.h || 4];
  }
  const s = el.size || 48;
  const len = Math.max(1, (el.value || '').length) * s * 0.62;
  const x = el.align === 'center' ? el.x - len / 2
          : el.align === 'right' ? el.x - len : el.x;
  return [x, el.y - s * 0.7, len, s * 1.4];
}

function layoutOverlay() {
  overlay.innerHTML = '';
  const [W, H] = SIZE[state.orientation];
  const rect = preview.getBoundingClientRect();
  if (!rect.width) return;
  // the overlay is positioned over the stage-wrap, but the artwork is the
  // <img>; align the overlay to the image and scale by the image's ratio
  const scale = rect.width / W;
  const wrapRect = overlay.parentElement.getBoundingClientRect();
  overlay.style.left = (rect.left - wrapRect.left) + 'px';
  overlay.style.top = (rect.top - wrapRect.top) + 'px';
  overlay.style.width = rect.width + 'px';
  overlay.style.height = rect.height + 'px';

  // boxes come from the server, computed by the shared renderer
  const byId = {};
  (state.boxes || []).forEach((b) => { byId[b.id] = b.box; });

  elements().forEach((el) => {
    const box = byId[el.id] || approxBox(el);
    const [x, y, w, h] = box;
    const d = document.createElement('div');
    d.className = 'box' + (el.id === state.selected ? ' sel' : '');
    d.style.left = (x * scale) + 'px';
    d.style.top = (y * scale) + 'px';
    d.style.width = (w * scale) + 'px';
    d.style.height = (h * scale) + 'px';
    d.dataset.id = el.id;

    const handle = document.createElement('div');
    handle.className = 'handle';
    d.appendChild(handle);

    d.addEventListener('pointerdown', (ev) => startDrag(ev, el, scale));
    overlay.appendChild(d);
  });
}

function startDrag(ev, el, scale) {
  ev.preventDefault();
  state.selected = el.id;
  renderList();
  renderProps();
  const box = ev.target.closest('.box');
  const isResize = ev.target.classList.contains('handle');
  const startX = ev.clientX, startY = ev.clientY;
  const origX = el.x, origY = el.y;
  const origH = el.height || 0;
  const origSize = el.size || 0;

  function move(e) {
    const dx = (e.clientX - startX) / scale;
    const dy = (e.clientY - startY) / scale;
    if (isResize) {
      if (el.type === 'digits') el.height = Math.max(40, origH + dy);
      else if (el.type === 'text') el.size = Math.max(8, origSize + dy * 0.6);
    } else {
      el.x = Math.round(origX + dx);
      el.y = Math.round(origY + dy);
    }
    layoutOverlay();
  }
  function up() {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    commit();
  }
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
}

/* ---------- add elements ---------- */

function addElement(type) {
  const arr = elements();
  const [W, H] = SIZE[state.orientation];
  const id = 'el' + Date.now().toString(36);
  let el;
  if (type === 'digits') {
    el = { id, type: 'digits', value: '{HH}:{MM}', x: W / 2, y: Math.round(H * 0.3),
           height: 700, color: '#e8f0ff', accent: '#ffb04a', align: 'center',
           weight: 700, font: 'sans' };
  } else if (type === 'text') {
    el = { id, type: 'text', value: '{SS}  {DATE}  {BATT}', x: W / 2,
           y: Math.round(H * 0.85), size: 48, color: '#a8b8ce',
           align: 'center', font: 'sans' };
  } else {
    el = { id, type: 'rect', value: '', x: W / 2, y: Math.round(H * 0.8),
           w: 800, h: 4, color: '#202a38', align: 'center' };
  }
  arr.push(el);
  state.selected = id;
  commit();
}

/* ---------- status / sync ---------- */

function setStatus(text, cls) {
  statusEl.textContent = text;
  statusEl.className = 'status' + (cls ? ' ' + cls : '');
}

async function refreshStatus() {
  try {
    const r = await fetch('/api/status');
    const j = await r.json();
    const lines = (j.raw || '').split('\n').filter(Boolean);
    const active = lines[0] || '?';
    const bright = lines[1] || '';
    const lux = lines[2] || '';
    setStatus(`${active} · ${bright} · ${lux}`, j.ok && active === 'active' ? 'ok' : 'err');
  } catch (e) {
    setStatus('设备离线', 'err');
  }
}

async function sync() {
  setStatus('同步中…');
  const btn = $('#btn-sync');
  btn.disabled = true;
  try {
    const r = await fetch('/api/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(state.layout),
    });
    const j = await r.json();
    if (j.ok) setStatus('已同步', 'ok');
    else setStatus('同步失败: ' + (j.stderr || j.stdout || ''), 'err');
  } catch (e) {
    setStatus('同步异常: ' + e.message, 'err');
  }
  btn.disabled = false;
  refreshStatus();
}

/* ---------- wiring ---------- */

$('#orient-switch').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  state.orientation = b.dataset.orient;
  [...$('#orient-switch').children].forEach((c) =>
    c.classList.toggle('active', c === b));
  state.selected = null;
  renderList();
  renderProps();
  refreshPreview();
});

document.querySelectorAll('[data-add]').forEach((b) =>
  b.onclick = () => addElement(b.dataset.add));

$('#btn-sync').onclick = sync;
$('#btn-preview-refresh').onclick = refreshPreview;
window.addEventListener('resize', layoutOverlay);

(async function init() {
  const saved = localStorage.getItem('phoen-layout');
  if (saved) {
    try { state.layout = JSON.parse(saved); } catch (e) { await loadLayout(); }
  } else {
    await loadLayout();
  }
  if (!state.layout.portrait) state.layout.portrait = { elements: [] };
  if (!state.layout.landscape) state.layout.landscape = { elements: [] };
  renderList();
  renderProps();
  refreshPreview();
  refreshStatus();
  setInterval(refreshStatus, 10000);
})();
