# Title
Let readers mark stories and articles read

## Body
A signed-in reader can mark a story read from a Headlines card (Mark as read, with a twelve second Undo) or from the story or article page. Read stories drop out of that reader's Headlines, with a note saying how many are hidden. A new Recently read page (in the sidebar) lists what they have read, newest first, with search and a Mark unread button that brings a story back.

- Per reader. Other readers and signed-out visitors see no change. RSS and JSON feeds still list every story.
- New `read_items` table (`aggregator/models.py`, migration `c3a8e5d1b7f4` on top of `d3b8f6a1e2c9`; it skips creating the table if `create_all` already made it).
- `aggregator/reads.py` holds the store (mark, unmark, lookups, search). `aggregator/blueprints/reading.py` has `POST/DELETE /read/<story|article>/<id>` and `/read`. Both need an account; POST/DELETE are CSRF-protected like the other forms.
- UI is `static/js/reads.js` and `static/css/reads.css` plus small edits to `headlines_feed.html`, `story.html`, `article.html` and `sidebar_nav.html`.
- Marking is idempotent: marking again moves the item to the top of Recently read.

Tests: `tests/test_reads.py` (sqlite) covers hiding on Headlines, per-user state, ordering, search (including LIKE wildcards), the toggle on story and article pages, signed-out pages and bad targets. `tests/test_settings_migration.py` asserted a single hard-coded head; it now asserts one head. The full suite passes (791). I also ran the migration up, up again and down on Postgres, and clicked through Headlines, the story page and Recently read in a browser.

This is a feature, so happy to turn it into an issue first or to change the shape if you would rather it work differently (for example a per-reader "hide read" switch instead of always hiding).

Screenshots:

![Headlines with Mark as read](https://raw.githubusercontent.com/bballdavis/MuckScraper/staging/pr-bodies/pr-bodies/img/read-headlines.png)

![Recently read](https://raw.githubusercontent.com/bballdavis/MuckScraper/staging/pr-bodies/pr-bodies/img/read-recently-read.png)

![Story page toggle](https://raw.githubusercontent.com/bballdavis/MuckScraper/staging/pr-bodies/pr-bodies/img/read-story.png)
