"""Нормализация текста — нижний слой: от него зависят все, сам он не зависит ни от кого.

Одни и те же слова считают покрытие и лишнее (`checks`), сверку эталонов (`refeval`,
`assertions`), профиль и судью; ключ повторов — колонтитулы (`extract`, `witness`).
"""

from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_DIGITS = re.compile(r"\d+")


def norm_text(s: str) -> str:
    """NFKC, нижний регистр, «ё» → «е», без мягких переносов."""
    return unicodedata.normalize("NFKC", s).lower().replace("ё", "е").replace("\u00ad", "")


def words(s: str) -> list[str]:
    """Слова текста (буквы и цифры) после `norm_text`: так их сравнивают все проверки."""
    return _WORD.findall(norm_text(s))


def squash(s: str) -> str:
    """Слова подряд без пробелов и знаков: для поиска цитаты, где пробелы и переносы
    расставлены иначе."""
    return "".join(words(s))


def norm_key(text: str) -> str:
    """Ключ для поиска повторов: без цифр, регистра и лишних пробелов."""
    t = unicodedata.normalize("NFKC", text).lower()
    t = _DIGITS.sub("#", t)
    return re.sub(r"\s+", " ", t).strip()
