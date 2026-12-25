/* phoen-screen studio editor (multi-screen + calendar + clock styles).
 *
 * The preview image comes from POST /api/preview, rendered by the exact
 * renderer/render.py that runs on vince, so what you design here matches
 * the panel pixel-for-pixel.
 */

const SIZE = { portrait: [1080, 2160], landscape: [2160, 1080] };
const SAFE_MARGIN = 28; // matches daemon.py SHIFT_RANGE
const STORAGE_KEY = 'phoen-layout-v7';

const SWATCHES_FG = [
  '#edf3ff', '#f4f6fa', '#ffb04a', '#ff8c42',
  '#e63946', '#f5b82e', '#5ce1e6', '#7ce0b3',
  '#9be7ff', '#ff6b6b', '#ffd166', '#9ba8be',
];
const SWATCHES_BG = [
  '#000000', '#06080d', '#090a0d', '#0d0f12',
  '#0e141f', '#10151f', '#171b23', '#202b3e',
];

const TYPE_LABEL = {
  digits: '数字',
  analog: '表盘',
  calendar: '日历',
  weather: '天气',
  agents: '额度',
  music: '音乐',
  progress: '进度',
  text: '文本',
  rect: '形状',
};

const DIGIT_STYLE_OPTS = [
  ['bevel', '倒角七段'],
  ['rounded', '圆润 LED'],
  ['flip', '机械翻页'],
  ['matrix', '点阵屏'],
  ['minimal', '极简数字'],
  ['outline', '霓虹灯管'],
];

const ANALOG_STYLE_OPTS = [
  ['swiss', '瑞士铁路'],
  ['braun', '博朗经典'],
  ['chronograph', '飞行仪表'],
  ['minimal', '极简点阵'],
];

const CALENDAR_STYLE_OPTS = [
  ['card', '卡片月历'],
  ['minimal', '极简无框'],
  ['editorial', '杂志分栏'],
];

const CALENDAR_HI_OPTS = [
  ['circle', '实心圆'],
  ['pill', '胶囊块'],
  ['ring', '空心环'],
];

const WEATHER_MODE_OPTS = [
  ['full', '完整看板'],
  ['current', '当前天气'],
  ['forecast', '一周预报'],
];

const WEATHER_STYLE_OPTS = [
  ['card', '卡片质感'],
  ['minimal', '极简无框'],
  ['glass', '半透磨砂'],
];

const MUSIC_STYLE_OPTS = [
  ['vinyl', '黑胶唱盘'],
  ['card', '专辑卡片'],
  ['minimal', '极简声波'],
];

const QUICK_CITIES = [
  ['北京', 39.9042, 116.4074],
  ['上海', 31.2304, 121.4737],
  ['广州', 23.1291, 113.2644],
  ['深圳', 22.5431, 114.0579],
  ['杭州', 30.2741, 120.1551],
  ['成都', 30.5728, 104.0668],
];

const COLON_STYLE_OPTS = [
  ['dots', '圆点'],
  ['bars', '竖条'],
  ['diamonds', '菱形'],
  ['none', '隐藏'],
];

const PROGRESS_SHAPE_OPTS = [
  ['bar', '进度条'],
  ['ring', '圆环'],
  ['dots', '点阵条'],
];

const PROGRESS_SOURCE_OPTS = [
  ['seconds', '秒进度'],
  ['minutes', '分进度'],
  ['day', '今日进度'],
  ['battery', '电量'],
];

const BG_STYLE_OPTS = [
  ['solid', '纯色'],
  ['linear', '线性渐变'],
  ['radial', '径向光晕'],
  ['vignette', '暗角'],
];

const TOKEN_CHIPS = [
  '{HH}:{MM}', '{HH}', '{MM}', '{SS}', '{DATE}',
  '{DATE_CN}', '{YEAR}', '{MONTH}', '{DAY}',
  '{WEEK}', '{WEEK_EN}', '{WEEK_NUM}', '{BATT}',
  '{TEMP}', '{WEATHER}', '{CITY}',
];

let state = {
  orientation: 'portrait',
  layout: null,
  screenIndex: 0,
  presets: [],
  templates: [],
  activePresetId: null,
  selected: null,
  boxes: [],
  // Simulator & view
  liveTick: false,
  simTime: '18:40:24',
  simBattery: 82,
  showBezel: true,
  showGuides: true,
  showSafe: false,
  // Undo / Redo
  history: [],
  historyIdx: -1,
};

const $ = (s) => document.querySelector(s);
const preview = $('#preview');
const overlay = $('#overlay');
const snapGuidesEl = $('#snap-guides');
const dragHud = $('#drag-hud');
const quickBar = $('#quick-bar');
const listEl = $('#element-list');
const propsEl = $('#props');
const canvasPropsEl = $('#canvas-props');
const presetGridEl = $('#preset-grid');
const templateGridEl = $('#template-grid');
const screenTabsEl = $('#screen-tabs');
const addScreenMenuEl = $('#add-screen-menu');
const statusEl = $('#status');
const renderMsEl = $('#render-ms');
const bezelEl = $('#phone-bezel');
const toastEl = $('#toast');

let prevObjectUrl = null;
let previewTimer = null;
let previewAbort = null;
let tickTimer = null;
let toastTimer = null;

/* ---------- Helpers ---------- */

function clone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function screens() {
  ensureLayoutShape();
  return state.layout.screens;
}

function activeScreen() {
  const arr = screens();
  state.screenIndex = Math.max(0, Math.min(arr.length - 1, state.screenIndex));
  return arr[state.screenIndex];
}

function section() {
  const scr = activeScreen();
  if (!scr[state.orientation]) {
    scr[state.orientation] = {
      background: '#06080d',
      background_style: 'solid',
      background_end: '#0f1624',
      elements: [],
    };
  }
  return scr[state.orientation];
}

function elements() {
  const sec = section();
  if (!sec.elements) sec.elements = [];
  return sec.elements;
}

function current() {
  return elements().find((e) => e.id === state.selected) || null;
}

function showToast(msg, cls = '') {
  toastEl.textContent = msg;
  toastEl.className = 'toast' + (cls ? ' ' + cls : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.add('hidden'), 2400);
}

/* ---------- History (Undo / Redo) ---------- */

function pushHistory() {
  const snap = JSON.stringify({ layout: state.layout, screenIndex: state.screenIndex });
  if (state.history[state.historyIdx] === snap) return;
  state.history = state.history.slice(0, state.historyIdx + 1);
  state.history.push(snap);
  if (state.history.length > 60) state.history.shift();
  state.historyIdx = state.history.length - 1;
  updateUndoButtons();
}

function updateUndoButtons() {
  $('#btn-undo').disabled = state.historyIdx <= 0;
  $('#btn-redo').disabled = state.historyIdx >= state.history.length - 1;
}

function undo() {
  if (state.historyIdx <= 0) return;
  state.historyIdx -= 1;
  const snap = JSON.parse(state.history[state.historyIdx]);
  state.layout = snap.layout;
  state.screenIndex = snap.screenIndex ?? 0;
  ensureLayoutShape();
  if (!current()) state.selected = null;
  updateUndoButtons();
  refreshAll(false);
  showToast('已撤销');
}

function redo() {
  if (state.historyIdx >= state.history.length - 1) return;
  state.historyIdx += 1;
  const snap = JSON.parse(state.history[state.historyIdx]);
  state.layout = snap.layout;
  state.screenIndex = snap.screenIndex ?? 0;
  ensureLayoutShape();
  if (!current()) state.selected = null;
  updateUndoButtons();
  refreshAll(false);
  showToast('已重做');
}

/* ---------- Data & Preview ---------- */

async function loadServerLayout() {
  const r = await fetch('/api/layout');
  state.layout = await r.json();
  ensureLayoutShape();
  state.screenIndex = state.layout.active_screen || 0;
}

async function loadPresetsAndTemplates() {
  try {
    const [r1, r2] = await Promise.all([
      fetch('/api/presets'),
      fetch('/api/screen-templates'),
    ]);
    state.presets = await r1.json();
    state.templates = await r2.json();
  } catch (e) {
    state.presets = [];
    state.templates = [];
  }
}

function ensureLayoutShape() {
  if (!state.layout) state.layout = {};
  if (!Array.isArray(state.layout.screens) || !state.layout.screens.length) {
    state.layout.screens = [{
      id: 'clock',
      name: '主时钟',
      portrait: state.layout.portrait || { background: '#06080d', elements: [] },
      landscape: state.layout.landscape || { background: '#06080d', elements: [] },
    }];
    delete state.layout.portrait;
    delete state.layout.landscape;
  }
  state.layout.screens.forEach((s, idx) => {
    if (!s.id) s.id = 'screen' + (idx + 1);
    if (!s.name) s.name = idx === 0 ? '主时钟' : ('第 ' + (idx + 1) + ' 屏');
    if (s.refresh_seconds === undefined) s.refresh_seconds = 0;
    for (const o of ['portrait', 'landscape']) {
      if (!s[o]) s[o] = { background: '#06080d', elements: [] };
      if (!s[o].elements) s[o].elements = [];
    }
  });
  if (state.layout.page_indicator === undefined) state.layout.page_indicator = true;
  if (state.layout.auto_home_seconds === undefined) state.layout.auto_home_seconds = 300;
  if (!state.layout.brightness) {
    state.layout.brightness = {
      auto: true,
      min_ratio: 0,
      touch_boost_ratio: 0.7,
      touch_boost_seconds: 120,
      curve: [[0, 0], [1, 0.1], [3, 0.25], [6, 0.45], [10, 0.7], [18, 1]],
    };
  }
  if (state.layout.brightness.touch_boost_ratio === undefined) {
    state.layout.brightness.touch_boost_ratio = 0.7;
  }
  if (state.layout.brightness.touch_boost_seconds === undefined) {
    state.layout.brightness.touch_boost_seconds = 120;
  }
  state.screenIndex = Math.max(0, Math.min(state.layout.screens.length - 1, state.screenIndex));
  state.layout.active_screen = state.screenIndex;
}

function localSave() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state.layout)); } catch (e) {}
}

function commit(recordHistory = true) {
  if (recordHistory) pushHistory();
  renderList();
  updateQuickBar();
  schedulePreview(55);
  localSave();
}

