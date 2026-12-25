# Утверждения о страницах: формат

*Перенесено дословно из `README.md`, раздел «Разработка» (2026-12-25, этап 24k). Классы дефектов — [`docs/reference/defects.md`](defects.md); как утверждения считает bench — [`docs/guides/bench.md`](../guides/bench.md).*

**Каталог дефектов и утверждения о страницах** ([`docs/research/2026-12-24-evals.md`](../research/2026-12-24-evals.md), разд. 5.1–5.2 А). Классы бед книги с весами и тем, кто их ловит, — в [`defects.toml`](../../packages/pdf2fb2-lab/src/pdf2fb2_lab/defects.toml). Утверждения — проверяемые кодом факты «как должно быть» о местах книги, файл `~/books/samples/assertions/<имя PDF>.txt`, строка на утверждение:

```
43   para "надо было выучить, а точнее" "вызубрить философию"   P3  # подпись портрета не вклеена в фразу
*    absent "http://free-culture.org/get-it"                    T5  # колонтитул
13   heading "I. Как" page=13 tol=1                             S4  # заголовок на своей странице
171  footnote "Председателем этого Совета" ref="Совета Министров СССР"  N1
*    nochars U+E000-U+F8FF                                       T3
```

Страница PDF (или `*`), вид, фразы в кавычках и параметры, класс дефекта из каталога, комментарий. Виды: `present`, `absent`, `para`, `apart`, `before`, `heading` (`level=`, `page=`, `tol=`, `under=`), `noheading`, `footnote` (`ref=`), `noteref`, `in`/`notin` элемент (`cite`, `epigraph`, `poem`, `subtitle`, `table`, `text-author`, `title`, `notes`), `nochars`, `short`, `count`. Фразы сравниваются как в покрытии слов (регистр, ё, пунктуация и переносы не важны), `raw` — как есть. Утверждение пишется по самому PDF — как должно быть, а не как сейчас. `bench` считает их для каждой книги (столбец «утв.», итог по классам) и в разнице с прошлым прогоном перечисляет, какие утверждения сломались и какие стали выполняться. Проверить одну книгу:

```sh
uv run pdf2fb2-lab assertions книга.fb2 ~/books/samples/assertions/книга.txt        # невыполненные
uv run pdf2fb2-lab assertions книга.fb2 файл.txt --all                              # все
```
