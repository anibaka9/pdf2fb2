// Книга рядом с PDF (reader.py, pdfview.py). Справа — страницы PDF картинками с сервера
// (`pdf/<страница>/<ширина>`), грузятся по мере прокрутки. Текст ведёт: что стоит на линии
// чтения слева, то подсвечено справа на той же высоте. Щелчок по странице — текст переходит
// к этому месту. Места элементов — `pages.json`: els[i] — прямоугольники элемента с
// `data-s="i"`, [страница, x0, y0, x1, y1] в пунктах PDF или [страница] (место не известно).
// У книги без карты (собранной до неё) — только якоря страниц `page-N`.
//
// Загрузка страниц (решение — docs/decisions/0039, замеры — docs/reports/2026-12-24-pdf-side.md): грузятся только страницы рядом с видимыми,
// ближние к текущей — первыми, не больше трёх разом; ушедшие из вида при быстрой прокрутке
// и вытесненные более нужными отменяются, иначе на медленной сети нужная страница ждёт за
// всеми пролистанными. Если сеть медленная (по прошлым загрузкам чёткая страница шла бы
// дольше 0,4 с) или скорость ещё не известна — по одной загрузке и сначала превью шириной
// 400 (≈ 30 КБ), потом чёткая.
(() => {
  const btn = document.getElementById('pdfbtn');
  const WIDTHS = [400, 800, 1200, 1600];
  let data = null, pane = null, on = false, cur = -1, raf = 0, anchors = null, byPage = null;
  const near = new Set(), loading = new Map();  // страницы рядом с видимыми; загрузки
  let pumpTimer = 0, bps = 0, bigSize = 0;  // скорость сети (байт/с), размер чёткой страницы
  let lastPage = -1, lastMove = 0;  // текущая страница и когда она сменилась


  async function toggle(v) {
    on = v;
    localStorage.setItem('pdf2fb2.split', v ? '1' : '0');
    btn.textContent = v ? 'скрыть PDF' : 'PDF рядом';
    // место в тексте сохраняется: колонка текста меняет ширину, абзацы — высоту
    const keep = v || pane ? probeElement() : null;
    document.body.classList.toggle('split', v);
    if (keep) window.scrollBy(0, keep.el.getBoundingClientRect().top - keep.top);
    if (v && !pane) await build();
    if (v) sync();
  }

  async function build() {
    data = await (await fetch('pages.json')).json();
    pane = document.createElement('div');
    pane.id = 'pdf';
    byPage = data.pages.map(() => []);
    data.els.forEach((rs, i) => rs.forEach(r => byPage[r[0]] && byPage[r[0]].push(i)));
    const frag = document.createDocumentFragment();
    data.pages.forEach(([w, h], n) => {
      const d = document.createElement('div');
      d.className = 'pg';
      d.style.aspectRatio = `${w} / ${h}`;
      d.n = n;
      d.innerHTML = `<span class="pn">${n + 1}</span>`;
      frag.appendChild(d);
    });
    pane.appendChild(frag);
    document.body.appendChild(pane);
    const io = new IntersectionObserver(
      es => {
        for (const e of es) e.isIntersecting ? near.add(e.target) : near.delete(e.target);
        schedule();
      },
      { root: pane, rootMargin: '100% 0px' });
    for (const d of pane.children) io.observe(d);
    pane.addEventListener('click', click);
    addEventListener('scroll', () => {
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; sync(); });
    }, { passive: true });
    addEventListener('resize', () => sync());
  }

  function width() {
    const w = pane.clientWidth * (window.devicePixelRatio || 1);
    return WIDTHS.find(b => b >= w) || WIDTHS[WIDTHS.length - 1];
  }

  function schedule() {
    if (!pumpTimer) pumpTimer = setTimeout(() => { pumpTimer = 0; pump(); }, 100);
  }

  function currentPage() {
    const r = pane.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + paneY());
    const d = hit && hit.closest('.pg');
    return d ? d.n : 0;
  }

  function pump() {
    const c = currentPage();
    // быстрая прокрутка: текущая страница сменилась меньше 150 мс назад — ничего не начинать.
    // Отмена не спасает: начатые загрузки успевают занять канал, и после остановки нужная
    // страница ждёт за ними (3G: 5,5 с на превью в 30 КБ)
    const now = performance.now();
    if (c !== lastPage) { lastPage = c; lastMove = now; }
    if (now - lastMove < 150) { schedule(); return; }
    const want = width();
    // очередь: ближние к текущей странице первыми; страница без картинки важнее, чем
    // чёткая версия уже показанной (как страница на две дальше)
    const rank = d => Math.abs(d.n - c) + (d.dataset.w ? 2 : 0);
    const order = [...near].filter(d => +(d.dataset.w || 0) < want);
    order.sort((a, b) => rank(a) - rank(b));
    // на медленной сети — по одной: три загрузки разом делят канал, и текущая ждёт втрое дольше
    const slow = !bps || bigSize / bps > 0.4;  // скорость ещё не известна — как медленная
    const top = new Set(order.slice(0, slow ? 1 : 3));
    for (const [d, img] of loading) {  // ушедшие из вида и вытесненные важнее — отмена
      if (!top.has(d)) { img.onload = img.onerror = null; img.src = ''; loading.delete(d); }
    }
    for (const d of top) {
      if (loading.has(d)) continue;
      fetchPage(d, !d.dataset.w && slow && want > WIDTHS[0] ? WIDTHS[0] : want, d.n === c);
    }
  }

  function fetchPage(d, w, current) {
    const img = new Image();
    img.alt = '';
    // текущая страница — раньше картинок книги в тексте слева, которые грузятся одновременно
    img.fetchPriority = current ? 'high' : 'low';
    const url = `pdf/${d.n + 1}/${w}`;
    const t0 = performance.now();
    img.onload = () => {
      loading.delete(d);
      const e = performance.getEntriesByName(img.src).pop();
      const bytes = e && e.encodedBodySize;
      if (bytes) {  // скорость по загрузкам не из кэша
        const s = bytes / Math.max((e.responseEnd - e.startTime) / 1000, 0.001);
        bps = bps ? 0.7 * bps + 0.3 * s : s;
        if (w > WIDTHS[0]) bigSize = bigSize ? 0.7 * bigSize + 0.3 * bytes : bytes;
      } else if (!bps && performance.now() - t0 < 50) bps = 1e9;
      const old = d.querySelector('img');
      d.prepend(img);
      if (old) old.remove();
      d.dataset.w = w;
      d.classList.add('ok');
      schedule();
    };
    img.onerror = () => { loading.delete(d); };
    loading.set(d, img);
    img.src = url;
  }

  const narrow = () => matchMedia('(max-width: 800px)').matches;
  // линия чтения: на этой высоте текст слева и место в PDF справа совпадают
  const lineY = () => (narrow() ? 0.55 : 1) * innerHeight * 0.3;
  const paneY = () => pane.clientHeight * 0.3;

  function probeElement() {
    const y = lineY();
    const b = document.body.getBoundingClientRect();
    const x = b.left + Math.min(b.width / 2, 200);
    for (const dy of [0, 8, -8, 16, -16, 32, -32, 64, -64]) {
      const hit = document.elementFromPoint(x, y + dy);
      const el = hit && hit.closest('[data-s], p, h1, h2, h3, h4, h5, h6, figure, table');
      if (el && !(pane && pane.contains(el))) {
        return { el, top: el.getBoundingClientRect().top, y };
      }
    }
    return null;
  }

  function sync() {
    if (!on || !pane) return;
    schedule();
    const pr = probeElement();
    const t = pr && pr.el.closest('[data-s]');
    if (t) {
      const i = +t.dataset.s;
      const b = t.getBoundingClientRect();
      const f = Math.min(1, Math.max(0, (pr.y - b.top) / (b.height || 1)));
      const at = pointAt(data.els[i], f);
      highlight(i);
      scrollPane(at[0], at[1]);
      return;
    }
    highlight(-1);
    const n = anchorPage(lineY());
    if (n !== null) scrollPane(n, 0);
  }

  // место в PDF на доле f высоты элемента: прямоугольники идут подряд, как строки текста
  function pointAt(rs, f) {
    const boxes = rs.filter(r => r.length === 5);
    if (!boxes.length) return [rs[0][0], 0];
    let left = f * boxes.reduce((a, r) => a + r[4] - r[2], 0);
    for (const r of boxes) {
      const hh = r[4] - r[2];
      if (left <= hh) return [r[0], r[2] + left];
      left -= hh;
    }
    const r = boxes[boxes.length - 1];
    return [r[0], r[4]];
  }

  function scrollPane(n, y) {
    const d = pane.children[n];
    if (!d) return;
    const h = data.pages[n][1];
    pane.scrollTop = d.offsetTop + (y / h) * d.offsetHeight - paneY();
  }

  function highlight(i) {
    if (i === cur) return;
    cur = i;
    for (const x of pane.querySelectorAll('.hl')) x.remove();
    if (i < 0) return;
    for (const r of data.els[i]) {
      if (r.length !== 5) continue;
      const [w, h] = data.pages[r[0]];
      const m = document.createElement('div');
      m.className = 'hl';
      m.style.left = `${(r[1] / w) * 100}%`;
      m.style.top = `${(r[2] / h) * 100}%`;
      m.style.width = `${((r[3] - r[1]) / w) * 100}%`;
      m.style.height = `${((r[4] - r[2]) / h) * 100}%`;
      pane.children[r[0]].appendChild(m);
    }
  }

  function anchorPage(y) {
    if (!anchors) anchors = [...document.querySelectorAll('[id^="page-"]')];
    let lo = 0, hi = anchors.length - 1, best = null;
    while (lo <= hi) {  // последний якорь выше линии чтения
      const mid = (lo + hi) >> 1;
      if (anchors[mid].getBoundingClientRect().top <= y) { best = mid; lo = mid + 1; } else hi = mid - 1;
    }
    const a = anchors[best === null ? 0 : best];
    return a ? +a.id.slice(5) - 1 : null;
  }

  function click(e) {
    const d = e.target.closest('.pg');
    if (!d) return;
    const n = [...pane.children].indexOf(d);
    const [w, h] = data.pages[n];
    const b = d.getBoundingClientRect();
    const x = ((e.clientX - b.left) / b.width) * w, y = ((e.clientY - b.top) / b.height) * h;
    let best = null, dist = Infinity;
    for (const i of byPage[n]) {
      for (const r of data.els[i]) {
        if (r[0] !== n || r.length !== 5) continue;
        const dd = Math.max(r[2] - y, y - r[4], 0) * 4 + Math.max(r[1] - x, x - r[3], 0);
        if (dd < dist) { dist = dd; best = [i, r]; }
      }
    }
    let el, f = 0;
    if (best) {
      const [i, r] = best;
      el = document.querySelector(`[data-s="${i}"]`);
      // доля высоты элемента до щелчка — та же, что в pointAt
      const boxes = data.els[i].filter(q => q.length === 5);
      const tot = boxes.reduce((a, q) => a + q[4] - q[2], 0) || 1;
      let before = 0;
      for (const q of boxes) { if (q === r) break; before += q[4] - q[2]; }
      f = (before + Math.min(Math.max(y - r[2], 0), r[4] - r[2])) / tot;
    } else {
      if (!anchors) anchors = [...document.querySelectorAll('[id^="page-"]')];
      el = anchors.filter(a => +a.id.slice(5) - 1 <= n).pop() || anchors[0];
    }
    if (!el) return;
    const eb = el.getBoundingClientRect();
    window.scrollBy(0, eb.top + f * eb.height - lineY());
    el.classList.remove('flash');
    void el.offsetWidth;
    el.classList.add('flash');
  }

  btn.addEventListener('click', () => toggle(!on));
  if (localStorage.getItem('pdf2fb2.split') === '1') toggle(true);
})();
