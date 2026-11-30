"""Persist followed managers' SEC 13F filings."""

import sqlalchemy as sa

from alembic import op

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table("institutional_managers"):
        op.create_table(
            "institutional_managers",
            sa.Column("cik", sa.String(10), primary_key=True),
            sa.Column("payload", sa.JSON(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("institutional_managers")
