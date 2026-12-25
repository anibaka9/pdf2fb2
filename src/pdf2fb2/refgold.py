"""Эталон справочного набора: исходник книги (HTML Gutenberg, LaTeX arXiv и Gutenberg,
HTML вычитанных страниц Викитеки) → последовательность блоков в порядке чтения.

Исходник разбирает pandoc (`pandoc -t json`, AST одинаковый для HTML и LaTeX), дальше —
этот модуль. Блок — `{"k": вид, "text": текст}`; виды: `h` заголовок (с `level`), `p`
абзац, `v` строка стиха (или строка, разорванная `<br>`), `q` абзац цитаты, `li` пункт
списка, `td` ячейка таблицы, `cap` подпись, `code` код. `opt: true` — служебный блок
(шапка и лицензия Gutenberg): в PDF он может быть, а может и не быть — его наличие в книге
не ошибка, а отсутствие не потеря. `dm` — места выключных формул в тексте блока
(книга вправе разорвать там абзац: формула в FB2 — отдельный блок). Сноски — отдельным
списком `notes`: текст и место ссылки (номер блока и позиция в его тексте). Формулы,
картинки, ссылки на номера страниц и библиографию — пропуск (их текста в эталоне нет).

Файл эталона — `~/books/reference/gold/<имя PDF>.json`, оценка книги по нему —
`refeval.py`, как собран набор — `docs/reports/2026-12-24-reference-set.md`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

# служебное Gutenberg: всё до «*** START OF …» включительно и от «*** END OF …»
_PG_START = re.compile(r"\*\*\*\s*START\s*OF\s*(THE|THIS)\s*PROJECT\s*GUTENBERG", re.I)
_PG_END = re.compile(
    r"(\*\*\*\s*END\s*OF\s*(THE|THIS)\s*PROJECT\s*GUTENBERG|End\s*of\s*(the\s*)?Project\s*Gutenberg)",
    re.I,
)
_DROP_SPAN = {"pagenum", "tei-pb", "pageno", "pagenumber", "pgnum"}
_DISPLAY = "\x00display"  # место выключной формулы в тексте блока
_VERSE_DIV = {"poem", "stanza", "tei-lg", "verse", "poetry"}


def pandoc_bin() -> str:
    p = os.environ.get("PDF2FB2_PANDOC") or shutil.which("pandoc")
    if not p:
        local = Path("~/.local/bin/pandoc").expanduser()
        if local.exists():
            return str(local)
        raise RuntimeError("нет pandoc: поставьте (pip install pypandoc-binary) или PDF2FB2_PANDOC")
    return p


def run_pandoc(src: Path, fmt: str, replace: list | None = None) -> dict:
    """Исходник → AST pandoc. LaTeX читается из своей папки (`\\input` относительные).
    `replace` — пары (было, стало[, "re"]): ручные поправки исходника, которые pandoc не
    читает (записываются в манифест набора); с "re" — регулярное выражение."""
    data = src.read_bytes()
    for old, new, *how in replace or []:
        if how and how[0] == "re":
            data = re.sub(old.encode(), new.encode(), data)
        else:
            data = data.replace(old.encode(), new.encode())
    if fmt == "html":
        return _pandoc(_to_utf8(data), fmt, src)
    if fmt == "latex":
        tex = data.decode("utf-8", "replace")
        # лицензия Gutenberg в TeX — окружение PGtext (alltt): pandoc теряет пробелы
        tex = re.sub(r"\\(begin|end)\{PGtext\}", r"\\\1{verbatim}", tex)
        # apacite: \cite<e.g.>{…} — pandoc теряет весь абзац
        tex = re.sub(r"\\(cite[a-zA-Z]*)<[^>]*>", r"\\\1", tex)
        withbbl = _inline_bbl(tex, src.parent)
        if withbbl != tex:
            try:
                return _pandoc(withbbl.encode(), fmt, src)
            except RuntimeError:
                pass  # .bbl чужого стиля pandoc не читает — без списка литературы
        return _pandoc(tex.encode(), fmt, src)
    return _pandoc(data, fmt, src)


# потолок pandoc: на части исходников LaTeX (holdout6, Gutenberg) он раздувался до 12 ГБ и
# подвешивал сервер; с потолком — ошибка, книга без эталона
PANDOC_MEM = "2G"
PANDOC_TIMEOUT = 300


def _pandoc(data: bytes, fmt: str, src: Path) -> dict:
    dropped: list[int] = []
    closed = 0
    for _ in range(200):
        try:
            r = subprocess.run(
                [pandoc_bin(), "-f", fmt, "-t", "json", "+RTS", f"-M{PANDOC_MEM}", "-RTS"],
                input=data,
                capture_output=True,
                cwd=src.parent,
                check=False,
                timeout=PANDOC_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"pandoc: дольше {PANDOC_TIMEOUT} с на {src.name}") from None
        if r.returncode == 0:
            ast = json.loads(r.stdout)
            ast["dropped_lines"] = dropped
            return ast
        # pandoc не понял чужой макрос: строку с ошибкой — в комментарий и снова
        m = re.search(rb'Error at (?:"[^"]*" )?\(line (\d+)', r.stderr)
        if fmt != "latex" or not m:
            raise RuntimeError(r.stderr.decode("utf-8", "replace")[-2000:])
        lines = data.split(b"\n")
        no = int(m.group(1)) - 1
        end = data.rfind(b"\\end{document}")
        if no >= len(lines) - 3 and end > 0 and closed < 3:
            # незакрытая «{» где-то в тексте (TeX стерпел): закрыть перед концом
            data = data[:end] + b"}\n" + data[end:]
            closed += 1
            continue
        if no >= len(lines) or lines[no].startswith(b"%"):
            raise RuntimeError(r.stderr.decode("utf-8", "replace")[-2000:])
        lines[no] = b"%" + lines[no]
        dropped.append(no + 1)
        data = b"\n".join(lines)
    raise RuntimeError(f"pandoc: слишком много ошибок в {src}")


def _to_utf8(data: bytes) -> bytes:
    head = data[:4000].decode("ascii", "replace")
    m = re.search(r"charset=[\"']?([\w-]+)", head, re.I)
    enc = (m.group(1) if m else "utf-8").lower()
    try:
        text = data.decode(enc)
    except (LookupError, UnicodeDecodeError):
        text = data.decode("utf-8", "replace")
    text = re.sub(r"charset=[\"']?[\w-]+", "charset=utf-8", text, count=1, flags=re.I)
    return text.encode("utf-8")


def _inline_bbl(tex: str, folder: Path) -> str:
    """`\\bibliography{…}` → содержимое .bbl рядом (список литературы есть в PDF)."""
    bbls = sorted(folder.glob("*.bbl"))
    if not bbls:
        return tex
    body = bbls[0].read_text(encoding="utf-8", errors="replace")
    return re.sub(r"\\bibliography\{[^}]*\}", lambda _: body, tex, count=1)


# --- AST → блоки ------------------------------------------------------------------------


def _attr(c) -> tuple[str, list[str]]:
    return c[0], c[1]


class _Walker:
    def __init__(self, ast: dict):
        self.blocks: list[dict] = []
        self.notes: list[dict] = []
        self.math = 0
        self.refs, self.labels = _note_links(ast.get("blocks", []))

    # inline → (текст, [(позиция, сноска-блоки | None)])
    def inl(self, xs, out: list[str], refs: list) -> None:
        for x in xs:
            t, c = x.get("t"), x.get("c")
            if t == "Str":
                out.append(c)
            elif t in ("Space", "SoftBreak"):
                out.append(" ")
            elif t == "LineBreak":
                out.append("\n")
            elif t in (
                "Emph",
                "Strong",
                "Underline",
                "Strikeout",
                "Superscript",
                "Subscript",
                "SmallCaps",
            ):
                self.inl(c, out, refs)
            elif t == "Quoted":
                q = "“" if c[0]["t"] == "DoubleQuote" else "‘"
                out.append(q)
                self.inl(c[1], out, refs)
                out.append("”" if q == "“" else "’")
            elif t == "Cite":
                pass  # ссылка на литературу: в PDF «[12]» — номер, не слова
            elif t == "Code":
                out.append(c[1])
            elif t == "Math":
                self.math += 1
                if c[0].get("t") == "DisplayMath":  # граница абзаца тут не ошибка
                    refs.append((len("".join(out)), _DISPLAY))
                out.append(" ")
            elif t in ("RawInline", "Image"):
                pass
            elif t == "Note":  # сноска LaTeX
                refs.append((len("".join(out)), c))
            elif t == "Link":
                ident, classes = _attr(c[0])
                kv = dict(c[0][2])
                href = c[2][0]
                if ident and ident in self.labels:
                    continue  # метка в тексте сноски
                if href.startswith("#") and href[1:] in self.refs.get(ident, ()):  # ссылка
                    refs.append((len("".join(out)), href[1:]))
                    continue
                if href.startswith("#") and href[1:] in self.labels and not ident:
                    refs.append((len("".join(out)), href[1:]))
                    continue
                if "reference-type" in kv or kv.get("reference"):
                    continue  # \ref, \eqref: номер раздела или формулы
                self.inl(c[1], out, refs)
            elif t == "Span":
                _, classes = _attr(c[0])
                if _DROP_SPAN & set(classes):
                    continue
                self.inl(c[1], out, refs)

    def para(self, xs, kind: str, extra: dict | None = None) -> None:
        out: list[str] = []
        refs: list = []
        self.inl(xs, out, refs)
        text = "".join(out)
        # строки, разорванные <br>, — отдельные блоки; сноски — к своей строке
        start = 0
        for part in text.split("\n"):
            end = start + len(part)
            mine = [(p - start, n) for p, n in refs if start <= p <= end]
            self._emit(kind if "\n" not in text or kind != "p" else "v", part, mine, extra)
            start = end + 1

    def _emit(self, kind: str, text: str, refs: list, extra: dict | None) -> None:
        clean = " ".join(text.split())
        if not clean and not refs:
            return
        b = {"k": kind, "text": clean}
        if extra:
            b.update(extra)
        self.blocks.append(b)
        i = len(self.blocks) - 1
        for pos, note in refs:
            # позиция в тексте после схлопывания пробелов — по числу символов до неё
            prefix = " ".join(text[:pos].split())
            off = min(len(prefix), len(clean))
            if note == _DISPLAY:
                b.setdefault("dm", []).append(off)
            elif isinstance(note, list):  # сноска LaTeX: блоки прямо здесь
                ntext = self.text_of(note)
                self.notes.append({"text": ntext, "block": i, "offset": off})
            else:
                self.notes.append({"text": None, "id": note, "block": i, "offset": off})

    def text_of(self, blocks) -> str:
        sub = _Walker.__new__(_Walker)
        sub.blocks, sub.notes, sub.math = [], [], 0
        sub.refs, sub.labels = self.refs, self.labels
        sub.note_text = self.note_text
        sub.walk(blocks, "p")
        return " ".join(b["text"] for b in sub.blocks)

    def walk(self, bs, kind: str) -> None:
        for b in bs:
            t, c = b.get("t"), b.get("c")
            if t in ("Para", "Plain"):
                if self._note_body(c):
                    continue
                self.para(c, kind)
            elif t == "LineBlock":
                for line in c:
                    self.para(line, "v")
            elif t == "Header":
                self.para(c[2], "h", {"level": c[0]})
            elif t == "BlockQuote":
                self.walk(c, "q" if kind == "p" else kind)
            elif t == "Div":
                ident, classes = _attr(c[0])
                if ident == "refs" or {"references", "thebibliography"} & set(classes):
                    # список литературы из .bbl: заголовок «References» печатает класс
                    # документа, в AST его нет — служебная метка (`refeval.has_biblio`)
                    self.blocks.append({"k": "h", "level": 1, "text": "References", "opt": True})
                k = "v" if _VERSE_DIV & set(classes) else kind
                self.walk(c[1], k)
            elif t == "BulletList":
                for item in c:
                    self.walk(item, "li")
            elif t == "OrderedList":
                for item in c[1]:
                    self.walk(item, "li")
            elif t == "DefinitionList":
                for term, defs in c:
                    lab = _first_label(term, self.labels)
                    if lab:
                        self.note_text[lab] = " ".join(self.text_of(d) for d in defs)
                        continue
                    self.para(term, kind)
                    for d in defs:
                        self.walk(d, kind)
            elif t == "Table":
                _, caption, _, head, bodies, foot = c
                self.walk(caption[1], "cap")
                rows = list(head[1])
                for body in bodies:
                    rows += list(body[2]) + list(body[3])
                rows += list(foot[1])
                for row in rows:
                    for cell in row[1]:
                        self.walk(cell[4], "td")
            elif t == "Figure":
                self.walk(c[1][1], "cap")
                self.walk(c[2], kind)
            elif t == "CodeBlock":
                for line in c[1].splitlines():
                    self._emit("code", line, [], None)
            # RawBlock, HorizontalRule, Null — пропуск

    def _note_body(self, inlines) -> bool:
        """Абзац, начинающийся меткой сноски (HTML): это текст сноски, не основной."""
        lab = _first_label(inlines, self.labels)
        if not lab:
            return False
        out: list[str] = []
        self.inl(inlines, out, [])
        self.note_text[lab] = " ".join("".join(out).split())
        return True


def _first_label(inlines, labels: set[str]) -> str | None:
    for x in inlines:
        t, c = x.get("t"), x.get("c")
        if t in ("Space", "SoftBreak"):
            continue
        if t == "Link" and c[0][0] in labels:
            return c[0][0]
        if t in ("Span", "Strong", "Emph", "Superscript") and isinstance(c, list):
            inner = c[1] if t == "Span" else c
            got = _first_label(inner, labels)
            if got:
                return got
        return None
    return None


def _note_links(blocks) -> tuple[dict[str, set[str]], set[str]]:
    """Сноски HTML: пара ссылок, указывающих друг на друга (`id=a href=#b` и `id=b href=#a`);
    первая по порядку — ссылка в тексте, вторая — метка у текста сноски.
    → ({id ссылки: {id метки}}, {id меток})."""
    links: list[tuple[str, str]] = []

    def rec(x) -> None:
        if isinstance(x, dict):
            if x.get("t") == "Link":
                c = x["c"]
                if c[2][0].startswith("#"):
                    links.append((c[0][0], c[2][0][1:]))
            for v in x.values():
                rec(v)
        elif isinstance(x, list):
            for v in x:
                rec(v)

    rec(blocks)
    by_id = {i: h for i, h in links if i}
    refs: dict[str, set[str]] = {}
    labels: set[str] = set()
    seen: set[str] = set()
    for i, h in links:
        if not i or i in seen:
            continue
        seen.add(i)
        if by_id.get(h) == i and h not in refs:
            refs.setdefault(i, set()).add(h)
            labels.add(h)
    # ссылка без id на метку (бывает в старых HTML) — тоже ссылка
    return refs, labels


def from_ast(ast: dict, meta_front: bool = False) -> dict:
    """AST pandoc → эталон: {"blocks", "notes", "math"}. `meta_front` — вынести название,
    авторов и аннотацию из метаданных в начало (LaTeX: `\\maketitle`)."""
    w = _Walker(ast)
    w.note_text = {}
    if meta_front:
        meta = ast.get("meta", {})
        if "title" in meta:
            w.para(_meta_inlines(meta["title"]), "h", {"level": 1})
        for a in _meta_list(meta.get("author")):
            w.para(_meta_inlines(a), "p")
        if "abstract" in meta:
            ab = meta["abstract"]
            if ab.get("t") == "MetaBlocks":
                w.walk(ab["c"], "p")
            else:
                w.para(_meta_inlines(ab), "p")
    w.walk(ast.get("blocks", []), "p")
    notes = []
    for n in w.notes:
        text = n["text"] if n["text"] is not None else w.note_text.get(n.get("id"))
        if text is None:
            continue
        # метка «[1]», «1.» в начале текста сноски — не текст
        text = re.sub(r"^\s*(\[\d+\]|\d+[.)]?|[*†‡§]+)\s+", "", text)
        notes.append({"text": text, "block": n["block"], "offset": n["offset"]})
    blocks = w.blocks
    _mark_gutenberg(blocks)
    return {
        "blocks": blocks,
        "notes": notes,
        "math": w.math,
        "dropped_lines": ast.get("dropped_lines", []),
    }


def _meta_inlines(m) -> list:
    if m.get("t") == "MetaInlines":
        return m["c"]
    if m.get("t") == "MetaString":
        return [{"t": "Str", "c": m["c"]}]
    if m.get("t") == "MetaBlocks":
        out: list = []
        for b in m["c"]:
            if b.get("t") in ("Para", "Plain"):
                out += b["c"] + [{"t": "Space"}]
        return out
    if m.get("t") == "MetaMap":
        return _meta_inlines(m["c"].get("name", {"t": "MetaString", "c": ""}))
    return []


def _meta_list(m) -> list:
    if not m:
        return []
    return m["c"] if m.get("t") == "MetaList" else [m]


def _mark_gutenberg(blocks: list[dict]) -> None:
    """Шапка и лицензия Gutenberg → `opt`. Шапка — до строки «*** START OF …», лицензия —
    от «*** END OF …» (или «End of Project Gutenberg's …») до конца."""
    start = next((i for i, b in enumerate(blocks) if _PG_START.search(b["text"])), None)
    end = next((i for i, b in enumerate(blocks) if _PG_END.search(b["text"])), None)
    # место — по доле текста, а не по числу блоков: строки лицензии — короткие блоки
    pos, total = [], 0
    for b in blocks:
        pos.append(total)
        total += len(b["text"])
    if start is not None and pos[start] < 0.3 * total:
        for b in blocks[: start + 1]:
            b["opt"] = True
    head = start is not None and pos[start] < 0.3 * total
    if end is not None and (end > start if head else pos[end] > 0.5 * total):
        for b in blocks[end:]:
            b["opt"] = True


def build(src: Path, fmt: str, meta_front: bool | None = None, replace: list | None = None) -> dict:
    """Файл исходника → эталон. `fmt`: html или latex."""
    ast = run_pandoc(src, fmt, replace)
    return from_ast(ast, meta_front=(fmt == "latex") if meta_front is None else meta_front)


def save(gold: dict, path: Path, **info) -> None:
    gold = {"version": 1, **info, **gold}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(gold, ensure_ascii=False, indent=0), encoding="utf-8")


REFERENCE = Path("~/books/reference").expanduser()


def manifest(root: Path = REFERENCE) -> list[dict]:
    """`manifest.toml` набора: книга — name, slice, source (путь от корня), fmt, url."""
    import tomllib

    return tomllib.loads((root / "manifest.toml").read_text(encoding="utf-8")).get("book", [])


def build_all(root: Path = REFERENCE, names: list[str] | None = None, log=print) -> list[Path]:
    out = []
    for b in manifest(root):
        if names and b["name"] not in names:
            continue
        gold = build(root / b["source"], b["fmt"], replace=b.get("replace"))
        info = {k: v for k, v in b.items() if k not in ("source", "replace")}
        path = root / "gold" / f"{b['name']}.json"
        save(gold, path, **info)
        opt = sum(1 for x in gold["blocks"] if x.get("opt"))
        log(
            f"{b['name']}: блоков {len(gold['blocks'])} (служебных {opt}),"
            f" заголовков {sum(1 for x in gold['blocks'] if x['k'] == 'h')},"
            f" сносок {len(gold['notes'])}, формул {gold['math']}"
        )
        out.append(path)
    return out
