// Вычитка в просмотре книги (reader.py, notes.py; docs/evals.md, разд. 15). Кнопка
// «вычитка» в шапке: выделить место (или тапнуть по абзацу) → окно: замечание своими словами,
// «мешает читать» / «мелочь» → сохранить. Замечание сразу уходит на сервер
// (`POST notes`, данные — `notes/<книга>.json` сервиса) с привязкой: элемент `data-s`,
// выделенный текст и смещение в тексте элемента, страница PDF по карте просмотра
// (`pages.json`), ближайший якорь страницы. Замечания подсвечены, по ним можно тапнуть —
// поправить, удалить. Полоса вверху: текущая страница PDF, «просмотрена» (для подсчёта
// «здесь чисто»), прогресс по страницам задания вычитки, список замечаний.
// `read?review=1#pdf-N` — включить вычитку и PDF рядом и встать на начало страницы PDF N.
(() => {
  const btn = document.getElementById('notebtn');
  const BLOCK = 'p, h1, h2, h3, h4, h5, h6, figure, table, li';
  const url = new URL(location.href);
  if (url.searchParams.get('review') === '1') {
    localStorage.setItem('pdf2fb2.review', '1');
    localStorage.setItem('pdf2fb2.split', '1');  // reader_pdf.js включит PDF рядом сам
  }
  let on = false, st = null, map = null, bar = null, sheet = null, list = null, fab = null;
  let raf = 0, curPage = 0, blocks = null, anchors = null;

  const $ = (tag, cls, html) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html !== undefined) e.innerHTML = html;
    return e;
  };
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const inPane = el => !!(el && el.closest('#pdf, #rv-bar, #rv-sheet, #rv-list, #rv-fab, nav.top, nav.toc'));

  async function load() {
    const r = await fetch('notes.json', {cache: 'no-store'});
    st = r.ok ? await r.json() : {notes: [], viewed: {}, task_pages: []};
    try {
      const p = await fetch('pages.json');
      map = p.ok ? await p.json() : null;
    } catch (e) { map = null; }
  }

  async function toggle(v) {
    on = v;
    localStorage.setItem('pdf2fb2.review', v ? '1' : '0');
    btn.textContent = v ? 'выйти из вычитки' : 'вычитка';
    document.body.classList.toggle('review', v);
    if (v && !st) await load();
    if (v && !bar) build();
    paint();
    update();
  }

  function build() {
    bar = $('div', '', '');
    bar.id = 'rv-bar';
    bar.innerHTML = '<span class="rv-pg"></span>' +
      '<button type="button" class="rv-seen"></button>' +
      '<span class="rv-task"></span>' +
      '<button type="button" class="rv-all" title="все замечания">☰ <b>0</b></button>' +
      '<button type="button" class="rv-x" title="выйти из вычитки">✕</button>';
    document.body.appendChild(bar);
    bar.querySelector('.rv-seen').onclick = () => setViewed(curPage, !st.viewed[curPage]);
    bar.querySelector('.rv-all').onclick = showList;
    bar.querySelector('.rv-x').onclick = () => toggle(false);
    fab = $('button', '', '✎ замечание');
    fab.id = 'rv-fab';
    fab.type = 'button';
    document.body.appendChild(fab);
    // pointerdown — раньше, чем телефон снимет выделение
    fab.addEventListener('pointerdown', e => { e.preventDefault(); fromSelection(); });
    document.addEventListener('selectionchange', () => {
      if (!on) return;
      clearTimeout(fab.t);
      fab.t = setTimeout(placeFab, 150);
    });
    document.addEventListener('click', tap);
    addEventListener('scroll', () => {
      if (on && !raf) raf = requestAnimationFrame(() => { raf = 0; update(); });
    }, {passive: true});
    addEventListener('resize', () => on && update());
  }

  // --- где элемент и какая страница PDF ----------------------------------------------------

  function allBlocks() {
    if (!blocks) blocks = [...document.querySelectorAll(BLOCK)].filter(e => !inPane(e) && !e.parentElement.closest(BLOCK));
    return blocks;
  }
  const blockOf = node => {
    const el = node && (node.nodeType === 1 ? node : node.parentElement);
    const b = el && (el.closest('[data-s]') || el.closest(BLOCK));
    return b && !inPane(b) ? (b.closest('h1,h2,h3,h4,h5,h6,table') || b) : null;
  };
  function findBlock(n) {
    if (n.s !== null && n.s !== undefined) {
      const el = document.querySelector(`[data-s="${n.s}"]`);
      if (el) return el;
    }
    return n.k !== undefined && n.k !== null ? allBlocks()[n.k] || null : null;
  }
  function anchorAbove(el) {
    if (!anchors) anchors = [...document.querySelectorAll('[id^="page-"]')];
    let best = null;
    for (const a of anchors) {
      if (a === el || a.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) best = a;
      else break;
    }
    return best;
  }
  // страница PDF (с единицы) на доле f высоты элемента — как pointAt в reader_pdf.js
  function pageOf(el, f) {
    const s = el && el.dataset ? el.dataset.s : undefined;
    const rs = map && s !== undefined && map.els ? map.els[+s] : null;
    if (rs && rs.length) {
      const boxes = rs.filter(r => r.length === 5);
      if (!boxes.length) return rs[0][0] + 1;
      let left = f * boxes.reduce((a, r) => a + r[4] - r[2], 0);
      for (const r of boxes) {
        if (left <= r[4] - r[2]) return r[0] + 1;
        left -= r[4] - r[2];
      }
      return boxes[boxes.length - 1][0] + 1;
    }
    const a = el && anchorAbove(el);
    return a ? +a.id.slice(5) : 0;
  }
  const narrow = () => matchMedia('(max-width: 800px)').matches;
  const lineY = () => (narrow() ? 0.55 : 1) * innerHeight * 0.3;
  function probe() {
    const y = lineY();
    const b = document.body.getBoundingClientRect();
    const x = b.left + Math.min(b.width / 2, 200);
    for (const dy of [0, 8, -8, 16, -16, 32, -32, 64, -64]) {
      const el = blockOf(document.elementFromPoint(x, y + dy));
      if (el) {
        const r = el.getBoundingClientRect();
        return pageOf(el, Math.min(1, Math.max(0, (y - r.top) / (r.height || 1))));
      }
    }
    return 0;
  }
  // начало страницы PDF n в тексте: первый элемент с местом на этой странице
  function startOf(n) {
    if (map && map.els) {
      for (let i = 0; i < map.els.length; i++) {
        if (map.els[i].some(r => r[0] === n - 1)) {
          const el = document.querySelector(`[data-s="${i}"]`);
          if (el) {
            const boxes = map.els[i].filter(r => r.length === 5);
            const tot = boxes.reduce((a, r) => a + r[4] - r[2], 0) || 1;
            let before = 0;
            for (const r of boxes) { if (r[0] === n - 1) break; before += r[4] - r[2]; }
            return [el, before / tot];
          }
        }
      }
    }
    const a = document.getElementById('page-' + n);
    return a ? [a, 0] : null;
  }
  function goPage(n) {
    const hit = startOf(n);
    if (!hit) return;
    const [el, f] = hit;
    const r = el.getBoundingClientRect();
    window.scrollBy(0, r.top + f * r.height - lineY() + 4);
    setTimeout(() => dispatchEvent(new Event('scroll')), 400);  // PDF рядом догонит текст
  }

  // --- полоса --------------------------------------------------------------------------

  function update() {
    if (!on || !bar) return;
    curPage = probe();
    const tp = st.task_pages || [];
    const inTask = tp.includes(curPage);
    bar.querySelector('.rv-pg').innerHTML = curPage
      ? `стр. <b>${curPage}</b>${inTask ? '<span class="rv-in" title="страница задания">★</span>' : ''}` : 'стр. —';
    const seen = bar.querySelector('.rv-seen');
    seen.disabled = !curPage;
    seen.classList.toggle('on', !!st.viewed[curPage]);
    seen.textContent = st.viewed[curPage] ? '✓ просмотрена' : 'просмотрена?';
    const done = tp.filter(p => st.viewed[p]).length;
    bar.querySelector('.rv-task').textContent = tp.length ? `${done}/${tp.length}` : '';
    bar.querySelector('.rv-task').title = 'просмотрено страниц задания';
    bar.querySelector('.rv-all b').textContent = st.notes.length;
    paintPane();
  }

  function paintPane() {
    const pane = document.getElementById('pdf');
    if (!pane) return;
    for (const d of pane.querySelectorAll('.pg')) {
      const n = d.n + 1;
      let b = d.querySelector('.rv-pgseen');
      if (!b) {
        b = $('button', 'rv-pgseen');
        b.type = 'button';
        b.addEventListener('click', e => { e.stopPropagation(); setViewed(n, !st.viewed[n]); });
        d.appendChild(b);
      }
      const v = !!st.viewed[n];
      b.textContent = v ? `✓ стр. ${n} просмотрена` : `стр. ${n} просмотрена?`;
      b.classList.toggle('on', v);
      d.classList.toggle('rv-viewed', v);
      d.classList.toggle('rv-task', (st.task_pages || []).includes(n));
    }
  }

  async function post(body) {
    const r = await fetch('notes', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)});
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  }

  async function setViewed(n, v) {
    if (!n) return;
    try {
      const r = await post({op: 'viewed', page: n, on: v});
      if (r.on) st.viewed[n] = new Date().toISOString(); else delete st.viewed[n];
      update();
    } catch (e) { alert('Не сохранилось: ' + e.message); }
  }

  // --- выделение и тап ------------------------------------------------------------------

  function selInfo() {
    const sel = getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
    const rng = sel.getRangeAt(0);
    const el = blockOf(rng.startContainer);
    if (!el) return null;
    const pre = document.createRange();
    pre.selectNodeContents(el);
    pre.setEnd(rng.startContainer, rng.startOffset);
    const start = pre.toString().length;
    const quote = sel.toString().replace(/\s+/g, ' ').trim();
    if (!quote) return null;
    const len = el.textContent.length;
    const end = el.contains(rng.endContainer) ? start + rng.toString().length : len;
    return {el, start, end: Math.min(end, len), quote, rect: rng.getBoundingClientRect()};
  }

  function placeFab() {
    const s = selInfo();
    if (!s || sheet) { fab.style.display = 'none'; return; }
    fab.style.display = 'block';
    const top = Math.min(innerHeight - 50, s.rect.bottom + 10);
    fab.style.top = `${Math.max(50, top)}px`;
    fab.style.left = `${Math.min(innerWidth - 140, Math.max(8, s.rect.left))}px`;
  }

  function fromSelection() {
    const s = selInfo();
    if (!s) return;
    fab.style.display = 'none';
    const f = s.el.textContent.length ? s.start / s.el.textContent.length : 0;
    open(null, {el: s.el, start: s.start, end: s.end, quote: s.quote, page: pageOf(s.el, f)});
  }

  function tap(e) {
    if (!on || sheet || list) return;
    if (inPane(e.target) || e.target.closest('a, button, textarea, input')) return;
    const sel = getSelection();
    if (sel && !sel.isCollapsed) return;
    const m = e.target.closest('mark.rv');
    if (m) { open(st.notes.find(n => n.id === m.dataset.id)); return; }
    const el = blockOf(e.target);
    if (!el) return;
    const mine = st.notes.filter(n => n.start === null && findBlock(n) === el);
    if (mine.length) { open(mine[0]); return; }
    const r = el.getBoundingClientRect();
    const f = Math.min(1, Math.max(0, (e.clientY - r.top) / (r.height || 1)));
    const quote = el.textContent.replace(/\s+/g, ' ').trim().slice(0, 300);
    open(null, {el, start: null, end: null, quote, page: pageOf(el, f)});
  }

  // --- окно замечания -------------------------------------------------------------------

  function open(note, at) {
    if (sheet) sheet.remove();
    const q = note ? note.quote : at.quote;
    const page = note ? note.page : at.page;
    const whole = note ? note.start === null : at.start === null;
    let sev = note ? note.severity : '';
    sheet = $('div', '', `<div class="rv-q"><span class="muted">${page ? 'стр. ' + page + ' · ' : ''}${whole ? 'абзац' : 'выделено'}:</span> «${esc(q.length > 160 ? q.slice(0, 160) + '…' : q)}»</div>
<textarea placeholder="Что не так? Своими словами: «курсив потерялся», «абзац разорван»…"></textarea>
<div class="rv-row"><button type="button" data-sev="blocker">мешает читать</button>
<button type="button" data-sev="minor">мелочь</button></div>
<div class="rv-row"><button type="button" class="rv-save">Сохранить</button>
${note ? '<button type="button" class="rv-del">Удалить</button>' : ''}
${note && note.start === null ? '<button type="button" class="rv-more">+ ещё</button>' : ''}
<button type="button" class="rv-cancel">Отмена</button><span class="rv-err"></span></div>`);
    sheet.id = 'rv-sheet';
    document.body.appendChild(sheet);
    const ta = sheet.querySelector('textarea');
    ta.value = note ? note.text : '';
    const paintSev = () => sheet.querySelectorAll('[data-sev]').forEach(b => b.classList.toggle('on', b.dataset.sev === sev));
    sheet.querySelectorAll('[data-sev]').forEach(b => b.onclick = () => { sev = sev === b.dataset.sev ? '' : b.dataset.sev; paintSev(); });
    paintSev();
    const close = () => { sheet.remove(); sheet = null; };
    sheet.querySelector('.rv-cancel').onclick = close;
    sheet.querySelector('.rv-save').onclick = async () => {
      const text = ta.value.trim();
      if (!text) { ta.focus(); return; }
      const body = note ? {id: note.id, text, severity: sev} : {
        s: at.el.dataset.s !== undefined ? +at.el.dataset.s : null, k: allBlocks().indexOf(at.el),
        quote: at.quote, start: at.start, end: at.end, page: at.page || null,
        anchor: (anchorAbove(at.el) || {}).id || '', text, severity: sev};
      try {
        const saved = await post({op: 'save', note: body});
        if (body.k !== undefined) saved.k = body.k;
        const i = st.notes.findIndex(n => n.id === saved.id);
        if (i >= 0) st.notes[i] = {...st.notes[i], ...saved}; else st.notes.push(saved);
        close();
        getSelection().removeAllRanges();
        paint();
        update();
      } catch (e) { sheet.querySelector('.rv-err').textContent = 'не сохранилось: ' + e.message; }
    };
    const del = sheet.querySelector('.rv-del');
    if (del) del.onclick = async () => {
      if (!confirm('Удалить замечание?')) return;
      try {
        await post({op: 'delete', id: note.id});
        st.notes = st.notes.filter(n => n.id !== note.id);
        close();
        paint();
        update();
      } catch (e) { sheet.querySelector('.rv-err').textContent = 'не удалилось: ' + e.message; }
    };
    const more = sheet.querySelector('.rv-more');
    if (more) more.onclick = () => {
      const el = findBlock(note);
      close();
      if (el) open(null, {el, start: null, end: null, quote: note.quote, page: note.page});
    };
    if (!narrow()) ta.focus();
  }

  // --- подсветка --------------------------------------------------------------------------

  function unpaint() {
    for (const m of document.querySelectorAll('mark.rv')) {
      const p = m.parentNode;
      while (m.firstChild) p.insertBefore(m.firstChild, m);
      p.removeChild(m);
      p.normalize();
    }
    for (const e of document.querySelectorAll('.rv-el')) e.classList.remove('rv-el');
  }

  function wrap(el, from, to, id, sev) {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const all = [];
    while (w.nextNode()) all.push(w.currentNode);
    let p = 0;
    for (const n of all) {
      const len = n.data.length;
      const x = Math.max(from, p), y = Math.min(to, p + len);
      if (x < y) {
        let t = n;
        if (x > p) t = t.splitText(x - p);
        if (y < p + len) t.splitText(y - x);
        const m = document.createElement('mark');
        m.className = 'rv' + (sev ? ' rv-' + sev : '');
        m.dataset.id = id;
        t.parentNode.insertBefore(m, t);
        m.appendChild(t);
      }
      p += len;
    }
  }

  function paint() {
    unpaint();
    if (!on || !st) return;
    for (const n of st.notes) {
      const el = findBlock(n);
      if (!el) continue;
      if (n.start === null || n.end === null || n.end <= n.start) el.classList.add('rv-el');
      else wrap(el, n.start, n.end, n.id, n.severity);
    }
  }

  function showList() {
    if (list) { list.remove(); list = null; return; }
    list = $('div', '', '');
    list.id = 'rv-list';
    const notes = [...st.notes].sort((a, b) => (a.page || 0) - (b.page || 0));
    list.innerHTML = '<div class="rv-row"><b>Замечания</b><button type="button" class="rv-close">✕</button></div>' +
      (notes.length ? notes.map(n => `<div class="rv-item" data-id="${esc(n.id)}"><span class="muted">стр. ${n.page || '?'}</span> ${esc(n.text.slice(0, 120))}</div>`).join('') :
        '<p class="muted">Пока нет. Выделите место в тексте или тапните по абзацу.</p>');
    document.body.appendChild(list);
    list.querySelector('.rv-close').onclick = showList;
    list.querySelectorAll('.rv-item').forEach(d => d.onclick = () => {
      const n = st.notes.find(x => x.id === d.dataset.id);
      showList();
      const el = n && findBlock(n);
      if (el) {
        el.scrollIntoView({block: 'center'});
        open(n);
      }
    });
  }

  btn.addEventListener('click', () => toggle(!on));
  const start = async () => {
    if (localStorage.getItem('pdf2fb2.review') === '1') await toggle(true);
    const m = location.hash.match(/^#pdf-(\d+)$/);
    if (m) {
      if (!map) await load();
      goPage(+m[1]);
      update();
    }
  };
  addEventListener('hashchange', () => {
    const m = location.hash.match(/^#pdf-(\d+)$/);
    if (m) goPage(+m[1]);
  });
  start();
})();
