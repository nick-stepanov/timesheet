(() => {
  const T = window.TABEL;
  const $ = (s, el = document) => el.querySelector(s);
  const days = T.days.map(d => d.iso);
  const rowsEl = $('#rows');

  // справочник направлений
  const dirs = {};
  const options = [];
  for (const p of T.catalog) for (const d of p.directions) {
    dirs[d.id] = { direction_id: d.id, project_id: p.id, project: p.name, direction: d.name,
                   client: p.client, billable: p.billable };
    options.push({ id: d.id, dn: d.name, pn: p.name + (p.client ? ' · ' + p.client : ''),
                   hay: `${p.name} ${d.name} ${p.client}`.toLowerCase() });
  }
  let rows = T.rows.map(r => ({ ...r }));
  let current = null;      // {row, iso, inp}
  let saveMode = false;
  const picked = new Set();

  const fmt = h => (h ? (Math.round(h * 100) / 100).toString().replace('.', ',') : '');
  const fmtTot = h => (Math.round(h * 100) / 100).toString().replace('.', ',');

  function parseHours(s) {
    s = String(s || '').trim().toLowerCase().replace(',', '.').replace(/\s/g, '');
    if (!s) return 0;
    if (s.includes(':')) { const [h, m] = s.split(':'); return (+h || 0) + (+m || 0) / 60; }
    if (/м(ин)?$/.test(s)) return parseFloat(s) / 60;
    const v = parseFloat(s.replace(/ч$/, ''));
    return isNaN(v) ? NaN : v;
  }

  const isLocked = (pid, iso) => T.closedDays.includes(iso) || (T.invoiced[pid] || []).includes(iso);

  async function api(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                 body: JSON.stringify({ user_id: T.userId, ...body }) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || 'Ошибка сохранения');
    return data;
  }

  // короткое уведомление, не отнимает фокус
  const toastEl = Object.assign(document.createElement('div'), { className: 'toast' });
  document.body.appendChild(toastEl);
  let toastTimer;
  function toast(text) {
    toastEl.textContent = text;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove('show'), 2600);
  }

  // ───── отрисовка ─────
  function render() {
    rowsEl.innerHTML = '';
    rows.forEach((row, ri) => {
      const tr = document.createElement('tr');
      const name = document.createElement('td');
      name.className = 'row-name';
      if (saveMode) {
        const cb = Object.assign(document.createElement('input'), { type: 'checkbox', className: 'row-pick' });
        cb.checked = picked.has(row.direction_id);
        cb.addEventListener('change', () => cb.checked ? picked.add(row.direction_id) : picked.delete(row.direction_id));
        name.appendChild(cb);
      }
      const p = Object.assign(document.createElement('div'), { className: 'p', textContent: row.project });
      if (!row.billable) p.appendChild(Object.assign(document.createElement('span'),
        { className: 'tag free', textContent: 'не оплачивается' }));
      name.appendChild(p);
      name.appendChild(Object.assign(document.createElement('div'), { className: 'dname',
        textContent: row.direction + (row.client ? ' · ' + row.client : '') }));
      tr.appendChild(name);

      T.days.forEach((d, di) => {
        const td = document.createElement('td');
        if (d.weekend) td.className = 'weekend';
        const inp = document.createElement('input');
        inp.className = 'cell';
        inp.inputMode = 'decimal';
        inp.dataset.r = ri; inp.dataset.d = di;
        const c = row.cells[d.iso];
        inp.value = c ? fmt(c.h) : '';
        const locked = isLocked(row.project_id, d.iso);
        if (locked || !T.editable) {
          inp.readOnly = true;
          if (locked) { inp.classList.add('locked'); inp.title = 'Период закрыт'; }
        }
        decorate(inp, c);
        inp.addEventListener('focus', () => onFocus(row, d, inp, locked));
        inp.addEventListener('blur', () => commit(row, d.iso, inp));
        inp.addEventListener('keydown', e => onKey(e, ri, di, inp));
        td.appendChild(inp);
        tr.appendChild(td);
      });

      tr.appendChild(Object.assign(document.createElement('td'), { className: 'tot' }));
      tr.lastChild.dataset.rowTotal = ri;
      const del = Object.assign(document.createElement('td'), { className: 'del' });
      if (T.editable) {
        const b = Object.assign(document.createElement('button'), { className: 'x', textContent: '×', title: 'Убрать строку' });
        b.addEventListener('click', () => removeRow(row, b));
        del.appendChild(b);
      }
      tr.appendChild(del);
      rowsEl.appendChild(tr);
    });
    totals();
  }

  function decorate(inp, c) {
    inp.classList.toggle('filled', !!(c && c.h));
    inp.classList.toggle('noted', !!(c && c.n));
    inp.title = c && c.n ? c.n : (inp.classList.contains('locked') ? 'Период закрыт' : '');
  }

  function totals() {
    let week = 0;
    const byDay = Object.fromEntries(days.map(d => [d, 0]));
    rows.forEach((row, ri) => {
      let s = 0;
      for (const iso of days) { const h = row.cells[iso]?.h || 0; s += h; byDay[iso] += h; }
      week += s;
      const el = document.querySelector(`[data-row-total="${ri}"]`);
      if (el) el.textContent = fmtTot(s);
    });
    for (const iso of days) document.querySelector(`[data-foot="${iso}"]`).textContent = byDay[iso] ? fmtTot(byDay[iso]) : '—';
    $('#week-total').textContent = fmtTot(week);
  }

  // ───── ввод часов ─────
  const noteBar = $('#note-bar'), noteInput = $('#note-input'), noteWhere = $('#note-where');

  function onFocus(row, d, inp, locked) {
    current = { row, iso: d.iso, inp };
    inp.select();
    noteWhere.textContent = `${row.direction}, ${d.dow.toLowerCase()} ${d.num}`;
    noteInput.value = row.cells[d.iso]?.n || '';
    noteInput.disabled = locked || !T.editable;
    noteBar.classList.add('show');
  }

  async function commit(row, iso, inp, note) {
    if (inp.readOnly) return;
    const prev = row.cells[iso] || { h: 0, n: '' };
    const h = parseHours(inp.value);
    if (isNaN(h) || h < 0 || h > 24) {
      inp.classList.add('err');
      inp.title = 'От 0 до 24 часов, например 1,5 или 1:30';
      return;
    }
    inp.classList.remove('err');
    const n = note === undefined ? prev.n || '' : note;
    const hr = Math.round(h * 100) / 100;
    if (hr === (prev.h || 0) && n === (prev.n || '')) { inp.value = fmt(prev.h); return; }
    inp.classList.add('saving');
    try {
      const res = await api('/api/entry', { direction_id: row.direction_id, day: iso, hours: hr, note: n });
      if (res.hours || res.note) row.cells[iso] = { h: res.hours, n: res.note };
      else delete row.cells[iso];
      inp.value = fmt(res.hours);
      decorate(inp, row.cells[iso]);
      inp.classList.remove('ok'); void inp.offsetWidth; inp.classList.add('ok');
    } catch (e) {
      inp.classList.add('err'); inp.title = e.message;
      inp.value = fmt(prev.h);
      toast(e.message);
    } finally {
      inp.classList.remove('saving');
      totals();
    }
  }

  function focusCell(r, d) {
    if (r >= rows.length && adder) { openPicker(); return; }
    const el = rowsEl.querySelector(`input[data-r="${r}"][data-d="${d}"]`);
    if (el) el.focus();
  }

  function onKey(e, ri, di, inp) {
    if (e.key === 'Enter' || e.key === 'ArrowDown') { e.preventDefault(); focusCell(ri + 1, di); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); focusCell(ri - 1, di); }
    else if (e.key === 'ArrowRight' && inp.selectionEnd === inp.value.length) { e.preventDefault(); focusCell(ri, di + 1); }
    else if (e.key === 'ArrowLeft' && inp.selectionStart === 0) { e.preventDefault(); focusCell(ri, di - 1); }
    else if (e.key === 'Escape') { inp.value = fmt(current?.row.cells[current.iso]?.h); inp.blur(); }
  }

  noteInput.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); const c = current; noteInput.blur(); c?.inp.focus(); }
  });
  noteInput.addEventListener('change', () => {
    if (current) commit(current.row, current.iso, current.inp, noteInput.value.trim());
  });

  // ───── строки ─────
  const hasRow = did => rows.some(r => r.direction_id === did);

  function addRow(did, silent) {
    if (hasRow(did) || !dirs[did]) return false;
    rows.push({ ...dirs[did], cells: {} });
    rows.sort((a, b) => a.project.localeCompare(b.project, 'ru') || a.direction.localeCompare(b.direction, 'ru'));
    if (!silent) render();
    return true;
  }

  async function removeRow(row, btn) {
    const hasHours = Object.keys(row.cells).length > 0;
    if (hasHours && !btn.classList.contains('confirm')) {
      btn.classList.add('confirm'); btn.textContent = 'Удалить часы?';
      setTimeout(() => { btn.classList.remove('confirm'); btn.textContent = '×'; }, 3000);
      return;
    }
    if (hasHours) {
      try {
        const res = await api('/api/row/delete', { direction_id: row.direction_id, week: days[0] });
        if (res.kept) {
          for (const iso of Object.keys(row.cells)) if (!isLocked(row.project_id, iso)) delete row.cells[iso];
          toast('Часы в закрытом периоде оставлены');
          render(); return;
        }
      } catch (e) { toast(e.message); return; }
    }
    rows = rows.filter(r => r !== row);
    render();
  }

  // ───── панель выбора направлений ─────
  const adder = $('#adder'), picker = $('#picker'), pbody = $('#picker-body'), psearch = $('#picker-search');

  function openPicker(text = '') {
    if (!picker) return;
    const wasHidden = picker.hidden;
    picker.hidden = false;
    psearch.value = text;
    renderPicker();
    psearch.focus({ preventScroll: true });
    if (wasHidden) picker.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  function closePicker() { if (picker) picker.hidden = true; }

  function matches(words) {
    const out = [];
    for (const p of T.catalog) {
      const pmatch = words.every(w => `${p.name} ${p.client}`.toLowerCase().includes(w));
      const list = p.directions.filter(d => pmatch || words.every(w => `${p.name} ${d.name} ${p.client}`.toLowerCase().includes(w)));
      if (list.length) out.push({ p, list });
    }
    return out;
  }

  function renderPicker() {
    const words = psearch.value.toLowerCase().split(/\s+/).filter(Boolean);
    pbody.innerHTML = '';
    const groups = matches(words);
    for (const { p, list } of groups) {
      const g = document.createElement('div');
      g.className = 'pgroup';
      const h = Object.assign(document.createElement('div'), { className: 'pgroup-h', textContent: p.name });
      if (p.client) h.appendChild(Object.assign(document.createElement('span'), { textContent: ' · ' + p.client }));
      if (!p.billable) h.appendChild(Object.assign(document.createElement('span'), { className: 'tag free', textContent: 'не оплачивается' }));
      g.appendChild(h);
      for (const d of list) {
        const b = Object.assign(document.createElement('button'), { type: 'button', textContent: d.name });
        b.className = 'pick-dir' + (hasRow(d.id) ? ' on' : '');
        b.addEventListener('click', () => togglePick(d.id, b));
        g.appendChild(b);
      }
      pbody.appendChild(g);
    }
    if (!groups.length) pbody.innerHTML = '<div class="empty">Ничего не найдено</div>';
  }

  function togglePick(did, btn) {
    const row = rows.find(r => r.direction_id === did);
    if (!row) {
      addRow(did);
      btn.classList.add('on');
    } else if (Object.keys(row.cells).length) {
      toast('В строке есть часы — уберите её крестиком в таблице');
    } else {
      rows = rows.filter(r => r !== row);
      render();
      btn.classList.remove('on');
    }
  }

  if (picker) {
    adder.addEventListener('focus', () => openPicker(adder.value));
    adder.addEventListener('click', () => openPicker(adder.value));
    adder.addEventListener('input', () => { openPicker(adder.value); adder.value = ''; });
    adder.addEventListener('keydown', e => {
      if (e.key === 'ArrowUp' && rows.length) { e.preventDefault(); closePicker(); focusCell(rows.length - 1, 0); }
    });
    psearch.addEventListener('input', renderPicker);
    psearch.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        const words = psearch.value.toLowerCase().split(/\s+/).filter(Boolean);
        const first = matches(words).flatMap(g => g.list).find(d => !hasRow(d.id));
        if (!first) return;
        addRow(first.id);
        closePicker();
        focusCell(rows.findIndex(r => r.direction_id === first.id), 0);
      }
      if (e.key === 'Escape') { closePicker(); adder.blur(); }
    });
    $('#picker-done').addEventListener('click', () => { closePicker(); window.scrollTo({ top: 0, behavior: 'smooth' }); });
    // начали вписывать часы — панель больше не нужна
    rowsEl.addEventListener('focusin', closePicker);
  }

  // ───── как на прошлой неделе ─────
  const copyBtn = $('#copy-prev');
  if (copyBtn) {
    if (!T.prevRows.length) copyBtn.disabled = true;
    copyBtn.addEventListener('click', () => {
      let n = 0;
      for (const did of T.prevRows) if (addRow(did, true)) n++;
      render();
      toast(n ? `Добавлено строк: ${n}` : 'Все строки прошлой недели уже есть');
    });
  }

  // ───── шаблоны ─────
  const chips = $('#tpl-chips');
  function renderChips() {
    if (!chips) return;
    chips.innerHTML = '';
    if (!T.templates.length) {
      chips.innerHTML = '<span class="foot-label">пока нет</span>';
      return;
    }
    for (const t of T.templates) {
      const b = Object.assign(document.createElement('button'), { className: 'chip', textContent: t.name });
      b.title = t.with_hours ? 'Добавит строки и часы' : 'Добавит строки';
      b.addEventListener('click', () => applyTemplate(t));
      chips.appendChild(b);
    }
  }

  async function applyTemplate(t) {
    let added = 0, skipped = 0;
    for (const r of t.rows) {
      if (hasRow(r.direction_id)) continue;
      if (addRow(r.direction_id, true)) added++; else skipped++;
    }
    render();
    let filled = 0;
    if (t.with_hours || t.with_notes) {
      for (const r of t.rows) {
        const row = rows.find(x => x.direction_id === r.direction_id);
        if (!row) continue;
        for (let i = 0; i < 7; i++) {
          const iso = days[i];
          const h = t.with_hours ? (r.hours[i] || 0) : 0;
          const n = t.with_notes ? (r.notes[i] || '') : '';
          if ((!h && !n) || row.cells[iso] || isLocked(row.project_id, iso)) continue;
          const inp = rowsEl.querySelector(`input[data-r="${rows.indexOf(row)}"][data-d="${i}"]`);
          inp.value = fmt(h);
          await commit(row, iso, inp, n);
          filled++;
        }
      }
    }
    const parts = [`«${t.name}»: строк ${added}`];
    if (filled) parts.push(`ячеек заполнено ${filled}`);
    if (skipped) parts.push(`пропущено (в архиве) ${skipped}`);
    toast(parts.join(', '));
  }

  const footMain = $('#foot-main'), footSave = $('#foot-save');
  function setSaveMode(on) {
    if (on && !rows.length) { toast('Сначала добавьте строки'); return; }
    saveMode = on;
    picked.clear();
    if (on) rows.forEach(r => picked.add(r.direction_id));
    footMain.hidden = on;
    footSave.hidden = !on;
    render();
    if (on) { $('#tpl-name').value = ''; $('#tpl-name').focus(); }
  }

  async function saveTemplate() {
    const name = $('#tpl-name').value.trim();
    if (!name) { $('#tpl-name').focus(); toast('Назовите шаблон'); return; }
    const chosen = rows.filter(r => picked.has(r.direction_id));
    if (!chosen.length) { toast('Отметьте хотя бы одну строку'); return; }
    const body = {
      name, with_hours: $('#tpl-hours').checked, with_notes: $('#tpl-notes').checked,
      rows: chosen.map(r => ({
        direction_id: r.direction_id,
        hours: days.map(d => r.cells[d]?.h || 0),
        notes: days.map(d => r.cells[d]?.n || ''),
      })),
    };
    try {
      const res = await api('/api/templates', body);
      T.templates.push({ id: res.id, ...body });
      T.templates.sort((a, b) => a.name.localeCompare(b.name, 'ru'));
      setSaveMode(false);
      renderChips();
      toast(`Шаблон «${name}» сохранён`);
    } catch (e) { toast(e.message); }
  }

  if (footSave) {
    $('#tpl-start').addEventListener('click', () => setSaveMode(true));
    $('#tpl-cancel').addEventListener('click', () => setSaveMode(false));
    $('#tpl-save').addEventListener('click', saveTemplate);
    $('#tpl-name').addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); saveTemplate(); }
      if (e.key === 'Escape') setSaveMode(false);
    });
  }

  render();
  renderChips();
  // пустая неделя — сразу показываем список направлений
  if (picker && !rows.length) openPicker();
})();
