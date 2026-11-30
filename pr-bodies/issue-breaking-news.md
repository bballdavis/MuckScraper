# Title
[feat] Breaking News bar on Headlines, from RSS headlines only

## Body
Headlines is built from editions, which are written after a pipeline run, so a story that breaks between runs doesn't show until the next one. I'd like to add a small Breaking News bar above the edition that fills sooner than that without adding any model or scraping cost.

How it would work:
- A scheduler job polls the general RSS feeds every few minutes (conditional GETs) and stores each headline in a new `feed_entries` table: title, link, outlet, published time. No scrape, no model call, no Google News lookups. Entries are kept three days.
- An event counts as breaking when three or more different outlets carry it within about 90 minutes (matched on shared title words, like the story grouper's quick check), or when a feed marks it ("BREAKING:", "LIVE:", "Developing", "Live updates"), and it doesn't match a story we already had before the event began. Each event shows once, as the entry that reported it first.
- Headlines the pipeline would refuse (ingestion blocks, betting and gambling, promos, opinion, roundups) are neither stored nor counted, so it reuses the existing filters instead of adding its own.
- The bar shows the newest three from the last 12 hours, compact, under the edition line, and refreshes in place. Each card links to the outlet's article.

On cost: the poller is built to stay light. Events start in time order, so each new headline is compared only with the last 90 minutes of events (found through a word index) instead of every event in the window, and a feed whose body hasn't changed since the last poll isn't parsed again. On a synthetic week of data (3,900 entries) marking and clustering takes about 0.6 s per poll, against 7 s for the straightforward version.

What I'd send, if you want it, as two PRs: first the table, the poller, the job and tests; then the bar. Roughly 300 and 200 lines. The fork also has a "summarize this" button on the bar that scrapes the article and writes its summary in the background; I'd leave that out of the first PRs because it leans on a job queue upstream doesn't have, and raise it separately.

A fork of this has run for about five weeks. Open questions for you: whether you want a second feed poller at all (it adds a feed request per feed every few minutes, though it's headlines only and conditional), whether the 3-outlet and 90-minute thresholds are the right defaults, and whether the bar belongs on Headlines only or on All Stories too.
