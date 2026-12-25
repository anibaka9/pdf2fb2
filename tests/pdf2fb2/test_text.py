"""Нормализация текста (`text`): нижний слой, общий для проверок, сверки и судьи."""

from pdf2fb2.text import norm_key, norm_text, squash, words


def test_norm_key():
    assert norm_key("  Глава 12.  Итоги ") == norm_key("глава 3. итоги")


def test_words_and_squash():
    assert norm_text("Ёлка\u00adми ﬁ") == "елками fi"
    assert words("Ёлки-палки, x_2 — 3D!") == ["елки", "палки", "x", "2", "3d"]
    assert squash("по\u00adвидимому, «так»") == "повидимомутак"
