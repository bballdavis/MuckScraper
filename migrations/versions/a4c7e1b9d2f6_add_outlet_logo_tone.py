"""Outlet logo tone, so a pale logo on a transparent background gets a dark tile.

Revision ID: a4c7e1b9d2f6
Revises: d9f2b5a8c3e7
Create Date: 2026-11-30

"light" marks a logo that would vanish on the web's white tiles; "dark" is
everything else. news_fetcher/outlet_logos.py fills it in (a backfill pass
for logos stored before this column existed).
"""
from alembic import op
import sqlalchemy as sa

revision = 'a4c7e1b9d2f6'
down_revision = 'd9f2b5a8c3e7'
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("outlets")}
    if "logo_tone" not in columns:
        op.add_column("outlets", sa.Column("logo_tone", sa.String(length=8), nullable=True))


def downgrade():
    op.drop_column("outlets", "logo_tone")
