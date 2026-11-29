"""Accent-folded search vectors and title vectors.

Revision ID: c8e1a4d7f2b6
Revises: f2b7c9d1e3a5
Create Date: 2026-11-29

From upstream grregis/MuckScraper's search work (migrations e6f2a9c4b701 and
b3d7f1a9c2e8 there), re-added on this chain: a9c4e2f7b1d5 already created the
search_vector columns without accent folding.

- immutable_unaccent(): "Mbappe" finds "Mbappé". A generated column needs an
  IMMUTABLE expression, so unaccent gets a SQL wrapper.
- search_vector is rebuilt with it (a generated column's expression can't be
  changed in place on Postgres 14, so it is dropped and added again, with its
  GIN index).
- A small generated title_vector on stories (title and headline) and articles
  (title) lets search rank title matches first without reading an article's
  6,000-character search_vector back for every match (aggregator/search.py).

The expressions must match the *_SEARCH_VECTOR_SQL and *_TITLE_VECTOR_SQL
constants in aggregator/models.py. Adding a stored generated column rewrites
its table (about 35 seconds for 130,000 articles in upstream's testing), and
queries wait on it. A database whose search_vector already folds accents (a
fresh install built from the models) is left alone apart from title_vector.
"""
from alembic import op

revision = 'c8e1a4d7f2b6'
down_revision = 'f2b7c9d1e3a5'
branch_labels = None
depends_on = None

STORY_SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(title, ''))), 'A') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(headline, ''))), 'A') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(summary, ''))), 'B') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(left(coalesce(deep_report, ''), 8000))), 'C')"
)
ARTICLE_SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(title, ''))), 'A') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(summary, ''))), 'B') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(source, ''))), 'C') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(left(coalesce(content, ''), 6000))), 'D')"
)
STORY_TITLE_VECTOR_SQL = (
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(title, ''))), 'A') || "
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(headline, ''))), 'A')"
)
ARTICLE_TITLE_VECTOR_SQL = (
    "setweight(to_tsvector('english'::regconfig, immutable_unaccent(coalesce(title, ''))), 'A')"
)


def _folds_accents(table):
    """Whether `table`.search_vector already uses immutable_unaccent."""
    row = op.get_bind().exec_driver_sql(
        "SELECT pg_get_expr(d.adbin, d.adrelid) "
        "FROM pg_attribute a JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
        "WHERE a.attrelid = %s::regclass AND a.attname = 'search_vector' AND NOT a.attisdropped",
        (table,),
    ).fetchone()
    return bool(row and "immutable_unaccent" in row[0])


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    op.execute(
        "CREATE OR REPLACE FUNCTION immutable_unaccent(text) RETURNS text "
        "LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT "
        "AS $$ SELECT public.unaccent('public.unaccent', $1) $$"
    )
    for table, search_sql, title_sql in (
        ("stories", STORY_SEARCH_VECTOR_SQL, STORY_TITLE_VECTOR_SQL),
        ("articles", ARTICLE_SEARCH_VECTOR_SQL, ARTICLE_TITLE_VECTOR_SQL),
    ):
        if not _folds_accents(table):
            op.execute(f"DROP INDEX IF EXISTS ix_{table}_search_vector")
            op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS search_vector")
            # One ALTER, so the table is rewritten once for both columns.
            op.execute(
                f"ALTER TABLE {table} "
                f"ADD COLUMN search_vector tsvector GENERATED ALWAYS AS ({search_sql}) STORED, "
                f"ADD COLUMN IF NOT EXISTS title_vector tsvector GENERATED ALWAYS AS ({title_sql}) STORED"
            )
        else:
            op.execute(
                f"ALTER TABLE {table} "
                f"ADD COLUMN IF NOT EXISTS title_vector tsvector GENERATED ALWAYS AS ({title_sql}) STORED"
            )
        op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_search_vector ON {table} USING gin (search_vector)")


def downgrade():
    # Back to the accent-sensitive vectors a9c4e2f7b1d5 created.
    op.execute("ALTER TABLE articles DROP COLUMN IF EXISTS title_vector")
    op.execute("ALTER TABLE stories DROP COLUMN IF EXISTS title_vector")
    for table, search_sql in (
        ("stories",
         "setweight(to_tsvector('english'::regconfig, coalesce(title, '')), 'A') || "
         "setweight(to_tsvector('english'::regconfig, coalesce(headline, '')), 'A') || "
         "setweight(to_tsvector('english'::regconfig, coalesce(summary, '')), 'B') || "
         "setweight(to_tsvector('english'::regconfig, left(coalesce(deep_report, ''), 8000)), 'C')"),
        ("articles",
         "setweight(to_tsvector('english'::regconfig, coalesce(title, '')), 'A') || "
         "setweight(to_tsvector('english'::regconfig, coalesce(summary, '')), 'B') || "
         "setweight(to_tsvector('english'::regconfig, coalesce(source, '')), 'C') || "
         "setweight(to_tsvector('english'::regconfig, left(coalesce(content, ''), 6000)), 'D')"),
    ):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_search_vector")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS search_vector")
        op.execute(f"ALTER TABLE {table} ADD COLUMN search_vector tsvector GENERATED ALWAYS AS ({search_sql}) STORED")
        op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_search_vector ON {table} USING gin (search_vector)")