function refreshAll(recordHistory = false) {
  if (recordHistory) pushHistory();
  renderScreenBar();
  renderTemplates();
  renderPresets();
  renderList();
  renderProps();
  renderCanvasProps();
  updateQuickBar();
  schedulePreview(10);
  localSave();
}

function schedulePreview(delay = 60) {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(refreshPreview, delay);
}

function currentSimTime() {
  if (!state.liveTick) return state.simTime;
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const s = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  $('#sim-time').value = s;
  return s;
}

async function refreshPreview() {
  if (!state.layout) return;
  if (previewAbort) previewAbort.abort();
  previewAbort = new AbortController();
  const t0 = performance.now();
  try {
    const res = await fetch('/api/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: previewAbort.signal,
      body: JSON.stringify({
        orientation: state.orientation,
        layout: state.layout,
        screen_index: state.screenIndex,
        time: currentSimTime(),
        battery: state.simBattery,
        with_boxes: true,
      }),
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const buf = await res.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let split = -1;
    for (let i = bytes.length - 1; i >= 0 && i > bytes.length - 16384; i--) {
      if (bytes[i] === 10) { split = i; break; }
    }
    if (split > 0) {
      try {
        const meta = JSON.parse(new TextDecoder().decode(bytes.slice(split + 1)));
        state.boxes = meta.boxes || [];
      } catch (e) {
        state.boxes = [];
      }
    }
    const blob = new Blob([bytes.slice(0, split > 0 ? split : bytes.length)],
                          { type: 'image/png' });
    const nextUrl = URL.createObjectURL(blob);
    preview.onload = () => {
      if (prevObjectUrl) URL.revokeObjectURL(prevObjectUrl);
      prevObjectUrl = nextUrl;
      layoutOverlay();
    };
    preview.src = nextUrl;
    renderMsEl.textContent = Math.round(performance.now() - t0) + 'ms';
  } catch (e) {
    if (e.name === 'AbortError') return;
    renderMsEl.textContent = '预览失败';
  }
}

/* ---------- Multi-Screen Management Bar ---------- */

function switchScreen(idx) {
  const arr = screens();
  state.screenIndex = ((idx % arr.length) + arr.length) % arr.length;
  state.layout.active_screen = state.screenIndex;
  state.selected = null;
  renderScreenBar();
  renderList();
  renderProps();
  renderCanvasProps();
  updateQuickBar();
  refreshPreview();
  localSave();
}

function addScreenFromTemplate(tpl) {
  const arr = screens();
  const fresh = clone(tpl.screen);
  fresh.id = (fresh.id || 'scr') + '_' + Date.now().toString(36).slice(-4);
  if (arr.some((s) => s.name === fresh.name)) {
    fresh.name = fresh.name + ' ' + (arr.length + 1);
  }
  arr.push(fresh);
  state.screenIndex = arr.length - 1;
  state.layout.active_screen = state.screenIndex;
  state.selected = null;
  addScreenMenuEl.classList.add('hidden');
  refreshAll(true);
  showToast(`已新增第 ${arr.length} 屏「${fresh.name}」`, 'ok');
}

function duplicateCurrentScreen() {
  const arr = screens();
  const copy = clone(activeScreen());
  copy.id = 'scr_' + Date.now().toString(36).slice(-4);
  copy.name = copy.name + ' 副本';
  arr.splice(state.screenIndex + 1, 0, copy);
  state.screenIndex += 1;
  state.layout.active_screen = state.screenIndex;
  state.selected = null;
  addScreenMenuEl.classList.add('hidden');
  refreshAll(true);
  showToast(`已复制为第 ${state.screenIndex + 1} 屏`, 'ok');
}

function renameScreen(idx) {
  const scr = screens()[idx];
  const next = window.prompt('输入屏幕名称', scr.name);
  if (!next || !next.trim()) return;
  scr.name = next.trim();
  renderScreenBar();
  pushHistory();
  localSave();
}

function moveScreen(idx, delta) {
  const arr = screens();
  const next = idx + delta;
  if (next < 0 || next >= arr.length) return;
  const [item] = arr.splice(idx, 1);
  arr.splice(next, 0, item);
  state.screenIndex = next;
  state.layout.active_screen = next;
  refreshAll(true);
}

function removeScreen(idx) {
  const arr = screens();
  if (arr.length <= 1) return;
  const removed = arr.splice(idx, 1)[0];
  state.screenIndex = Math.max(0, Math.min(arr.length - 1, state.screenIndex));
  state.layout.active_screen = state.screenIndex;
  state.selected = null;
  refreshAll(true);
  showToast(`已删除「${removed.name}」`);
}

function renderScreenBar() {
  screenTabsEl.innerHTML = '';
  const arr = screens();
  arr.forEach((scr, idx) => {
    const pill = document.createElement('div');
    pill.className = 'screen-pill' + (idx === state.screenIndex ? ' active' : '');
    const badge = document.createElement('span');
    badge.className = 'idx';
    badge.textContent = String(idx + 1);
    const lbl = document.createElement('span');
    lbl.textContent = scr.name;
    lbl.title = '双击重命名';
    lbl.ondblclick = (ev) => { ev.stopPropagation(); renameScreen(idx); };
    pill.append(badge, lbl);

    if (idx === state.screenIndex && arr.length > 1) {
      if (idx > 0) {
        const ml = document.createElement('button');
        ml.className = 'sp-act';
        ml.textContent = '‹';
        ml.title = '左移此屏';
        ml.onclick = (ev) => { ev.stopPropagation(); moveScreen(idx, -1); };
        pill.appendChild(ml);
      }
      if (idx < arr.length - 1) {
        const mr = document.createElement('button');
        mr.className = 'sp-act';
        mr.textContent = '›';
        mr.title = '右移此屏';
        mr.onclick = (ev) => { ev.stopPropagation(); moveScreen(idx, 1); };
        pill.appendChild(mr);
      }
      const del = document.createElement('button');
      del.className = 'sp-act del';
      del.textContent = '×';
      del.title = '删除此屏';
      del.onclick = (ev) => { ev.stopPropagation(); removeScreen(idx); };
      pill.appendChild(del);
    }

    pill.onclick = () => switchScreen(idx);
    screenTabsEl.appendChild(pill);
  });

  // Update add-screen dropdown menu
  addScreenMenuEl.innerHTML = '';
  state.templates.forEach((tpl) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.innerHTML = `<span>+ ${tpl.name}</span><small>${tpl.desc}</small>`;
    b.onclick = () => addScreenFromTemplate(tpl);
    addScreenMenuEl.appendChild(b);
  });
  const dupBtn = document.createElement('button');
  dupBtn.type = 'button';
  dupBtn.innerHTML = '<span>⧉ 复制当前屏</span><small>以当前屏幕为起点新建一屏</small>';
  dupBtn.onclick = duplicateCurrentScreen;
  addScreenMenuEl.appendChild(dupBtn);

  $('#btn-tap-prev').disabled = arr.length <= 1;
  $('#btn-tap-sim').disabled = arr.length <= 1;
}

/* ---------- Screen Templates & Presets Gallery ---------- */

function renderTemplates() {
  templateGridEl.innerHTML = '';
  const orient = state.orientation;
  state.templates.forEach((tpl) => {
    if (tpl.id === 'blank') return;
    const card = document.createElement('div');
    card.className = 'preset-card';
    const thumbWrap = document.createElement('div');
    thumbWrap.className = 'preset-thumb ' + orient;
    const img = document.createElement('img');
    img.src = `/api/template-thumb?id=${encodeURIComponent(tpl.id)}&orientation=${orient}`;
    img.alt = tpl.name;
    img.loading = 'lazy';
    thumbWrap.appendChild(img);

    const meta = document.createElement('div');
    meta.className = 'preset-meta';
    const name = document.createElement('div');
    name.className = 'preset-name';
    name.textContent = tpl.name;
    const desc = document.createElement('div');
    desc.className = 'preset-desc';
    desc.textContent = tpl.desc;

    const acts = document.createElement('div');
    acts.className = 'tpl-actions';
    const bReplace = document.createElement('button');
    bReplace.textContent = '套用到当前屏';
    bReplace.onclick = (ev) => {
      ev.stopPropagation();
      applyTemplateToCurrent(tpl);
    };
    const bAdd = document.createElement('button');
    bAdd.className = 'primary';
    bAdd.textContent = '+ 设为新屏';
    bAdd.onclick = (ev) => {
      ev.stopPropagation();
      addScreenFromTemplate(tpl);
    };
    acts.append(bReplace, bAdd);

    meta.append(name, desc, acts);
    card.append(thumbWrap, meta);
    card.onclick = () => applyTemplateToCurrent(tpl);
    templateGridEl.appendChild(card);
  });
}

function applyTemplateToCurrent(tpl) {
  const onlyCurrent = $('#preset-orient-only').checked;
  const fresh = clone(tpl.screen);
  const scr = activeScreen();
  if (onlyCurrent) {
    scr[state.orientation] = fresh[state.orientation];
  } else {
    scr.portrait = fresh.portrait;
    scr.landscape = fresh.landscape;
    if (fresh.name) scr.name = fresh.name;
  }
  state.selected = null;
  refreshAll(true);
  showToast(`已将「${tpl.name}」应用到第 ${state.screenIndex + 1} 屏`, 'ok');
}

function renderPresets() {
  presetGridEl.innerHTML = '';
  const orient = state.orientation;
  state.presets.forEach((p) => {
    const card = document.createElement('button');
    card.className = 'preset-card' + (state.activePresetId === p.id ? ' active' : '');
    const thumbWrap = document.createElement('div');
    thumbWrap.className = 'preset-thumb ' + orient;
    const img = document.createElement('img');
    img.src = `/api/preset-thumb?id=${encodeURIComponent(p.id)}&orientation=${orient}`;
    img.alt = p.name;
    img.loading = 'lazy';
    thumbWrap.appendChild(img);

    const meta = document.createElement('div');
    meta.className = 'preset-meta';
    const name = document.createElement('div');
    name.className = 'preset-name';
    name.innerHTML = `${p.name} <span class="preset-en">${p.en || ''}</span>`;
    const desc = document.createElement('div');
    desc.className = 'preset-desc';
    desc.textContent = p.desc || '';

    const foot = document.createElement('div');
    foot.className = 'preset-foot';
    const sw = document.createElement('div');
    sw.className = 'swatches-mini';
    (p.swatches || []).forEach((c) => {
      const dot = document.createElement('i');
      dot.style.background = c;
      sw.appendChild(dot);
    });
    const tags = document.createElement('div');
    tags.className = 'preset-tags';
    (p.tags || []).slice(0, 2).forEach((t) => {
      const sp = document.createElement('span');
      sp.textContent = t;
      tags.appendChild(sp);
    });
    foot.append(sw, tags);
    meta.append(name, desc, foot);
    card.append(thumbWrap, meta);

    card.onclick = () => applyPreset(p);
    presetGridEl.appendChild(card);
  });
}

