import pytest
from sqlalchemy.orm import Session

from app.config import Settings, SourceSpec
from app.db import engine_for
from app.models import Base
from app.registry import save_source


@pytest.fixture(autouse=True)
def isolate_search_mail(monkeypatch):
    # A developer's local .env must never connect fixture searches to a real mailbox.
    monkeypatch.setenv("ECIA_LINKEDIN_YAHOO_ADDRESS", "")
    monkeypatch.setenv("ECIA_LINKEDIN_YAHOO_PASSWORD_FILE", "")


@pytest.fixture
def engine(tmp_path):
    instance = engine_for(Settings(database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}"))
    Base.metadata.create_all(instance)
    yield instance
    instance.dispose()


@pytest.fixture
def session(engine):
    with Session(engine) as result:
        yield result


@pytest.fixture
def source(session):
    spec = SourceSpec(
        source_id="fixture-board",
        name="Fixture board",
        category="employer",
        sector="maritime",
        adapter="greenhouse",
        career_url="https://careers.example.com/jobs",
        access_policy="approved_public",
        allowed_hosts=["careers.example.com"],
        enabled=True,
        options={"employer": "Fixture Ship Management"},
    )
    save_source(session, spec)
    session.commit()
    return spec
