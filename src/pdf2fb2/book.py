"""Модель книги — то, из чего собирается FB2.

Каждый блочный элемент хранит `sources`: идентификаторы блоков источника (IR), из которых
он получен. По ним проверки полноты убеждаются, что ничего не потеряно и не задвоено.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# --- строчные элементы -------------------------------------------------------


@dataclass
class Text:
    text: str


@dataclass
class Styled:
    """Оформление: strong, emphasis, sup, sub, code, strikethrough."""

    style: str
    children: list[Inline]

    STYLES = frozenset({"strong", "emphasis", "sup", "sub", "code", "strikethrough"})

    def __post_init__(self) -> None:
        if self.style not in self.STYLES:
            raise ValueError(f"неизвестный стиль: {self.style}")


@dataclass
class NoteRef:
    """Ссылка на сноску: в FB2 — <a l:href="#id" type="note">label</a>."""

    note_id: str
    label: str


@dataclass
class Link:
    href: str
    children: list[Inline]


@dataclass
class InlineImage:
    image_id: str
    alt: str = ""


Inline = Text | Styled | NoteRef | Link | InlineImage


# --- блоки -------------------------------------------------------------------


@dataclass
class Para:
    inlines: list[Inline]
    sources: list[str] = field(default_factory=list)
    subtitle: bool = False


@dataclass
class EmptyLine:
    sources: list[str] = field(default_factory=list)


@dataclass
class Image:
    image_id: str
    title: str = ""
    sources: list[str] = field(default_factory=list)
    formula: bool = False  # выключная формула картинкой (в FB2 не пишется)


@dataclass
class Cell:
    inlines: list[Inline]
    header: bool = False
    colspan: int = 1
    rowspan: int = 1
    sources: list[str] = field(default_factory=list)  # строки PDF ячейки (этап 19)


@dataclass
class Table:
    rows: list[list[Cell]]
    sources: list[str] = field(default_factory=list)


@dataclass
class Cite:
    """Цитата/выделенный блок; `author` — подпись под ней."""

    paras: list[Para]
    author: list[Para] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


@dataclass
class Poem:
    stanzas: list[list[Para]]
    title: list[Para] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


@dataclass
class Epigraph:
    paras: list[Para]
    author: list[Para] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    poem: Poem | None = None  # стихотворный эпиграф: строки — здесь, `paras` пуст

    def texts(self) -> list[Para]:
        """Все абзацы эпиграфа: проза, строки стихов, подпись."""
        verses = [p for st in self.poem.stanzas for p in st] if self.poem else []
        return self.paras + verses + self.author


Block = Para | EmptyLine | Image | Table | Cite | Poem


@dataclass
class Section:
    title: list[Para] = field(default_factory=list)
    epigraphs: list[Epigraph] = field(default_factory=list)
    content: list[Block | Section] = field(default_factory=list)
    id: str | None = None


@dataclass
class Note:
    id: str
    label: str
    content: list[Block]


@dataclass
class Binary:
    id: str
    content_type: str
    data: bytes


@dataclass
class Author:
    first_name: str = ""
    middle_name: str = ""
    last_name: str = ""
    nickname: str = ""


@dataclass
class Book:
    title: str
    lang: str
    authors: list[Author] = field(default_factory=lambda: [Author(nickname="Неизвестный автор")])
    genres: list[str] = field(default_factory=lambda: ["nonfiction"])
    annotation: list[Para] = field(default_factory=list)
    date: str = ""
    cover_id: str | None = None
    sections: list[Section] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    notes_title: str = "Примечания"
    binaries: list[Binary] = field(default_factory=list)
    src_url: str = ""


def plain(inlines: list[Inline]) -> str:
    """Текст строчных элементов без оформления (подписи сносок — отдельно)."""
    out: list[str] = []
    for x in inlines:
        match x:
            case Text(text=t):
                out.append(t)
            case Styled(children=c) | Link(children=c):
                out.append(plain(c))
            case NoteRef(label=label):
                out.append(label)
            case InlineImage():
                pass
    return "".join(out)


def inline_text(inlines: list[Inline]) -> str:
    """Текст без меток сносок: метка «1» — не слово источника, а ссылка. Над- и подстрочное
    отделено пробелами. Так текст книги сверяют с PDF проверки и этапы с моделью."""
    out: list[str] = []
    for x in inlines:
        match x:
            case NoteRef():
                pass
            case Styled(style="sup" | "sub", children=c):
                out.append(f" {inline_text(c)} ")
            case Styled(children=c) | Link(children=c):
                out.append(inline_text(c))
            case _:
                out.append(plain([x]))
    return "".join(out)


def para(text: str, *sources: str) -> Para:
    """Короткая запись простого абзаца — для тестов и кода сборки."""
    return Para([Text(text)], list(sources))
