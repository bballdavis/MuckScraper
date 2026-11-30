# Title
Index articles.fetched_at

## Body
The quality report, copy detector, opinion linker, headline generator, edition content pass and the scrape blocklist page all select articles fetched since some time (`Article.fetched_at >= since`). There is no index on the column, so each of those scans the whole `articles` table.

This adds `ix_articles_fetched_at` to the model (so fresh installs get it from `create_all`) and a migration for existing installs. The migration uses `CREATE INDEX IF NOT EXISTS`, because `create_app()` and the scheduler run `db.create_all()` and a running install can already have the index by the time the migration runs.

Checked on Postgres 16: fresh bootstrap lands on the new head with the index; upgrading from the previous head creates it; upgrading again with the index already there is a no-op; downgrade drops it. `tests/test_articles_fetched_at_index.py` checks the model declares the index and that the migration chain has one head. The full suite passes.

The migration's parent is the current head (`d3b8f6a1e2c9`). The Rate bias PR adds one on the same parent, so whichever lands second gets its `down_revision` moved, which I'll do. CHANGELOG has an entry under Changed.
