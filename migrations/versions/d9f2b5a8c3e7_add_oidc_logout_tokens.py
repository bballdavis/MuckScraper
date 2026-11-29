"""Short-lived encrypted ID tokens for optional OIDC provider logout.

Revision ID: d9f2b5a8c3e7
Revises: c8e1a4d7f2b6
Create Date: 2026-11-29

From upstream grregis/MuckScraper's b8d2e4f6a901 (rinseaid), re-added on this
chain. Used only when Sign-out return URL is set on Settings › Sign-in.
"""
from alembic import op
import sqlalchemy as sa

revision = 'd9f2b5a8c3e7'
down_revision = 'c8e1a4d7f2b6'
branch_labels = None
depends_on = None


def upgrade():
    # create_app() and the scheduler run db.create_all(), so a container on the
    # new code can create this table before the migration runs (the same race
    # the other table-creating migrations on this chain guard against).
    if "oidc_logout_tokens" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "oidc_logout_tokens",
        sa.Column("handle_hash", sa.String(64), primary_key=True),
        sa.Column("identity_key", sa.String(64), sa.ForeignKey("oidc_identities.identity_key", ondelete="CASCADE"), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("encrypted_token", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_oidc_logout_tokens_expires_at", "oidc_logout_tokens", ["expires_at"])


def downgrade():
    op.drop_table("oidc_logout_tokens")
