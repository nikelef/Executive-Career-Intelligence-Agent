"""Keep personal company watches and the daily brief reading position locally."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "company_watches",
        sa.Column(
            "employer_id",
            sa.Integer(),
            sa.ForeignKey("employers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("added_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "brief_checkpoints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reviewed_through", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("brief_checkpoints")
    op.drop_table("company_watches")
