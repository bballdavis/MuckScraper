# Where the scheduler's CPU goes

The scheduler container is one Python process. Its worker threads wait on the
network most of the time, but everything that computes (parsing HTML, matching
titles, clustering headlines, JSON) shares one core, so waste there lengthens
pipeline runs and sets the baseline load of the box. This page records what
was found in the 2026-11-30 review, what was changed, and how to measure it
again.

## What was expensive, and what it is now

Measured on a synthetic set shaped like the live data: 6,000 stories from the
last week, 23,000 articles with 768-dimension embeddings, 3,900 Breaking feed
entries, 60 outlets, on one core of a development machine. The "before"
numbers are dev at 560a406. Decisions and output are compared before and
after in each benchmark (same story for each article, same Breaking flags,
same scraped text, image and byline).

| Where | Before | After |
| --- | --- | --- |
| Matching one new article to a story (title scan and nearest embedding) | 178 ms | 2.2 ms |
| Loading the recent-story pool, per feed batch (about 100 per run) | 129 ms and every story's summary and deep report | 89 ms, ids and titles only |
| Breaking: mark and cluster 3,900 entries (every 5 minutes) | 7.0 s | 0.6 s |
| Scraping one page (mix of readable, JSON-LD-only and unreadable pages) | 64 ms CPU, 75 downloads for 60 pages | 35 ms CPU, 60 downloads |
| Copy check, a repeat run with no new articles (4,300 multi-outlet stories) | 22 s CPU | 0.06 s |
| Duplicate-outlet check per new article | 9.1 ms plus ten article bodies read | 4.7 ms |

**Grouping.** For each new article the old code tokenised every story title in
the week's pool (`normalize_title_tokens`, an 8,192-entry cache). That is two
titles per story, so past about 4,100 stories the cache was scanned cyclically
and almost never hit (the Breaking poller shared it too), and every article
cost about 190 ms. It then asked Postgres for the nearest embedding among all
those stories' articles, an exact scan that reads every 3 KB vector (about 150
ms). `news_fetcher/recent_pool.py` now holds the titles in an inverted index
and the pool's embeddings in one float32 matrix, so one article is a handful of
dictionary lookups and one matrix-vector product. The matrix is topped up by
article id on each batch and re-read in full every 10 minutes (articles moved
by the grouping review or deleted are noticed then). First use after a start
reads the pool's vectors once (about 4 s for 23,000 articles).

Memory: the matrix is 3 KB per article in the pool (about 70 MB at 23,000
articles) and the tokens about 15 MB at 6,000 stories.

**Breaking.** `mark_breaking` compared every headline with every event in a
13-hour window. Events now start in time order, so each headline is compared
with the last 90 minutes of events, found through a word index; the "is it
already a story" check uses the same kind of index; junk-filter verdicts are
kept per entry until a Blocklist rule changes; unchanged feed bodies (feeds
that ignore conditional GETs) are not parsed again; and one HTTP session is
reused for all feeds.

**Scraping.** A page is parsed once with lxml and shared by the image,
metadata, variant and byline readers (they each parsed it with the pure-Python
parser). A page readability could not read used to be downloaded and sent
through readability a second time inside `extract_article_html_bs4`; the
caller now hands it the page it has. HTML sanitising uses `nh3` (Rust), with
`bleach` as the fallback. The retry cache is kept in memory and written at
most every 5 seconds and at the end of each feed batch.

**Smaller.** The duplicate-outlet check keeps each outlet's last ten texts for
10 minutes; the copy check skips stories whose articles were all checked after
they were fetched, and keeps shingle hashes per article.

## Not changed

- Photo focal points: about 2.6 ms per photo, 60 photos per 10 minutes.
- Idle polling (the job queue sleeps on LISTEN/NOTIFY) and the per-minute
  checks: a few small queries each.
- LLM and embedding calls: they wait on the network, not on this machine.

## Sanitiser differences

`nh3` follows the HTML5 tree-building rules, `bleach` uses html5lib, so on
well-formed HTML they agree (a stripped block tag still leaves a newline
between words) and they differ on badly nested HTML (a `<section>` inside a
`<p>`) and in how entities are written (`&copy;` becomes the character).
Stripped tags keep their text, as before. The sanitiser tests and a fuzz
comparison are in `tests/`.

## Measuring again

Per container: `docker stats --no-stream`, idle and during a run. For the
scheduler: `py-spy record -d 180 -f speedscope -o run.json --pid 1` inside the
container (it needs `SYS_PTRACE`), or `py-spy dump --pid 1` a few times.
Postgres: `pg_stat_statements`, or sample `pg_stat_activity` during a run. The
Tasks page shows each run's step timings.
