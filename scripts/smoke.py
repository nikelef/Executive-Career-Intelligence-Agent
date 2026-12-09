import argparse
import asyncio
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import initialize
from app.config import ROOT, Settings
from app.db import engine_for
from app.models import Execution, Match, Vacancy
from app.orchestration import enqueue, run_collection
from app.reporting import generate


def main():
    parser = argparse.ArgumentParser(description="Run ECIA end to end using a separate SQLite database")
    parser.add_argument(
        "--live", action="store_true", required=True, help="Allow the reviewed public-source requests"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "smoke")
    args = parser.parse_args()
    output = args.output.resolve() / uuid4().hex[:12]
    output.mkdir(parents=True)
    settings = Settings(database_url=f"sqlite:///{(output / 'smoke.db').as_posix()}", ai_routes={})
    engine = engine_for(settings)
    registered, _ = initialize(engine)
    with Session(engine) as session, session.begin():
        run_id = enqueue(session, due_only=True, mode="smoke").id
    if asyncio.run(run_collection(engine, settings, run_id)) != run_id:
        raise SystemExit("Collection worker could not acquire the run")
    with Session(engine) as session, session.begin():
        for row in session.scalars(select(Execution).filter_by(run_id=run_id)):
            print(row.source_id, row.outcome, row.discovered, row.inserted, row.stats, row.error)
        vacancies = session.scalar(select(func.count()).select_from(Vacancy))
        matches = session.scalar(select(func.count()).select_from(Match))
        report = generate(session, settings.timezone)
        (output / "executive.md").write_text(report.markdown, encoding="utf-8")
        (output / "executive.html").write_text(report.html, encoding="utf-8")
    print(
        f"{registered} registry records; {vacancies} stored vacancies; {matches} deterministic matches"
    )
    print(output)
    if not vacancies or matches != vacancies:
        raise SystemExit("Live smoke did not produce stored and scored vacancies")


if __name__ == "__main__":
    main()
