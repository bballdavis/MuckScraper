# Upstream PRs for grregis/MuckScraper: worker CPU

Five small branches, each off `upstream/main` and independent of the others (the full suite is green on each, and on all five merged together: 814 passed, 28 skipped). Branch names are on the fork, `bballdavis/MuckScraper`. The commits are authored as bballdavis and not signed yet; sign them on your Mac (Remote Control) like the earlier `upstream/*` branches, then push and open each PR into `grregis/muckscraper` `main`. The CHANGELOG entries sit in different spots of `### Changed`, so merging them one after another should need at most a trivial rebase.

Measured on a synthetic set shaped like the live data (6,000 stories from the last week, 23,000 articles with 768-dim embeddings, 60 outlets), one core. Decisions and output were compared before and after in each benchmark and were identical.

Suggested order, biggest win first: 4, 2, 3, 1, 5.

---

## 1. `upstream/nh3-sanitizer`

**Title:** Clean article HTML with nh3 instead of bleach

**Body:**

Every scraped article goes through `bleach` (html5lib, pure Python) at least twice. `nh3` is the Rust binding to ammonia and does the same job much faster.

- `aggregator/html_safety.py`: `sanitize_html` now uses `nh3` with the same tag and attribute allowlist, and a new `clean_inline` replaces the `bleach.clean(text, strip=True)` calls in the scraper. `bleach` is no longer imported by the scraper.
- A tag that is stripped and used to separate words (`<div>a</div><div>b</div>`) still leaves a newline, as bleach did.
- Stripped tags keep their text, as before. Script and style text is kept, as bleach kept it.
- `nh3` is added to `requirements.txt`.

Where they differ: badly nested HTML (a `<section>` inside a `<p>`) is repaired by the HTML5 rules rather than html5lib's, and entities are written as characters (`&copy;` becomes the character). Both are safe; the allowlist is unchanged. Tests cover the newline behaviour, inline cleaning, and agreement with bleach on well-formed article HTML.

---

## 2. `upstream/copy-check-incremental`

**Title:** Skip stories already checked for copied articles

**Body:**

The copied-articles step compared every recent story's articles on every run, rebuilding word sets each time. On a repeat run with nothing new that was about 22 s of CPU for 4,300 multi-outlet stories.

- Each article's text is kept as hashed 8-word shingles instead of rebuilding word sets.
- A story whose articles were all checked after they were fetched is skipped. A story is checked again when it gains an article.
- The marks it sets are unchanged, and the run's metrics count only the stories it checked.

A repeat run with no new articles drops from about 22 s to 0.06 s of CPU. Tests: the hashed containment matches the word-set containment, and (against Postgres, skipped without `API_TEST_DATABASE_URL`) a story is checked once and again only when it gains an article.

---

## 3. `upstream/scrape-parse-once`

**Title:** Parse each scraped page once

**Body:**

A scrape parsed the same HTML several times with `html.parser`: for the metadata, the variant links and the byline, and again after a second download when readability could not read the page.

- The steps share one lxml parse (kept per thread, released when the scrape ends).
- `response.text` is read once per page.
- `extract_article_html_bs4` takes the page the caller already fetched and has already run readability on, so it is neither downloaded again nor sent through readability again.
- `author_from_html` accepts an already-parsed page.

Scraped text, metadata and byline are unchanged. On a mix of readable, JSON-LD-only and unreadable pages: 64 ms to 35 ms of CPU per page, and 75 downloads for 60 pages becomes 60. Tests cover the shared parse, the bs4 fallback not downloading again, and the release after a scrape.

---

## 4. `upstream/grouping-pool`

**Title:** Match new articles against an in-memory pool of recent stories

**Body:**

This is the largest cost in a pipeline run. For each new article, grouping tokenised every story title in the week's pool and asked Postgres for the nearest embedding among all those stories' articles (an exact scan that reads every 3 KB vector). Past about 4,100 stories the 8,192-entry `normalize_title_tokens` cache is also scanned cyclically and never hits. At 6,000 stories that is about 178 ms per article.

- New `news_fetcher/recent_pool.py`: a batch loads `(id, title, headline)` rows instead of every Story object (summaries and deep reports included). Titles are indexed by word, so only stories sharing three or more words are tested. Article embeddings of the pool live in one unit-length float32 matrix, so the nearest article is one dot product (cosine similarity). The matrix is topped up by article id on each batch and fully re-read every 10 minutes, which also notices articles moved or deleted by the grouping review.
- `find_matching_story_with_metadata` uses the pool when it is given one, and still matches a plain list of Story objects the old way (grouping review, tests).
- The `normalize_title_tokens` cache is raised to 32,768 entries.

Same decisions: same title rules over the same stories in the same order, and the same similarity as `1 - cosine distance`. Matching one article goes from 178 ms to 2.2 ms. Memory is about 3 KB per article in the pool (about 70 MB at 23,000 articles). The first batch after a start reads the pool's vectors once (about 4 s). Tests compare the title index with the plain scan on random titles, check the nearest-cosine search, and (against Postgres, skipped without `API_TEST_DATABASE_URL`) check top-ups, moves and articles stored in the same batch.

---

## 5. `upstream/outlet-duplicate-cache`

**Title:** Keep each outlet's recent article texts for the duplicate-page check

**Body:**

The check for a login or error page repeated across an outlet loaded ten whole article bodies from the database for every new article.

- It now reads each outlet's last ten texts (first 2,000 characters) once, keeps them for 10 minutes, and adds each article ingestion stores.
- The audit in `maintenance.py` passes `exclude_article_id` and has just edited articles, so it still reads the database.

Per new article: 9.1 ms plus ten bodies read, down to 4.7 ms. A page edited elsewhere is seen within ten minutes.
