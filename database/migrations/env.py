from alembic import context

from app.db import engine_for
from app.models import Base

target_metadata = Base.metadata

if context.is_offline_mode():
    context.configure(
        url=engine_for().url.render_as_string(hide_password=False),
        target_metadata=target_metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = context.config.attributes.get("engine") or engine_for()
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()