function applyPreset(preset) {
  const onlyCurrent = $('#preset-orient-only').checked;
  const fresh = clone(preset.layout);
  const scr = activeScreen();
  if (onlyCurrent) {
    scr[state.orientation] = fresh[state.orientation];
  } else {
    scr.portrait = fresh.portrait;
    scr.landscape = fresh.landscape;
  }
  state.activePresetId = preset.id;
  state.selected = null;
  ensureLayoutShape();
  refreshAll(true);
  showToast(`已将「${preset.name}」应用到第 ${state.screenIndex + 1} 屏`, 'ok');
}

/* ---------- Layer List ---------- */

function layerSummary(el) {
  if (el.type === 'analog') {
    const found = ANALOG_STYLE_OPTS.find(([k]) => k === el.style);
    return (found ? found[1] : '模拟表盘') + ` · R${Math.round(el.radius || 340)}`;
  }
  if (el.type === 'calendar') {
    const found = CALENDAR_STYLE_OPTS.find(([k]) => k === el.style);
    return (found ? found[1] : '月历') + ` · ${Math.round(el.w || 920)}×${Math.round(el.h || 960)}`;
  }
  if (el.type === 'weather') {
    const m = WEATHER_MODE_OPTS.find(([k]) => k === el.mode);
    return `${el.auto_location ? '自动定位' : (el.city || '天气')} · ${m ? m[1] : ''}`;
  }
  if (el.type === 'agents') {
    return `Omarchy AI 额度 · ${el.show_mode === 'remaining' ? '剩余' : '已用'}`;
  }
  if (el.type === 'music') {
    const ms = MUSIC_STYLE_OPTS.find(([k]) => k === el.style);
    return `音乐控制台 · ${ms ? ms[1] : '黑胶'}`;
  }
  if (el.type === 'progress') {
    const sh = PROGRESS_SHAPE_OPTS.find(([k]) => k === el.shape);
    const src = PROGRESS_SOURCE_OPTS.find(([k]) => k === el.source);
    return `${sh ? sh[1] : '进度'} · ${src ? src[1] : ''}`;
  }
  if (el.type === 'rect') {
    return `${el.id} (${Math.round(el.w || 0)}×${Math.round(el.h || 0)})`;
  }
  return el.value || el.id;
}

function renderList() {
  listEl.innerHTML = '';
  const els = elements();
  $('#layer-count').textContent = String(els.length);
  if (!els.length) {
    const li = document.createElement('li');
    li.className = 'empty-state';
    li.style.background = 'transparent';
    li.textContent = '当前屏幕为空，可点击上方按钮添加组件，或在「主题预设」中套用模板。';
    listEl.appendChild(li);
    return;
  }
  for (let i = els.length - 1; i >= 0; i--) {
    const el = els[i];
    const li = document.createElement('li');
    li.className = (el.id === state.selected ? 'sel' : '')
      + (el.visible === false ? ' hidden-layer' : '');

    const tag = document.createElement('span');
    tag.className = 'tag ' + el.type;
    tag.textContent = TYPE_LABEL[el.type] || el.type;

    const name = document.createElement('span');
    name.className = 'name';
    name.textContent = layerSummary(el);

    const acts = document.createElement('span');
    acts.className = 'layer-acts';

    const eye = document.createElement('button');
    eye.title = el.visible === false ? '显示' : '隐藏';
    eye.textContent = el.visible === false ? '○' : '◉';
    eye.onclick = (ev) => {
      ev.stopPropagation();
      el.visible = el.visible === false ? true : false;
      commit(true);
    };

    const up = document.createElement('button');
    up.title = '上移一层';
    up.textContent = '↑';
    up.onclick = (ev) => { ev.stopPropagation(); moveLayer(el.id, 1); };

    const down = document.createElement('button');
    down.title = '下移一层';
    down.textContent = '↓';
    down.onclick = (ev) => { ev.stopPropagation(); moveLayer(el.id, -1); };

    acts.append(eye, up, down);
    li.append(tag, name, acts);
    li.onclick = () => selectElement(el.id);
    listEl.appendChild(li);
  }
}

function selectElement(id) {
  state.selected = id;
  renderList();
  renderProps();
  updateQuickBar();
  layoutOverlay();
}

function moveLayer(id, delta) {
  const arr = elements();
  const idx = arr.findIndex((e) => e.id === id);
  const next = idx + delta;
  if (idx < 0 || next < 0 || next >= arr.length) return;
  const [item] = arr.splice(idx, 1);
  arr.splice(next, 0, item);
  commit(true);
}

function duplicateSelected() {
  const el = current();
  if (!el) return;
  const copy = clone(el);
  copy.id = el.type + '_' + Date.now().toString(36).slice(-4);
  copy.x = Math.round((copy.x || 0) + 30);
  copy.y = Math.round((copy.y || 0) + 30);
  elements().push(copy);
  state.selected = copy.id;
  commit(true);
  renderProps();
  showToast('已复制元素');
}

function deleteSelected() {
  const el = current();
  if (!el) return;
  const arr = elements();
  const idx = arr.findIndex((e) => e.id === el.id);
  if (idx >= 0) arr.splice(idx, 1);
  state.selected = null;
  commit(true);
  renderProps();
  showToast('已删除元素');
}

function alignSelected(axis) {
  const el = current();
  if (!el) return;
  const [W, H] = SIZE[state.orientation];
  const boxEntry = (state.boxes || []).find((b) => b.id === el.id);
  if (axis === 'x') {
    if (el.align === 'left' && boxEntry) el.x = Math.round((W - boxEntry.box[2]) / 2);
    else if (el.align === 'right' && boxEntry) el.x = Math.round((W + boxEntry.box[2]) / 2);
    else el.x = Math.round(W / 2);
  } else {
    if (el.type === 'analog' || el.type === 'text'
        || (el.type === 'progress' && el.shape === 'ring')) {
      el.y = Math.round(H / 2);
    } else if (boxEntry) {
      el.y = Math.round((H - boxEntry.box[3]) / 2);
    } else {
      el.y = Math.round(H / 2);
    }
  }
  commit(true);
  renderProps();
}

function updateQuickBar() {
  quickBar.classList.toggle('hidden', !current());
}

/* ---------- Inspector UI Builders ---------- */

function card(title) {
  const c = document.createElement('div');
  c.className = 'prop-card';
  if (title) {
    const h = document.createElement('div');
    h.className = 'prop-card-title';
    h.textContent = title;
    c.appendChild(h);
  }
  return c;
}

function field(label, node, extra) {
  const d = document.createElement('div');
  d.className = 'field';
  if (label) {
    const l = document.createElement('label');
    l.textContent = label;
    if (extra) l.appendChild(extra);
    d.appendChild(l);
  }
  d.appendChild(node);
  return d;
}

function sliderField(label, obj, key, min, max, step = 1, onAfter) {
  const wrap = document.createElement('div');
  wrap.className = 'slider-row';
  const r = document.createElement('input');
  r.type = 'range';
  r.min = min;
  r.max = max;
  r.step = step;
  r.value = obj[key] ?? min;

  const n = document.createElement('input');
  n.type = 'number';
  n.min = min;
  n.max = max;
  n.step = step;
  n.value = obj[key] ?? min;

  r.oninput = () => {
    const v = Number(r.value);
    obj[key] = v;
    n.value = v;
    commit(false);
    if (onAfter) onAfter(v);
  };
  r.onchange = () => pushHistory();
  n.oninput = () => {
    const v = Number(n.value);
    obj[key] = v;
    r.value = Math.max(min, Math.min(max, v));
    commit(false);
    if (onAfter) onAfter(v);
  };
  n.onchange = () => pushHistory();

  wrap.append(r, n);
  return field(label, wrap);
}

function numInput(obj, key, min, max, step = 1) {
  const i = document.createElement('input');
  i.type = 'number';
  i.value = Math.round((obj[key] ?? 0) * 100) / 100;
  if (min !== undefined) i.min = min;
  if (max !== undefined) i.max = max;
  i.step = step;
  i.oninput = () => { obj[key] = Number(i.value); commit(false); };
  i.onchange = () => pushHistory();
  return i;
}

function chipGroup(label, obj, key, options, cols = 3, rerenderProps = false) {
  const g = document.createElement('div');
  g.className = 'chip-grid' + (cols !== 3 ? ' cols-' + cols : '');
  options.forEach(([val, txt]) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = txt;
    if (obj[key] === val) b.classList.add('active');
    b.onclick = () => {
      obj[key] = val;
      commit(true);
      if (rerenderProps) renderProps();
      else {
        [...g.children].forEach((c, idx) =>
          c.classList.toggle('active', options[idx][0] === val));
      }
    };
    g.appendChild(b);
  });
  return field(label, g);
}

function switchRow(label, obj, key, rerenderProps = false) {
  const l = document.createElement('label');
  l.className = 'switch-row';
  const sp = document.createElement('span');
  sp.textContent = label;
  const cb = document.createElement('input');
  cb.type = 'checkbox';
  cb.checked = Boolean(obj[key]);
  cb.onchange = () => {
    obj[key] = cb.checked;
    commit(true);
    if (rerenderProps) renderProps();
  };
  l.append(sp, cb);
  return l;
}

