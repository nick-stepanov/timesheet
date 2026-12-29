(() => {
  const D = window.DAY;
  const $ = (s, el = document) => el.querySelector(s);
  const box = $('#tiles');
  let tiles = D.tiles;
  let state = D;                       // active, today, now
  let offset = 0;                      // разница часов браузера и сервера
  const parse = s => new Date(s).getTime();
  const sync = st => { state = st; offset = Date.now() - parse(st.now); };
  sync(D);

  const elapsed = () => state.active ? Math.max(0, (Date.now() - offset - parse(state.active.started_at)) / 1000) : 0;
  const secondsOf = id => (state.today[id] || 0) * 3600 + (state.active?.direction_id === id ? elapsed() : 0);
  const hm = s => `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}`;
  const hms = s => `${hm(s)}:${String(Math.floor(s) % 60).padStart(2, '0')}`;

  const toastEl = Object.assign(document.createElement('div'), { className: 'toast' });
  document.body.appendChild(toastEl);
  let tt;
  function toast(t) { toastEl.textContent = t; toastEl.classList.add('show'); clearTimeout(tt); tt = setTimeout(() => toastEl.classList.remove('show'), 2600); }

  async function api(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || 'Не удалось сохранить');
    return data;
  }

  // ───── плитки ─────
  function render() {
    box.innerHTML = '';
    tiles.forEach((t, i) => {
      const el = document.createElement('div');
      el.className = 'tile';
      el.tabIndex = 0;
      el.dataset.id = t.id;
      el.innerHTML = '<div class="tn"></div><div class="tp"></div><div class="tt"></div><span class="key"></span><button class="rm" title="Убрать плитку">×</button>';
      el.querySelector('.tn').textContent = t.direction;
      el.querySelector('.tp').textContent = t.project;
      if (i < 9) el.querySelector('.key').textContent = i + 1;
      el.addEventListener('click', e => { if (!e.target.closest('.rm')) toggle(t.id); });
      el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(t.id); } });
      el.querySelector('.rm').addEventListener('click', () => removeTile(t.id));
      box.appendChild(el);
    });
    box.appendChild(addTile());
    tick();
  }

  function tick() {
    let total = 0;
    const ids = new Set(tiles.map(t => t.id));
    for (const [id, h] of Object.entries(state.today)) if (!ids.has(+id)) total += h * 3600;
    box.querySelectorAll('.tile[data-id]').forEach(el => {
      const id = +el.dataset.id;
      const s = secondsOf(id);
      total += s;
      const on = state.active?.direction_id === id;
      el.classList.toggle('on', on);
      const tt = el.querySelector('.tt');
      tt.textContent = on ? hms(s) : hm(s);
      tt.classList.toggle('has', s >= 60);
    });
    if (state.active && !ids.has(state.active.direction_id)) total += elapsed();
    $('#day-total').textContent = hm(total);
    const a = state.active && tiles.find(t => t.id === state.active.direction_id);
    document.title = a ? `${hms(secondsOf(a.id))} · ${a.direction}` : 'Мой день — Табель';
  }
  setInterval(tick, 1000);

  async function toggle(id) {
    const before = state;
    // сразу показываем результат, сервер подтвердит
    const now = new Date(Date.now() - offset);
    const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
    const today = { ...state.today };
    if (state.active) today[state.active.direction_id] = (today[state.active.direction_id] || 0) + elapsed() / 3600;
    state = { ...state, today, active: state.active?.direction_id === id ? null : { direction_id: id, started_at: local } };
    tick();
    try { sync(await api('/api/timer', { direction_id: id })); }
    catch (e) { state = before; toast(e.message); }
    tick();
  }

  async function removeTile(id) {
    tiles = tiles.filter(t => t.id !== id);
    render();
    try { await api('/api/tiles', { direction_id: id, remove: true }); } catch (e) { toast(e.message); }
  }

  // ───── панель выбора направлений ─────
  const picker = $('#picker'), body = $('#picker-body'), search = $('#picker-search');

  function addTile() {
    const el = document.createElement('div');
    el.className = 'tile add';
    el.tabIndex = 0;
    el.innerHTML = '<div class="tn">+ Добавить направление</div><div class="tp">Откроется весь список</div>';
    const open = (scroll = true) => {
      picker.hidden = false; search.value = ''; renderPicker(); search.focus({ preventScroll: !scroll });
      if (scroll) picker.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };
    el.addEventListener('click', () => open());
    el._open = open;
    el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
    return el;
  }

  function renderPicker() {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const have = new Set(tiles.map(t => t.id));
    body.innerHTML = '';
    let shown = 0;
    for (const p of D.catalog) {
      const pmatch = words.every(w => `${p.name} ${p.client}`.toLowerCase().includes(w));
      const list = p.directions.filter(d => pmatch || words.every(w => `${p.name} ${d.name} ${p.client}`.toLowerCase().includes(w)));
      if (!list.length) continue;
      const g = document.createElement('div');
      g.className = 'pgroup';
      const h = document.createElement('div');
      h.className = 'pgroup-h';
      h.textContent = p.name;
      if (p.client) h.appendChild(Object.assign(document.createElement('span'), { textContent: ' · ' + p.client }));
      g.appendChild(h);
      for (const d of list) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'pick-dir' + (have.has(d.id) ? ' on' : '');
        b.textContent = d.name;
        b.addEventListener('click', () => toggleTile(p, d, b));
        g.appendChild(b);
        shown++;
      }
      body.appendChild(g);
    }
    if (!shown) body.innerHTML = '<div class="empty">Ничего не найдено</div>';
  }

  async function toggleTile(p, d, btn) {
    const on = tiles.some(t => t.id === d.id);
    if (on) {
      if (state.active?.direction_id === d.id) { toast('Сначала остановите счётчик на этой плитке'); return; }
      tiles = tiles.filter(t => t.id !== d.id);
    } else {
      tiles.push({ id: d.id, direction: d.name, project: p.name, project_id: p.id });
    }
    btn.classList.toggle('on', !on);
    render();
    try { await api('/api/tiles', { direction_id: d.id, remove: on }); } catch (e) { toast(e.message); }
  }

  search.addEventListener('input', renderPicker);
  search.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); body.querySelector('.pick-dir:not(.on)')?.click(); }
    if (e.key === 'Escape') { picker.hidden = true; }
  });
  $('#picker-done').addEventListener('click', () => { picker.hidden = true; window.scrollTo({ top: 0, behavior: 'smooth' }); });

  // цифры 1–9 — нажать плитку с клавиатуры
  document.addEventListener('keydown', e => {
    if (e.target.matches('input, textarea, select') || e.metaKey || e.ctrlKey || e.altKey || !picker.hidden) return;
    const n = +e.key;
    if (n >= 1 && n <= 9 && tiles[n - 1]) toggle(tiles[n - 1].id);
  });

  if (!tiles.length) $('#day-sub').textContent = 'Добавьте направления, над которыми работаете, — они станут плитками.';
  render();
  if (!tiles.length) box.querySelector('.tile.add')._open(false);   // первый вход — сразу показываем список
})();
