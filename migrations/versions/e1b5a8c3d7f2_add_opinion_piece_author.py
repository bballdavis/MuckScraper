"""Add opinion_pieces.author: the columnist's byline.

Revision ID: e1b5a8c3d7f2
Revises: a4c7e1b9d2f6
Create Date: 2026-12-06

Taken from the Op/Ed feed entry's author, else from the scraped page. Adds a
nullable column only; existing rows keep NULL. (Upstream's migration f2c4a6e8b1d3,
re-added on this chain under its own id.)
"""
from alembic import op
import sqlalchemy as sa

revision = 'e1b5a8c3d7f2'
down_revision = 'a4c7e1b9d2f6'
branch_labels = None
depends_on = None


def upgrade():
    # create_app() runs db.create_all() first, so the column can already exist.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("opinion_pieces")}
    if "author" not in columns:
        op.add_column("opinion_pieces", sa.Column("author", sa.String(), nullable=True))


def downgrade():
    op.drop_column("opinion_pieces", "author")