function colorField(label, obj, key, swatches = SWATCHES_FG, allowClear = false) {
  const wrap = document.createElement('div');
  const row = document.createElement('div');
  row.className = 'color-row';
  const picker = document.createElement('input');
  picker.type = 'color';
  picker.value = /^#[0-9a-f]{6}$/i.test(obj[key] || '') ? obj[key] : '#181e2a';

  const txt = document.createElement('input');
  txt.type = 'text';
  txt.value = obj[key] || '';
  txt.placeholder = allowClear ? '留空隐藏' : '#ffffff';

  picker.oninput = () => {
    obj[key] = picker.value;
    txt.value = picker.value;
    commit(false);
  };
  picker.onchange = () => pushHistory();
  txt.oninput = () => {
    obj[key] = txt.value.trim();
    if (/^#[0-9a-f]{6}$/i.test(obj[key])) picker.value = obj[key];
    commit(false);
  };
  txt.onchange = () => pushHistory();

  row.append(picker, txt);
  if (allowClear) {
    const clr = document.createElement('button');
    clr.type = 'button';
    clr.className = 'swatch-clear';
    clr.textContent = '清除';
    clr.onclick = () => {
      obj[key] = '';
      txt.value = '';
      commit(true);
    };
    row.appendChild(clr);
  }
  wrap.appendChild(row);

  if (swatches && swatches.length) {
    const bar = document.createElement('div');
    bar.className = 'swatch-bar';
    swatches.forEach((hex) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'swatch-btn';
      b.style.background = hex;
      b.title = hex;
      b.onclick = () => {
        obj[key] = hex;
        picker.value = hex;
        txt.value = hex;
        commit(true);
      };
      bar.appendChild(b);
    });
    wrap.appendChild(bar);
  }
  return field(label, wrap);
}

function contentWithTokens(el) {
  const wrap = document.createElement('div');
  const inp = document.createElement('input');
  inp.type = 'text';
  inp.value = el.value ?? '';
  inp.oninput = () => { el.value = inp.value; commit(false); };
  inp.onchange = () => pushHistory();

  const chips = document.createElement('div');
  chips.className = 'token-row';
  TOKEN_CHIPS.forEach((tok) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'token-chip';
    b.textContent = tok;
    b.title = '点击插入变量';
    b.onclick = () => {
      const pos = inp.selectionStart ?? inp.value.length;
      const end = inp.selectionEnd ?? pos;
      inp.value = inp.value.slice(0, pos) + tok + inp.value.slice(end);
      el.value = inp.value;
      inp.focus();
      inp.setSelectionRange(pos + tok.length, pos + tok.length);
      commit(true);
    };
    chips.appendChild(b);
  });
  wrap.append(inp, chips);
  return field('内容与动态变量', wrap);
}

/* ---------- Right Property Inspector ---------- */

