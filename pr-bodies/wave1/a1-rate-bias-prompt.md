# Title
Rate bias: read more of the article and stop answering Center

## Body
Rate bias on an article gives the model the title and the first 600 characters, the lede, which is the most neutral part of almost any news story, and asks for a bare number. With only that to go on the fast model answers 3 for nearly every article, so the rating tells you nothing.

This changes three things in `news_fetcher/outlet_bias_llm.py` and the prompt:

- The model reads up to 4,000 characters of the article, whitespace collapsed.
- The `outlet_bias.by_article` prompt names what to judge (framing, word choice, sourcing, selection) and says Center has to be earned, not given to any calmly written piece. It asks for `LEAN: <1-5 or unknown>` and a one-line `WHY:`; the reason is only logged for now.
- `_parse_bias_score` reads `LEAN: 3` as well as a bare `3`, and shrugs off what models wrap around a number (`**3**`, `Rating: 3.`, `3/5`). The old parser failed on anything but a bare digit. The outlet-by-name prompt uses the same parser and still works with a bare number.

A migration replaces the stored `outlet_bias.by_article` prompt only where `current_text` still equals `default_text`, so an edited prompt keeps its text and can reset to the new default.

Tests: `tests/test_article_bias_rating.py` covers the parser (including replies that must stay None), what the model is shown, and that the migration's text matches the seeded default. The full suite passes on Postgres 16, and I ran the migration up on a seeded database with an unedited and an edited prompt.

What I have not done is compare ratings before and after on a corpus. In the fork this took the article ratings from almost all Center to a spread across the scale, but that depends on your model, so treat the prompt wording as something to tune. CHANGELOG has an entry under Fixed.

The migration's parent is the current head (`d3b8f6a1e2c9`). the index PR adds one on the same parent, so whichever lands second gets its `down_revision` moved, which I'll do.
