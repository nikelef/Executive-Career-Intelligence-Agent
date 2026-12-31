"""Support dated vacancy windows and the check for a newer publisher search."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_vacancy_recent", "vacancies", ["eligibility", "status", "published_at"])
    op.create_index(
        "ix_observation_current", "vacancy_observations", ["vacancy_id", "source_id", "last_seen"]
    )
    op.create_index("ix_execution_newer", "source_executions", ["source_id", "started_at", "outcome"])
    op.create_index("ix_execution_finished", "source_executions", ["finished_at"])


def downgrade():
    op.drop_index("ix_execution_finished", table_name="source_executions")
    op.drop_index("ix_execution_newer", table_name="source_executions")
    op.drop_index("ix_observation_current", table_name="vacancy_observations")
    op.drop_index("ix_vacancy_recent", table_name="vacancies")