function renderProps() {
  propsEl.innerHTML = '';
  const el = current();
  const titleEl = $('#inspector-title');
  const badgeEl = $('#inspector-badge');

  if (!el) {
    const scr = activeScreen();
    titleEl.textContent = `第 ${state.screenIndex + 1} 屏 · ${scr.name}`;
    badgeEl.textContent = `${screens().length} 屏`;
    badgeEl.classList.remove('hidden');
    const c = card('多屏与快捷键');
    c.innerHTML += `
      <div class="empty-state">
        在设备上<strong>轻点触摸屏</strong>即可按顺序切换 1屏 → 2屏 → 3屏。双击上方屏幕标签可重命名。
        <ul class="kbd-list">
          <li><span>微调位置 (2px / 20px)</span><kbd>↑↓←→ / Shift</kbd></li>
          <li><span>拖动时取消吸附</span><kbd>按住 Alt</kbd></li>
          <li><span>撤销 / 重做</span><kbd>Ctrl+Z / Shift+Z</kbd></li>
          <li><span>复制选中元素</span><kbd>Ctrl+D</kbd></li>
          <li><span>删除选中元素</span><kbd>Delete</kbd></li>
          <li><span>切换实时走秒</span><kbd>Space</kbd></li>
          <li><span>保存到本地</span><kbd>Ctrl+S</kbd></li>
        </ul>
      </div>`;
    propsEl.appendChild(c);
    return;
  }

  titleEl.textContent = el.id;
  badgeEl.textContent = TYPE_LABEL[el.type] || el.type;
  badgeEl.classList.remove('hidden');

  const [W, H] = SIZE[state.orientation];

  if (el.type === 'digits') {
    const c1 = card('时钟样式与内容');
    c1.appendChild(chipGroup('数字风格', el, 'style', DIGIT_STYLE_OPTS, 3, true));
    c1.appendChild(contentWithTokens(el));
    if (el.style !== 'matrix') {
      c1.appendChild(chipGroup('冒号样式', el, 'colon_style', COLON_STYLE_OPTS, 4));
    }
    c1.appendChild(switchRow('冒号每秒闪烁', el, 'colon_blink'));
    propsEl.appendChild(c1);

    const c2 = card('尺寸与排布');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', -500, W + 500)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', -500, H + 500)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(sliderField('高度 (px)', el, 'height', 60, 1100, 4));
    c2.appendChild(sliderField('最大宽度限制', el, 'max_width', 200, W, 10));
    if (el.style === 'bevel' || el.style === 'rounded' || el.style === 'outline') {
      c2.appendChild(sliderField('笔画粗细', el, 'weight', 350, 1050, 10));
      c2.appendChild(sliderField('倾斜角度', el, 'slant', -0.12, 0.2, 0.01));
    }
    c2.appendChild(sliderField('字距比例', el, 'gap_ratio', 0.05, 0.3, 0.01));
    if (el.style === 'flip') {
      c2.appendChild(sliderField('卡片圆角', el, 'radius', 0.03, 0.24, 0.01));
      c2.appendChild(chipGroup('卡片字体', el, 'font',
        [['bold', '粗体'], ['sans', '常规'], ['mono_bold', '等宽粗']], 3));
    }
    if (el.style === 'minimal') {
      c2.appendChild(chipGroup('数字字体', el, 'font',
        [['bold', '粗体'], ['sans', '常规'], ['mono_bold', '等宽粗']], 3));
    }
    propsEl.appendChild(c2);

    const c3 = card('色彩与光效');
    c3.appendChild(colorField('数字主色', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('冒号强调色', el, 'accent', SWATCHES_FG));
    if (el.style === 'flip') {
      c3.appendChild(colorField('翻页卡片底色', el, 'card_color', SWATCHES_BG));
      c3.appendChild(colorField('卡片边框色', el, 'border_color', SWATCHES_BG));
    } else if (el.style !== 'minimal') {
      c3.appendChild(switchRow('显示未点亮底影', el, 'ghost', true));
      if (el.ghost) {
        c3.appendChild(sliderField('底影亮度', el, 'ghost_opacity', 0.02, 0.35, 0.01));
      }
    }
    c3.appendChild(sliderField('发光辉光 (Glow)', el, 'glow', 0, 1, 0.05));
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'analog') {
    const c1 = card('表盘风格');
    c1.appendChild(chipGroup('经典表盘', el, 'style', ANALOG_STYLE_OPTS, 2, true));
    c1.appendChild(switchRow('显示秒针', el, 'show_seconds'));
    c1.appendChild(switchRow('显示刻度数字', el, 'show_numbers'));
    c1.appendChild(switchRow('分针平滑走动', el, 'smooth_sweep'));
    propsEl.appendChild(c1);

    const c2 = card('位置与尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('中心 X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('中心 Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(sliderField('表盘半径 (px)', el, 'radius', 100, 520, 5));
    propsEl.appendChild(c2);

    const c3 = card('色彩与质感');
    c3.appendChild(colorField('指针与主刻度', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('秒针强调色', el, 'accent', SWATCHES_FG));
    c3.appendChild(colorField('表盘面色', el, 'face_color', SWATCHES_BG));
    c3.appendChild(colorField('表圈边框色', el, 'border_color', SWATCHES_BG));
    c3.appendChild(sliderField('夜光辉光 (Glow)', el, 'glow', 0, 1, 0.05));
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'calendar') {
    const c1 = card('月历样式');
    c1.appendChild(chipGroup('布局风格', el, 'style', CALENDAR_STYLE_OPTS, 3, true));
    c1.appendChild(chipGroup('语言', el, 'lang', [['zh', '中文'], ['en', 'English']], 2));
    c1.appendChild(chipGroup('每周起始', el, 'week_start', [['mon', '周一'], ['sun', '周日']], 2));
    c1.appendChild(chipGroup('今日高亮样式', el, 'highlight_style', CALENDAR_HI_OPTS, 3));
    c1.appendChild(switchRow('显示顶部年月标题', el, 'show_header'));
    c1.appendChild(switchRow('显示上下月溢出日期', el, 'show_other_months'));
    c1.appendChild(switchRow('显示行分隔细线', el, 'show_grid'));
    propsEl.appendChild(c1);

    const c2 = card('位置与尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(sliderField('宽度 (px)', el, 'w', 320, W - 40, 10));
    c2.appendChild(sliderField('高度 (px)', el, 'h', 320, H - 80, 10));
    if (el.style !== 'minimal') {
      c2.appendChild(sliderField('卡片圆角', el, 'radius', 0, 64, 2));
    }
    propsEl.appendChild(c2);

    const c3 = card('日历配色');
    c3.appendChild(colorField('日期文字', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('今日高亮色', el, 'accent', SWATCHES_FG));
    c3.appendChild(colorField('今日文字色', el, 'today_text_color', SWATCHES_BG));
    c3.appendChild(colorField('周末日期色', el, 'weekend_color', SWATCHES_FG));
    c3.appendChild(colorField('表头与弱化色', el, 'muted_color', SWATCHES_FG));
    if (el.style !== 'minimal') {
      c3.appendChild(colorField('卡片底色', el, 'card_color', SWATCHES_BG));
      c3.appendChild(colorField('卡片边框', el, 'border_color', SWATCHES_BG));
    }
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'weather') {
    const cLoc = card('城市与定位');
    cLoc.appendChild(switchRow('自动定位当前城市 (IP)', el, 'auto_location', true));

    // City search via Open-Meteo Geocoding
    const searchWrap = document.createElement('div');
    const srow = document.createElement('div');
    srow.className = 'geo-row';
    const sinp = document.createElement('input');
    sinp.type = 'text';
    sinp.placeholder = '搜索城市，如 杭州 / 东京 / London';
    const sbtn = document.createElement('button');
    sbtn.type = 'button';
    sbtn.textContent = '搜索';
    const resBox = document.createElement('div');
    resBox.className = 'geo-results';

    async function doGeo() {
      const q = sinp.value.trim();
      if (!q) return;
      sbtn.disabled = true;
      sbtn.textContent = '…';
      resBox.innerHTML = '';
      try {
        const r = await fetch(`/api/geocode?q=${encodeURIComponent(q)}&lang=${el.lang || 'zh'}`);
        const list = await r.json();
        if (!list.length) {
          resBox.innerHTML = '<div class="empty-state">未找到匹配城市</div>';
        } else {
          list.forEach((item) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.innerHTML = `<span>${item.name}</span><span class="sub">${[item.admin, item.country].filter(Boolean).join(' · ')}</span>`;
            b.onclick = () => {
              el.city = item.name;
              el.lat = item.lat;
              el.lon = item.lon;
              el.auto_location = false;
              commit(true);
              renderProps();
              showToast(`已切换城市：${item.name}`, 'ok');
            };
            resBox.appendChild(b);
          });
        }
      } catch (err) {
        resBox.innerHTML = '<div class="empty-state">搜索失败</div>';
      }
      sbtn.disabled = false;
      sbtn.textContent = '搜索';
    }
    sbtn.onclick = doGeo;
    sinp.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); doGeo(); }
    });
    srow.append(sinp, sbtn);
    searchWrap.append(srow, resBox);
    cLoc.appendChild(field('搜索全球城市', searchWrap));

    // Quick city chips
    const qRow = document.createElement('div');
    qRow.className = 'token-row';
    QUICK_CITIES.forEach(([cname, clat, clon]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'token-chip';
      b.textContent = cname;
      b.onclick = () => {
        el.city = cname;
        el.lat = clat;
        el.lon = clon;
        el.auto_location = false;
        commit(true);
        renderProps();
        showToast(`已切换城市：${cname}`, 'ok');
      };
      qRow.appendChild(b);
    });
    cLoc.appendChild(field('常用城市快捷切换', qRow));

    if (!el.auto_location) {
      const cityInp = document.createElement('input');
      cityInp.type = 'text';
      cityInp.value = el.city || '';
      cityInp.oninput = () => { el.city = cityInp.value; commit(false); };
      cityInp.onchange = () => pushHistory();
      cLoc.appendChild(field('显示名称', cityInp));

      const ll = document.createElement('div');
      ll.className = 'field row';
      const dlat = document.createElement('div');
      dlat.appendChild(field('纬度 Lat', numInput(el, 'lat', -90, 90, 0.01)));
      const dlon = document.createElement('div');
      dlon.appendChild(field('经度 Lon', numInput(el, 'lon', -180, 180, 0.01)));
      ll.append(dlat, dlon);
      cLoc.appendChild(ll);
    }
    propsEl.appendChild(cLoc);

    const c1 = card('天气样式与内容');
    c1.appendChild(chipGroup('展示模式', el, 'mode', WEATHER_MODE_OPTS, 3));
    c1.appendChild(chipGroup('视觉风格', el, 'style', WEATHER_STYLE_OPTS, 3, true));
    c1.appendChild(chipGroup('温度单位', el, 'unit', [['C', '°C 摄氏'], ['F', '°F 华氏']], 2));
    c1.appendChild(chipGroup('语言', el, 'lang', [['zh', '中文'], ['en', 'English']], 2));
    propsEl.appendChild(c1);

    const c2 = card('位置与尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(sliderField('宽度 (px)', el, 'w', 340, W - 20, 10));
    c2.appendChild(sliderField('高度 (px)', el, 'h', 260, H - 60, 10));
    if (el.style !== 'minimal') {
      c2.appendChild(sliderField('卡片圆角', el, 'radius', 0, 64, 2));
    }
    propsEl.appendChild(c2);

    const c3 = card('配色方案');
    c3.appendChild(colorField('主文字色', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('强调色', el, 'accent', SWATCHES_FG));
    c3.appendChild(colorField('低温条色', el, 'bar_low_color', SWATCHES_FG));
    c3.appendChild(colorField('高温条色', el, 'bar_high_color', SWATCHES_FG));
    c3.appendChild(colorField('弱化说明色', el, 'muted_color', SWATCHES_FG));
    if (el.style !== 'minimal') {
      c3.appendChild(colorField('卡片底色', el, 'card_color', SWATCHES_BG));
      c3.appendChild(colorField('卡片边框', el, 'border_color', SWATCHES_BG));
    }
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'agents') {
    const c1 = card('Omarchy AI 额度设置');
    c1.appendChild(chipGroup('百分比展示', el, 'show_mode',
      [['used', '已用占比'], ['remaining', '剩余占比']], 2));
    c1.appendChild(chipGroup('卡片风格', el, 'style',
      [['card', '卡片质感'], ['minimal', '极简无框']], 2, true));
    c1.appendChild(chipGroup('语言', el, 'lang',
      [['zh', '中文'], ['en', 'English']], 2));
    c1.appendChild(switchRow('显示预付余额 (DeepSeek等)', el, 'show_balances'));
    c1.appendChild(switchRow('显示已暂停订阅 (如 Grok)', el, 'show_stale'));
    c1.appendChild(switchRow('显示今日 Token 统计', el, 'show_tokens'));

    const btnSyncAg = document.createElement('button');
    btnSyncAg.type = 'button';
    btnSyncAg.className = 'primary';
    btnSyncAg.style.width = '100%';
    btnSyncAg.style.marginTop = '8px';
    btnSyncAg.textContent = '↻ 立即推送最新额度到 vince';
    btnSyncAg.onclick = async () => {
      btnSyncAg.disabled = true;
      btnSyncAg.textContent = '推送中…';
      try {
        const r = await fetch('/api/sync-agents', { method: 'POST' });
        const j = await r.json();
        if (j.ok) showToast('已推送最新 Omarchy 额度到 vince', 'ok');
        else showToast('推送失败: ' + (j.stderr || ''), 'err');
      } catch (err) {
        showToast('推送异常: ' + err.message, 'err');
      }
      btnSyncAg.disabled = false;
      btnSyncAg.textContent = '↻ 立即推送最新额度到 vince';
      refreshPreview();
    };
    c1.appendChild(btnSyncAg);
    propsEl.appendChild(c1);

    const c2 = card('位置与尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(sliderField('宽度 (px)', el, 'w', 380, W - 20, 10));
    c2.appendChild(sliderField('高度 (px)', el, 'h', 320, H - 60, 10));
    if (el.style !== 'minimal') {
      c2.appendChild(sliderField('卡片圆角', el, 'radius', 0, 64, 2));
    }
    propsEl.appendChild(c2);

    const c3 = card('状态与卡片配色');
    c3.appendChild(colorField('主文字色', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('弱化说明色', el, 'muted_color', SWATCHES_FG));
    c3.appendChild(colorField('预警色 (≥50%)', el, 'warn_color', SWATCHES_FG));
    c3.appendChild(colorField('告急色 (≥80%)', el, 'alert_color', SWATCHES_FG));
    if (el.style !== 'minimal') {
      c3.appendChild(colorField('卡片底色', el, 'card_color', SWATCHES_BG));
      c3.appendChild(colorField('卡片边框', el, 'border_color', SWATCHES_BG));
    }
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'music') {
    const c1 = card('音乐控制样式 (ncm-cli + mpv)');
    c1.appendChild(chipGroup('视觉风格', el, 'style', MUSIC_STYLE_OPTS, 3, true));
    c1.appendChild(chipGroup('语言', el, 'lang',
      [['zh', '中文'], ['en', 'English']], 2));
    c1.appendChild(switchRow('显示音量调节条 (− / +)', el, 'show_volume'));
    c1.appendChild(switchRow('显示「即将播放」队列', el, 'show_queue'));
    const tip = document.createElement('div');
    tip.className = 'empty-state';
    tip.style.marginTop = '8px';
    tip.innerHTML = '设备上直接点击<strong>播放/暂停、上一首、下一首、音量 −/+ 或进度条</strong>即可实时控乐；点击按钮以外的左/右区域仍正常切换屏幕。';
    c1.appendChild(tip);
    propsEl.appendChild(c1);

    const c2 = card('位置与尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(sliderField('宽度 (px)', el, 'w', 380, W - 20, 10));
    c2.appendChild(sliderField('高度 (px)', el, 'h', 320, H - 60, 10));
    c2.appendChild(sliderField('卡片圆角', el, 'radius', 0, 64, 2));
    propsEl.appendChild(c2);

    const c3 = card('控制台配色');
    c3.appendChild(colorField('主文字与图标色', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('黑胶唱片/播放强调色', el, 'accent', SWATCHES_FG));
    c3.appendChild(colorField('歌手与弱化色', el, 'muted_color', SWATCHES_FG));
    if (el.style !== 'minimal') {
      c3.appendChild(colorField('卡片底色', el, 'card_color', SWATCHES_BG));
      c3.appendChild(colorField('卡片边框', el, 'border_color', SWATCHES_BG));
    }
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'progress') {
    const c1 = card('进度样式与数据源');
    c1.appendChild(chipGroup('形态', el, 'shape', PROGRESS_SHAPE_OPTS, 3, true));
    c1.appendChild(chipGroup('绑定数据', el, 'source', PROGRESS_SOURCE_OPTS, 2));
    propsEl.appendChild(c1);

    const c2 = card('位置与尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    if (el.shape === 'ring') {
      c2.appendChild(sliderField('圆环半径', el, 'radius', 60, 520, 5));
      c2.appendChild(sliderField('线条粗细', el, 'thickness', 3, 40, 1));
    } else {
      c2.appendChild(sliderField('宽度', el, 'w', 100, W, 10));
      c2.appendChild(sliderField('高度 / 点径', el, 'h', 4, 36, 1));
      if (el.shape === 'dots') {
        c2.appendChild(sliderField('点数量', el, 'segments', 10, 60, 1));
      }
    }
    propsEl.appendChild(c2);

    const c3 = card('色彩与光效');
    c3.appendChild(colorField('激活色', el, 'color', SWATCHES_FG));
    c3.appendChild(colorField('轨道底色', el, 'track_color', SWATCHES_BG));
    c3.appendChild(sliderField('发光辉光 (Glow)', el, 'glow', 0, 1, 0.05));
    c3.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c3);

  } else if (el.type === 'text') {
    const c1 = card('文本内容与排版');
    c1.appendChild(contentWithTokens(el));
    c1.appendChild(chipGroup('字体', el, 'font',
      [['sans', '无衬线'], ['bold', '粗体'], ['mono', '等宽'], ['mono_bold', '等宽粗'], ['cjk', '中文']], 3));
    c1.appendChild(chipGroup('对齐方式', el, 'align',
      [['left', '左对齐'], ['center', '居中'], ['right', '右对齐']], 3));
    c1.appendChild(sliderField('字号 (px)', el, 'size', 16, 320, 2));
    c1.appendChild(sliderField('字间距 (Tracking)', el, 'letter_spacing', 0, 24, 1));
    c1.appendChild(switchRow('全大写显示', el, 'uppercase'));
    propsEl.appendChild(c1);

    const c2 = card('位置与色彩');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c2.appendChild(xy);
    c2.appendChild(colorField('文字颜色', el, 'color', SWATCHES_FG));
    c2.appendChild(sliderField('不透明度', el, 'opacity', 0.1, 1, 0.05));
    propsEl.appendChild(c2);

    const c3 = card('胶囊背景标签 (可选)');
    c3.appendChild(colorField('背景填充', el, 'bg_color', SWATCHES_BG, true));
    c3.appendChild(colorField('边框颜色', el, 'border_color', SWATCHES_BG, true));
    c3.appendChild(sliderField('水平内边距', el, 'pad_x', 6, 80, 2));
    c3.appendChild(sliderField('垂直内边距', el, 'pad_y', 4, 48, 2));
    propsEl.appendChild(c3);

  } else if (el.type === 'rect') {
    const c1 = card('形状尺寸');
    const xy = document.createElement('div');
    xy.className = 'field row';
    const ax = document.createElement('div');
    ax.appendChild(field('X', numInput(el, 'x', 0, W)));
    const ay = document.createElement('div');
    ay.appendChild(field('Y', numInput(el, 'y', 0, H)));
    xy.append(ax, ay);
    c1.appendChild(xy);
    c1.appendChild(sliderField('宽度', el, 'w', 10, W, 4));
    c1.appendChild(sliderField('高度', el, 'h', 1, 800, 1));
    c1.appendChild(sliderField('圆角半径', el, 'radius', 0, 200, 1));
    c1.appendChild(chipGroup('对齐方式', el, 'align',
      [['left', '左'], ['center', '中'], ['right', '右']], 3));
    propsEl.appendChild(c1);

    const c2 = card('外观');
    c2.appendChild(colorField('填充颜色', el, 'color', SWATCHES_FG));
    c2.appendChild(colorField('边框颜色 (可选)', el, 'border_color', SWATCHES_FG, true));
    c2.appendChild(sliderField('边框线宽', el, 'border_width', 0, 12, 1));
    c2.appendChild(sliderField('不透明度', el, 'opacity', 0.05, 1, 0.05));
    propsEl.appendChild(c2);
  }
}

/* ---------- Canvas & Brightness Tab ---------- */

function buildCurveSvg(curve) {
  const maxLux = Math.max(20, ...curve.map((p) => p[0]));
  const w = 240, h = 100, pad = 14;
  const px = (lux) => pad + (lux / maxLux) * (w - pad * 2);
  const py = (rat) => (h - pad) - rat * (h - pad * 2);
  const pts = curve.map(([l, r]) => `${px(l).toFixed(1)},${py(r).toFixed(1)}`).join(' ');
  const area = `${px(curve[0][0]).toFixed(1)},${h - pad} ${pts} ${px(curve[curve.length - 1][0]).toFixed(1)},${h - pad}`;
  const circles = curve.map(([l, r]) =>
    `<circle cx="${px(l).toFixed(1)}" cy="${py(r).toFixed(1)}" r="3.5" fill="#ffb04a" stroke="#0b0e14" stroke-width="1.2"/>`
  ).join('');
  return `<svg class="curve-svg" viewBox="0 0 ${w} ${h}">
    <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="#263144" stroke-width="1"/>
    <line x1="${pad}" y1="${pad}" x2="${pad}" y2="${h - pad}" stroke="#263144" stroke-width="1"/>
    <polygon points="${area}" fill="rgba(255,176,74,0.12)"/>
    <polyline points="${pts}" fill="none" stroke="#ffb04a" stroke-width="2" stroke-linejoin="round"/>
    ${circles}
    <text x="${w - pad}" y="${h - 2}" fill="#6e7f99" font-size="9" text-anchor="end">Lux (${maxLux})</text>
    <text x="${pad + 3}" y="${pad + 3}" fill="#6e7f99" font-size="9">100%</text>
  </svg>`;
}

function renderCanvasProps() {
  canvasPropsEl.innerHTML = '';
  const scr = activeScreen();
  const sec = section();

  const c0 = card('多屏设置');
  c0.appendChild(switchRow('底部显示多屏页码圆点', state.layout, 'page_indicator'));
  c0.appendChild(chipGroup('无操作自动返回第 1 屏', state.layout, 'auto_home_seconds', [
    [0, '关闭'], [60, '1 分钟'], [180, '3 分钟'],
    [300, '5 分钟'], [600, '10 分钟'], [900, '15 分钟'],
  ], 3));
  const nameInp = document.createElement('input');
  nameInp.type = 'text';
  nameInp.value = scr.name || '';
  nameInp.oninput = () => {
    scr.name = nameInp.value;
    renderScreenBar();
    localSave();
  };
  nameInp.onchange = () => pushHistory();
  c0.appendChild(field(`当前屏幕名称 (第 ${state.screenIndex + 1} 屏)`, nameInp));
  c0.appendChild(chipGroup('当前屏刷新频率', scr, 'refresh_seconds', [
    [0, '自动'], [1, '每秒'], [60, '每分钟'], [3600, '每小时'], [86400, '每天'],
  ], 3));
  canvasPropsEl.appendChild(c0);

  const c1 = card(`背景氛围 (${scr.name} · ${state.orientation === 'portrait' ? '竖屏' : '横屏'})`);
  c1.appendChild(chipGroup('背景模式', sec, 'background_style', BG_STYLE_OPTS, 2, false));
  c1.appendChild(colorField('主背景色', sec, 'background', SWATCHES_BG));
  c1.appendChild(colorField('渐变 / 光晕辅色', sec, 'background_end', SWATCHES_BG));
  canvasPropsEl.appendChild(c1);

  const b = state.layout.brightness;
  const c2 = card('环境光自动亮度');
  c2.appendChild(switchRow('启用自动背光 (LTRF216A)', b, 'auto'));
  c2.appendChild(sliderField('最低亮度下限', b, 'min_ratio', 0, 0.5, 0.02));
  c2.appendChild(sliderField('点屏临时提亮目标', b, 'touch_boost_ratio', 0, 1.0, 0.05));
  c2.appendChild(chipGroup('提亮后恢复光感时长', b, 'touch_boost_seconds', [
    [0, '关闭'], [60, '1 分钟'], [120, '2 分钟'], [300, '5 分钟'],
  ], 4));

  const svgHost = document.createElement('div');
  svgHost.innerHTML = buildCurveSvg(b.curve || []);
  c2.appendChild(svgHost);

  const ptsWrap = document.createElement('div');
  ptsWrap.className = 'curve-points';
  const hdr = document.createElement('div');
  hdr.className = 'curve-pt-row';
  hdr.style.color = 'var(--muted)';
  hdr.style.fontSize = '10.5px';
  hdr.innerHTML = '<span>光照 (Lux)</span><span>亮度 (0~1)</span><span></span>';
  ptsWrap.appendChild(hdr);

  (b.curve || []).forEach((pt, idx) => {
    const r = document.createElement('div');
    r.className = 'curve-pt-row';
    const il = document.createElement('input');
    il.type = 'number';
    il.step = '0.5';
    il.min = '0';
    il.value = pt[0];
    il.oninput = () => {
      pt[0] = Math.max(0, Number(il.value));
      svgHost.innerHTML = buildCurveSvg(b.curve);
      localSave();
    };
    const ir = document.createElement('input');
    ir.type = 'number';
    ir.step = '0.05';
    ir.min = '0';
    ir.max = '1';
    ir.value = pt[1];
    ir.oninput = () => {
      pt[1] = Math.max(0, Math.min(1, Number(ir.value)));
      svgHost.innerHTML = buildCurveSvg(b.curve);
      localSave();
    };
    const rm = document.createElement('button');
    rm.type = 'button';
    rm.textContent = '×';
    rm.style.padding = '2px';
    rm.disabled = b.curve.length <= 2;
    rm.onclick = () => {
      b.curve.splice(idx, 1);
      pushHistory();
      renderCanvasProps();
      localSave();
    };
    r.append(il, ir, rm);
    ptsWrap.appendChild(r);
  });
  c2.appendChild(ptsWrap);
  canvasPropsEl.appendChild(c2);

  const c3 = card('布局配置管理');
  const btnRow = document.createElement('div');
  btnRow.className = 'add-grid';

  const btnExport = document.createElement('button');
  btnExport.textContent = '导出 JSON';
  btnExport.onclick = () => {
    const blob = new Blob([JSON.stringify(state.layout, null, 2)],
                          { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'phoen-screen-layout.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };

  const btnImport = document.createElement('button');
  btnImport.textContent = '导入 JSON';
  btnImport.onclick = () => $('#import-file').click();

  const btnReload = document.createElement('button');
  btnReload.textContent = '重置为已保存';
  btnReload.style.gridColumn = 'span 2';
  btnReload.onclick = async () => {
    localStorage.removeItem(STORAGE_KEY);
    await loadServerLayout();
    state.selected = null;
    refreshAll(true);
    showToast('已恢复为本地 layouts/current.json', 'ok');
  };

  btnRow.append(btnExport, btnImport, btnReload);
  c3.appendChild(btnRow);
  canvasPropsEl.appendChild(c3);
}

/* ---------- Overlay, Smart Snap & Drag/Resize ---------- */

function layoutOverlay() {
  overlay.innerHTML = '';
  const [W, H] = SIZE[state.orientation];
  const rect = preview.getBoundingClientRect();
  if (!rect.width) return;

  const scale = rect.width / W;
  const wrapRect = overlay.parentElement.getBoundingClientRect();
  const leftOff = rect.left - wrapRect.left;
  const topOff = rect.top - wrapRect.top;

  for (const layer of [overlay, snapGuidesEl]) {
    layer.style.left = leftOff + 'px';
    layer.style.top = topOff + 'px';
    layer.style.width = rect.width + 'px';
    layer.style.height = rect.height + 'px';
  }
  overlay.classList.toggle('hide-boxes', !state.showGuides);

  if (state.showSafe) {
    const sb = document.createElement('div');
    sb.className = 'safe-box';
    sb.style.left = (SAFE_MARGIN * scale) + 'px';
    sb.style.top = (SAFE_MARGIN * scale) + 'px';
    sb.style.width = ((W - SAFE_MARGIN * 2) * scale) + 'px';
    sb.style.height = ((H - SAFE_MARGIN * 2) * scale) + 'px';
    overlay.appendChild(sb);
  }

  const byId = {};
  (state.boxes || []).forEach((b) => { byId[b.id] = b.box; });

  elements().forEach((el) => {
    if (el.visible === false) return;
    const box = byId[el.id];
    if (!box) return;
    let [x, y, w, h] = box;
    const padY = h < 22 ? (22 - h) / 2 : 0;
    const d = document.createElement('div');
    d.className = 'box' + (el.id === state.selected ? ' sel' : '');
    d.style.left = (x * scale) + 'px';
    d.style.top = ((y - padY) * scale) + 'px';
    d.style.width = Math.max(12, w * scale) + 'px';
    d.style.height = Math.max(12, (h + padY * 2) * scale) + 'px';
    d.dataset.id = el.id;

    const handle = document.createElement('div');
    handle.className = 'handle';
    handle.title = '拖动缩放';
    d.appendChild(handle);

    d.addEventListener('pointerdown', (ev) => startDrag(ev, el, box, scale));
    overlay.appendChild(d);
  });
}

function renderSnapGuides(guides, scale) {
  snapGuidesEl.innerHTML = '';
  for (const g of guides) {
    const line = document.createElement('div');
    if (g.axis === 'x') {
      line.className = 'guide-v';
      line.style.left = (g.pos * scale) + 'px';
    } else {
      line.className = 'guide-h';
      line.style.top = (g.pos * scale) + 'px';
    }
    snapGuidesEl.appendChild(line);
  }
}

function startDrag(ev, el, origBox, scale) {
  ev.preventDefault();
  ev.stopPropagation();
  const wasSelected = state.selected === el.id;
  state.selected = el.id;
  if (!wasSelected) {
    renderList();
    renderProps();
    updateQuickBar();
    layoutOverlay();
  }

  const isResize = ev.target.classList.contains('handle');
  const startX = ev.clientX;
  const startY = ev.clientY;
  const origX = el.x;
  const origY = el.y;
  const origH = el.height || 0;
  const origSize = el.size || 0;
  const origR = el.radius || 0;
  const origW = el.w || 0;
  const origRectH = el.h || 0;
  const [W, H] = SIZE[state.orientation];

  const snapX = [W / 2, SAFE_MARGIN, W - SAFE_MARGIN];
  const snapY = [H / 2, SAFE_MARGIN, H - SAFE_MARGIN];
  (state.boxes || []).forEach((b) => {
    if (b.id === el.id) return;
    const [bx, by, bw, bh] = b.box;
    snapX.push(bx + bw / 2);
    snapY.push(by + bh / 2);
  });

  const boxDx = origBox[0] + origBox[2] / 2 - origX;
  const boxDy = origBox[1] + origBox[3] / 2 - origY;
  let moved = false;

  function move(e) {
    const dx = (e.clientX - startX) / scale;
    const dy = (e.clientY - startY) / scale;
    if (Math.abs(dx) > 1 || Math.abs(dy) > 1) moved = true;
    const guides = [];

    if (isResize) {
      if (el.type === 'digits') {
        el.height = Math.round(Math.max(40, Math.min(1200, origH + dy)));
        dragHud.textContent = `高度 ${el.height}px`;
      } else if (el.type === 'analog') {
        el.radius = Math.round(Math.max(80, Math.min(540, origR + Math.max(dx, dy) * 0.6)));
        dragHud.textContent = `半径 ${el.radius}px`;
      } else if (el.type === 'calendar' || el.type === 'weather'
                 || el.type === 'agents' || el.type === 'music') {
        el.w = Math.round(Math.max(320, Math.min(W - 20, origW + dx * 2)));
        el.h = Math.round(Math.max(260, Math.min(H - 40, origRectH + dy)));
        dragHud.textContent = `${TYPE_LABEL[el.type]} ${el.w} × ${el.h}`;
      } else if (el.type === 'progress' && el.shape === 'ring') {
        el.radius = Math.round(Math.max(40, Math.min(540, origR + Math.max(dx, dy) * 0.6)));
        dragHud.textContent = `半径 ${el.radius}px`;
      } else if (el.type === 'progress' || el.type === 'rect') {
        el.w = Math.round(Math.max(20, Math.min(W, origW + dx * 2)));
        if (el.type === 'rect') {
          el.h = Math.round(Math.max(1, Math.min(800, origRectH + dy)));
          dragHud.textContent = `${el.w} × ${el.h}`;
        } else {
          dragHud.textContent = `宽度 ${el.w}px`;
        }
      } else if (el.type === 'text') {
        el.size = Math.round(Math.max(12, Math.min(340, origSize + dy * 0.7)));
        dragHud.textContent = `字号 ${el.size}px`;
      }
      dragHud.classList.remove('hidden');
      schedulePreview(45);
    } else {
      let nx = Math.round(origX + dx);
      let ny = Math.round(origY + dy);

      if (!e.altKey) {
        const thresh = 14 / scale;
        const centerX = nx + boxDx;
        for (const tx of snapX) {
          if (Math.abs(centerX - tx) < thresh) {
            nx = Math.round(tx - boxDx);
            guides.push({ axis: 'x', pos: tx });
            break;
          }
        }
        const centerY = ny + boxDy;
        for (const ty of snapY) {
          if (Math.abs(centerY - ty) < thresh) {
            ny = Math.round(ty - boxDy);
            guides.push({ axis: 'y', pos: ty });
            break;
          }
        }
      }
      el.x = nx;
      el.y = ny;

      const domBox = overlay.querySelector(`.box[data-id="${el.id}"]`);
      if (domBox) {
        const deltaX = el.x - origX;
        const deltaY = el.y - origY;
        const padY = origBox[3] < 22 ? (22 - origBox[3]) / 2 : 0;
        domBox.style.left = ((origBox[0] + deltaX) * scale) + 'px';
        domBox.style.top = ((origBox[1] + deltaY - padY) * scale) + 'px';
      }
      renderSnapGuides(guides, scale);
      dragHud.textContent = `X ${el.x}  ·  Y ${el.y}`;
      dragHud.classList.remove('hidden');
      schedulePreview(55);
    }
  }

  function up() {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    snapGuidesEl.innerHTML = '';
    dragHud.classList.add('hidden');
    if (moved) {
      commit(true);
      renderProps();
    }
  }

  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
}

/* ---------- Add Elements ---------- */

function addElement(type) {
  const arr = elements();
  const [W, H] = SIZE[state.orientation];
  const id = type + '_' + Date.now().toString(36).slice(-4);
  let el;
  if (type === 'digits') {
    el = {
      id, type: 'digits', style: 'bevel', value: '{HH}:{MM}',
      x: Math.round(W / 2), y: Math.round(H * 0.28),
      height: Math.round(Math.min(W, H) * 0.44),
      color: '#edf3ff', accent: '#ffb04a', align: 'center',
      weight: 740, max_width: Math.round(W * 0.88),
      colon_style: 'dots', colon_blink: false,
      ghost: true, ghost_opacity: 0.09, glow: 0.2, slant: 0.04,
      gap_ratio: 0.12, opacity: 1.0, visible: true,
    };
  } else if (type === 'analog') {
    el = {
      id, type: 'analog', style: 'swiss',
      x: Math.round(W / 2), y: Math.round(H * 0.42),
      radius: Math.round(Math.min(W, H) * 0.34),
      color: '#f4f6fa', accent: '#e63946',
      face_color: '#11151f', border_color: '#2b3446',
      show_seconds: true, show_numbers: false, smooth_sweep: true,
      glow: 0.0, opacity: 1.0, visible: true,
    };
  } else if (type === 'calendar') {
    const isLand = state.orientation === 'landscape';
    el = {
      id, type: 'calendar', style: 'card',
      x: Math.round(W / 2), y: isLand ? 90 : 480,
      w: isLand ? 1280 : 940, h: isLand ? 880 : 1140,
      lang: 'zh', week_start: 'mon', align: 'center',
      color: '#e2eaf6', accent: '#ffb04a', today_text_color: '#080a0f',
      weekend_color: '#ff8c6b', muted_color: '#5c6d87',
      card_color: '#0e141f', border_color: '#202b3e',
      highlight_style: 'circle', show_header: true,
      show_other_months: true, show_grid: true, radius: 28,
      opacity: 1.0, visible: true,
    };
  } else if (type === 'weather') {
    const isLand = state.orientation === 'landscape';
    el = {
      id, type: 'weather', mode: 'full', style: 'card',
      x: Math.round(W / 2), y: isLand ? 60 : 230,
      w: isLand ? 1960 : 950, h: isLand ? 865 : 1740,
      city: '自动定位', lat: 31.2304, lon: 121.4737, auto_location: true,
      unit: 'C', lang: 'zh', align: 'center',
      color: '#edf4ff', accent: '#ffb04a', muted_color: '#7c8fa8',
      card_color: '#0d1522', border_color: '#1f2d44',
      bar_low_color: '#4ea8ff', bar_high_color: '#ffb04a',
      radius: 30, opacity: 1.0, visible: true,
    };
  } else if (type === 'agents') {
    const isLand = state.orientation === 'landscape';
    el = {
      id, type: 'agents', style: 'card', show_mode: 'used',
      x: Math.round(W / 2), y: isLand ? 56 : 220,
      w: isLand ? 1980 : 950, h: isLand ? 865 : 1765,
      lang: 'zh', align: 'center',
      show_balances: true, show_stale: true, show_tokens: true,
      color: '#edf3ff', accent: '#4f9cf9', muted_color: '#7c8fa8',
      card_color: '#0e1420', border_color: '#1f2c42',
      ok_color: '#4fd1a5', warn_color: '#ffb04a', alert_color: '#ff5c6c',
      radius: 28, opacity: 1.0, visible: true,
    };
  } else if (type === 'music') {
    const isLand = state.orientation === 'landscape';
    el = {
      id, type: 'music', style: 'vinyl',
      x: Math.round(W / 2), y: isLand ? 95 : 155,
      w: isLand ? 1980 : 950, h: isLand ? 885 : 1840,
      lang: 'zh', align: 'center',
      show_queue: true, show_volume: true,
      color: '#edf3ff', accent: '#e63946', muted_color: '#7e90aa',
      card_color: '#0e1420', border_color: '#1f2c44',
      radius: 32, opacity: 1.0, visible: true,
    };
  } else if (type === 'progress') {
    el = {
      id, type: 'progress', shape: 'bar', source: 'seconds',
      x: Math.round(W / 2), y: Math.round(H * 0.78),
      w: Math.round(W * 0.62), h: 10, radius: 180, thickness: 10,
      segments: 30, color: '#ffb04a', track_color: '#1b2434',
      align: 'center', glow: 0.25, opacity: 1.0, visible: true,
    };
  } else if (type === 'text') {
    el = {
      id, type: 'text', value: '{DATE}  ·  {WEEK}  ·  {BATT}',
      x: Math.round(W / 2), y: Math.round(H * 0.85),
      size: 44, color: '#9ba8be', align: 'center', font: 'cjk',
      letter_spacing: 3, uppercase: false, bg_color: '', border_color: '',
      pad_x: 32, pad_y: 14, radius: 999, opacity: 1.0, visible: true,
    };
  } else {
    el = {
      id, type: 'rect', value: '',
      x: Math.round(W / 2), y: Math.round(H * 0.74),
      w: Math.round(W * 0.55), h: 4, radius: 2,
      color: '#273449', border_color: '', border_width: 0,
      align: 'center', opacity: 1.0, visible: true,
    };
  }
  arr.push(el);
  state.selected = id;
  commit(true);
  renderProps();
  showToast(`已添加${TYPE_LABEL[type]}`);
}

/* ---------- Save / Sync / Status ---------- */

function setDeviceStatus(text, cls) {
  statusEl.className = 'status' + (cls ? ' ' + cls : '');
  statusEl.querySelector('.txt').textContent = text;
}

async function refreshStatus() {
  try {
    const r = await fetch('/api/status');
    const j = await r.json();
    const lines = (j.raw || '').split('\n').filter(Boolean);
    const active = lines[0] || '';
    const bright = lines[1] || '';
    if (j.ok && active === 'active') {
      setDeviceStatus(`vince 在线${bright ? ' · 亮度 ' + bright : ''}`, 'ok');
    } else {
      setDeviceStatus('vince 未连接', 'err');
    }
  } catch (e) {
    setDeviceStatus('本地模式', 'err');
  }
}

async function saveLocal() {
  try {
    const r = await fetch('/api/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(state.layout),
    });
    const j = await r.json();
    if (j.ok) showToast('已保存到 layouts/current.json', 'ok');
    else showToast('保存失败: ' + (j.error || ''), 'err');
  } catch (e) {
    showToast('保存异常: ' + e.message, 'err');
  }
}

async function syncDevice() {
  const btn = $('#btn-sync');
  btn.disabled = true;
  btn.textContent = '同步中…';
  try {
    const r = await fetch('/api/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(state.layout),
    });
    const j = await r.json();
    if (j.ok) {
      showToast(`已同步 ${screens().length} 屏配置到 vince`, 'ok');
    } else {
      showToast('同步失败: ' + (j.stderr || j.stdout || j.error || 'SSH 未连接'), 'err');
    }
  } catch (e) {
    showToast('同步异常: ' + e.message, 'err');
  }
  btn.disabled = false;
  btn.textContent = '同步到 vince';
  refreshStatus();
}

/* ---------- Simulator Controls ---------- */

function toggleLiveTick() {
  state.liveTick = !state.liveTick;
  const btn = $('#btn-tick');
  btn.classList.toggle('live', state.liveTick);
  btn.textContent = state.liveTick ? '⏸ 暂停' : '▶ 实时';
  clearInterval(tickTimer);
  if (state.liveTick) {
    refreshPreview();
    tickTimer = setInterval(refreshPreview, 1000);
  }
}

/* ---------- Wiring & Shortcuts ---------- */

$('#orient-switch').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b || b.dataset.orient === state.orientation) return;
  state.orientation = b.dataset.orient;
  [...$('#orient-switch').children].forEach((c) =>
    c.classList.toggle('active', c === b));
  bezelEl.classList.toggle('portrait', state.orientation === 'portrait');
  bezelEl.classList.toggle('landscape', state.orientation === 'landscape');
  state.selected = null;
  renderTemplates();
  renderPresets();
  renderList();
  renderProps();
  renderCanvasProps();
  updateQuickBar();
  refreshPreview();
});

$('#left-tabs').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  const tab = b.dataset.tab;
  [...$('#left-tabs').children].forEach((c) => c.classList.toggle('active', c === b));
  document.querySelectorAll('.tab-pane').forEach((p) =>
    p.classList.toggle('active', p.dataset.pane === tab));
});

$('#btn-add-screen').onclick = (e) => {
  e.stopPropagation();
  addScreenMenuEl.classList.toggle('hidden');
};
document.addEventListener('click', (e) => {
  if (!e.target.closest('.add-screen-wrap')) {
    addScreenMenuEl.classList.add('hidden');
  }
});

$('#btn-tap-prev').onclick = () => {
  const arr = screens();
  if (arr.length <= 1) return;
  const prev = (state.screenIndex - 1 + arr.length) % arr.length;
  switchScreen(prev);
  showToast(`◀ 左半屏点按 → 第 ${prev + 1}/${arr.length} 屏：${arr[prev].name}`);
};

$('#btn-tap-sim').onclick = () => {
  const arr = screens();
  if (arr.length <= 1) return;
  const next = (state.screenIndex + 1) % arr.length;
  switchScreen(next);
  showToast(`▶ 右半屏点按 → 第 ${next + 1}/${arr.length} 屏：${arr[next].name}`);
};

document.querySelectorAll('[data-add]').forEach((b) => {
  b.onclick = () => addElement(b.dataset.add);
});

$('#btn-undo').onclick = undo;
$('#btn-redo').onclick = redo;
$('#btn-save').onclick = saveLocal;
$('#btn-sync').onclick = syncDevice;
$('#btn-tick').onclick = toggleLiveTick;

$('#sim-time').addEventListener('change', (e) => {
  if (state.liveTick) toggleLiveTick();
  state.simTime = e.target.value.trim() || '18:40:24';
  refreshPreview();
});

document.querySelectorAll('.sim-quick button').forEach((b) => {
  b.onclick = () => {
    if (state.liveTick) toggleLiveTick();
    state.simTime = b.dataset.time;
    $('#sim-time').value = state.simTime;
    refreshPreview();
  };
});

$('#sim-batt').addEventListener('input', (e) => {
  state.simBattery = Number(e.target.value);
  $('#sim-batt-val').textContent = state.simBattery + '%';
  schedulePreview(40);
});

$('#btn-bezel').onclick = (e) => {
  state.showBezel = !state.showBezel;
  e.target.classList.toggle('active', state.showBezel);
  bezelEl.classList.toggle('no-bezel', !state.showBezel);
  setTimeout(layoutOverlay, 220);
};

$('#btn-guides').onclick = (e) => {
  state.showGuides = !state.showGuides;
  e.target.classList.toggle('active', state.showGuides);
  layoutOverlay();
};

$('#btn-safe').onclick = (e) => {
  state.showSafe = !state.showSafe;
  e.target.classList.toggle('active', state.showSafe);
  layoutOverlay();
};

$('#stage').addEventListener('pointerdown', (e) => {
  if (e.target === $('#stage') || e.target === bezelEl || e.target === overlay) {
    if (state.selected !== null) {
      state.selected = null;
      renderList();
      renderProps();
      updateQuickBar();
      layoutOverlay();
    }
  }
});

quickBar.addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  const act = b.dataset.act;
  if (act === 'center-x') alignSelected('x');
  else if (act === 'center-y') alignSelected('y');
  else if (act === 'up') moveLayer(state.selected, 1);
  else if (act === 'down') moveLayer(state.selected, -1);
  else if (act === 'dup') duplicateSelected();
  else if (act === 'del') deleteSelected();
});

