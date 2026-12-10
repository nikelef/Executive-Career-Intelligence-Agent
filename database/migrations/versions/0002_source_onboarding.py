"""Persist registry onboarding and its live checks."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    queue = op.create_table(
        "source_onboarding",
        sa.Column(
            "source_id",
            sa.String(160),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("website_url", sa.Text()),
        sa.Column("candidate_url", sa.Text()),
        sa.Column("shared_source_id", sa.String(160), sa.ForeignKey("sources.id", ondelete="SET NULL")),
        sa.Column("homepage_approval", sa.JSON()),
        sa.Column("feed_approval", sa.JSON()),
        sa.Column("disposition", sa.JSON()),
        sa.Column("activated_at", sa.DateTime()),
        sa.Column("next_check_at", sa.DateTime()),
        sa.Column("reviewed_at", sa.DateTime()),
    )
    op.create_index("ix_source_onboarding_status", "source_onboarding", ["status"])
    op.create_table(
        "source_onboarding_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id", sa.String(160), sa.ForeignKey("sources.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "run_id", sa.Integer(), sa.ForeignKey("search_runs.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("phase", sa.String(20), nullable=False),
        sa.Column("outcome", sa.String(40), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("run_id", "source_id", "phase", name="uq_onboarding_run_source_phase"),
    )
    op.create_index("ix_source_onboarding_attempts_run_id", "source_onboarding_attempts", ["run_id"])
    op.create_index(
        "ix_onboarding_attempt_source_at", "source_onboarding_attempts", ["source_id", "checked_at"]
    )
    sources = sa.table("sources", sa.column("id"))
    op.execute(
        queue.insert().from_select(
            ["source_id", "status", "reason"],
            sa.select(sources.c.id, sa.literal("unreviewed"), sa.literal("Registry review pending")),
        )
    )


def downgrade():
    op.drop_table("source_onboarding_attempts")
    op.drop_table("source_onboarding")