$('#import-file').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    state.layout = parsed;
    ensureLayoutShape();
    state.screenIndex = 0;
    state.selected = null;
    refreshAll(true);
    showToast('已导入布局 JSON', 'ok');
  } catch (err) {
    showToast('JSON 格式无效: ' + err.message, 'err');
  }
  e.target.value = '';
});

window.addEventListener('keydown', (e) => {
  const tag = (e.target.tagName || '').toLowerCase();
  const inInput = tag === 'input' || tag === 'textarea' || tag === 'select';

  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault();
    saveLocal();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
    if (inInput) return;
    e.preventDefault();
    if (e.shiftKey) redo();
    else undo();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd') {
    if (inInput) return;
    e.preventDefault();
    duplicateSelected();
    return;
  }
  if (inInput) return;

  if (e.code === 'Space') {
    e.preventDefault();
    toggleLiveTick();
    return;
  }
  if (e.key === 'Escape' && state.selected !== null) {
    state.selected = null;
    renderList();
    renderProps();
    updateQuickBar();
    layoutOverlay();
    return;
  }

  const el = current();
  if (!el) return;

  if (e.key === 'Delete' || e.key === 'Backspace') {
    e.preventDefault();
    deleteSelected();
    return;
  }
  const step = e.shiftKey ? 20 : 2;
  if (e.key === 'ArrowLeft') { e.preventDefault(); el.x -= step; commit(true); renderProps(); }
  else if (e.key === 'ArrowRight') { e.preventDefault(); el.x += step; commit(true); renderProps(); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); el.y -= step; commit(true); renderProps(); }
  else if (e.key === 'ArrowDown') { e.preventDefault(); el.y += step; commit(true); renderProps(); }
});

window.addEventListener('resize', layoutOverlay);

/* ---------- Bootstrap ---------- */

(async function init() {
  await loadPresetsAndTemplates();
  const saved = localStorage.getItem(STORAGE_KEY);
  if (saved) {
    try {
      state.layout = JSON.parse(saved);
      ensureLayoutShape();
      state.screenIndex = state.layout.active_screen || 0;
    } catch (e) {
      await loadServerLayout();
    }
  } else {
    await loadServerLayout();
  }
  pushHistory();
  renderScreenBar();
  renderTemplates();
  renderPresets();
  renderList();
  renderProps();
  renderCanvasProps();
  updateQuickBar();
  refreshPreview();
  refreshStatus();
  setInterval(refreshStatus, 15000);
})();
