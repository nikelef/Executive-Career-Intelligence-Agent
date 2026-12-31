import argparse
import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from agents.service import TASKS, analyse
from app.career_discovery import discover_career_pages
from app.config import CONFIG, ROOT, Settings, load_yaml
from app.db import engine_for
from app.mail import MAX_MESSAGE, authorized_mail
from app.models import Employer, Execution, Match, SearchRun, Source, Vacancy
from app.onboarding import sync_registry
from app.operations import review_shortlist, scheduler, store_alerts
from app.orchestration import acquire, enqueue, release, reverify, run_collection
from app.profile import get_profile, import_profile
from app.ranking import GREECE_BASED, role_weights
from app.registry import import_registry
from app.reporting import export_table, generate, source_rows, summary
from app.source_websites import import_website_snapshot, resolve_websites, save_website_snapshot
from app.vacancies import (
    ARCHIVED_VACANCY_STATUSES,
    reconcile_careernet_vacancies,
    reconcile_position_panels,
    rescore,
    restore_marine_details,
)
from app.worker_wakeup import notify_worker


def migrate(engine: Engine) -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    command.upgrade(config, "head")


def initialize(engine: Engine) -> tuple[int, bool]:
    migrate(engine)
    with Session(engine) as session, session.begin():
        sources = import_registry(session)
        import_website_snapshot(session)
        sync_registry(session)
        profile_imported = import_profile(session)
        from sqlalchemy import or_

        scoring = load_yaml(CONFIG / "scoring.yaml")
        thresholds = scoring["thresholds"]
        pending_scores = (
            select(Vacancy.id)
            .outerjoin(Match)
            .where(
                or_(
                    Vacancy.eligibility == "greece_confirmed",
                    (Vacancy.eligibility == GREECE_BASED)
                    & or_(
                        Match.criteria["profile_relevant"].as_boolean().is_(None),
                        Match.criteria["related_role"].as_boolean().is_(None),
                        Match.criteria["scientific_role"].as_boolean().is_(None),
                        Match.criteria["weights"]["compensation"].as_float().is_not(None),
                        *(
                            Match.criteria["weights"][name].as_float().is_distinct_from(value)
                            for name, value in role_weights(scoring).items()
                        ),
                        *(
                            Match.criteria[f"{name}_threshold"].as_float().is_distinct_from(value)
                            for name, value in thresholds.items()
                        ),
                    ),
                )
            )
            .limit(1)
        )
        if session.scalar(pending_scores):
            rescore(session, get_profile(session))
        return sources, profile_imported


def sqlite_backup(engine: Engine, destination: Path) -> None:
    database = engine.url.database
    if engine.dialect.name != "sqlite" or not database or database == ":memory:":
        raise ValueError("For PostgreSQL use pg_dump with the documented database role")
    if destination.exists() or destination.resolve() == Path(database).resolve():
        raise ValueError("Choose a new backup file")
    destination.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(database)) as source, closing(sqlite3.connect(destination)) as backup:
        source.backup(backup)
        if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Backup integrity check failed")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ecia")
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("init", "migrate", "import-sources", "status", "rescore"):
        commands.add_parser(name)
    websites = commands.add_parser("source-websites")
    websites.add_argument(
        "--output", type=Path, default=ROOT / "data" / "exports" / "source-websites.csv"
    )
    websites.add_argument("--save-snapshot", action="store_true")
    commands.add_parser("discover-careers")
    commands.add_parser("onboarding-status")
    review = commands.add_parser("review-shortlist")
    review.add_argument("--days", type=int, choices=(3, 7, 30))
    discovery = commands.add_parser("review-discovery")
    discovery.add_argument("--days", type=int, choices=(3, 7, 30))
    commands.add_parser("reconcile-careernet")
    commands.add_parser("restore-marine-details")
    commands.add_parser("reconcile-position-panels")
    for name in ("collect", "validate"):
        collect = commands.add_parser(name)
        collect.add_argument("--source")
        collect.add_argument("--sector")
        collect.add_argument("--due", action="store_true")
        collect.add_argument("--full-register", action="store_true")
        collect.add_argument("--retry-run", type=int)
        collect.add_argument("--resume-run", type=int)
        collect.add_argument("--queue", action="store_true")
    scheduling = commands.add_parser("scheduler")
    scheduling.add_argument("--once", action="store_true")
    verify = commands.add_parser("verify")
    verify.add_argument("--days", type=int, choices=(3, 7, 30), default=3)
    verify.add_argument("--limit", type=int, default=20)
    verify.add_argument("--force", action="store_true", help="Recheck recent matches ahead of schedule")
    cancellation = commands.add_parser("cancel")
    cancellation.add_argument("run", type=int)
    report = commands.add_parser("report")
    report.add_argument("--output", type=Path, default=ROOT / "data" / "reports")
    backup = commands.add_parser("backup")
    backup.add_argument("destination", type=Path)
    email = commands.add_parser("import-eml")
    email.add_argument("paths", nargs="+", type=Path)
    ingress = commands.add_parser("mail")
    ingress.add_argument("provider", choices=("gmail", "graph", "imap"))
    ingress.add_argument("--folder", required=True)
    ingress.add_argument("--limit", type=int, default=25)
    ingress.add_argument(
        "--linkedin-only", action="store_true", help="Only import matching Greek LinkedIn job cards"
    )
    ai = commands.add_parser("analyse")
    ai.add_argument("vacancy", type=int)
    ai.add_argument("--task", choices=TASKS, default="career")
    return root


def collection_command(args, settings: Settings, engine: Engine) -> None:
    if args.resume_run:
        with Session(engine) as session:
            run = session.get(SearchRun, args.resume_run)
            if not run or run.status not in {"running", "queued"}:
                raise ValueError("The specified run is neither running nor queued")
        run_id = args.resume_run
    else:
        with Session(engine) as session, session.begin():
            run_id = enqueue(
                session,
                source_id=args.source,
                sector=args.sector,
                due_only=args.due,
                retry_run=args.retry_run,
                mode=args.command,
                settings=settings,
                full_registry=args.full_register
                or (
                    args.command == "collect"
                    and not (args.source or args.sector or args.due or args.retry_run)
                ),
            ).id
    print(f"Run {run_id} queued")
    if args.queue or asyncio.run(run_collection(engine, settings, run_id)) is None:
        notify_worker(engine)
        return
    with Session(engine) as session:
        for record in session.scalars(select(Execution).where(Execution.run_id == run_id)):
            print(
                f"{record.source_id} | {record.outcome} | found {record.discovered} | "
                f"new {record.inserted} | HTTP {record.response_status} | {record.error or ''}"
            )


def main() -> None:
    args = parser().parse_args()
    settings = Settings()
    engine = engine_for(settings)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.command == "init":
        count, loaded = initialize(engine)
        print(
            f"Registry contains {count} configured entries. Private candidate profile imported: {loaded}"
        )
    elif args.command == "migrate":
        migrate(engine)
    elif args.command == "source-websites":
        print(json.dumps(asyncio.run(resolve_websites(engine, settings)), indent=2))
        with Session(engine) as session:
            if args.save_snapshot:
                save_website_snapshot(session)
            csv_content = export_table(source_rows(session), "csv")
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_bytes(csv_content)
        print(args.output)
    elif args.command in {"collect", "validate"}:
        collection_command(args, settings, engine)
    elif args.command == "discover-careers":
        discovery = asyncio.run(discover_career_pages(engine, settings))
        print(
            json.dumps(discovery, indent=2) if discovery is not None else "Careers discovery is running."
        )
    elif args.command in {"reconcile-careernet", "reconcile-position-panels", "restore-marine-details"}:
        owner = uuid4().hex
        if not acquire(engine, "collection", owner):
            raise SystemExit("A vacancy collection is running. Try again after it completes.")
        try:
            with Session(engine) as session, session.begin():
                if args.command == "restore-marine-details":
                    restored = restore_marine_details(session, get_profile(session))
                    message = f"Marine descriptions restored and rescored: {len(restored)}"
                else:
                    merged = (
                        reconcile_careernet_vacancies(session)
                        if args.command == "reconcile-careernet"
                        else reconcile_position_panels(session)
                    )
                    message = f"Duplicate records consolidated: {merged}"
            print(message)
        finally:
            release(engine, "collection", owner)
    elif args.command == "scheduler":
        asyncio.run(scheduler(engine, settings, args.once))
    elif args.command == "review-discovery":
        from agents.discovery import discover

        print(
            json.dumps(
                asyncio.run(discover(engine, settings, args.days or settings.local_review_days)),
                indent=2,
            )
        )
    elif args.command == "review-shortlist":
        print(json.dumps(asyncio.run(review_shortlist(engine, settings, days=args.days)), indent=2))
    elif args.command == "verify":
        attempts = asyncio.run(
            reverify(engine, settings, min(200, max(1, args.limit)), force=args.force, days=args.days)
        )
        print(f"Verification attempts: {attempts}")
    elif args.command == "backup":
        sqlite_backup(engine, args.destination)
        print(args.destination)
    elif args.command == "import-eml":
        messages = []
        for path in args.paths:
            with path.open("rb") as stream:
                messages.append(stream.read(MAX_MESSAGE + 1))
        print("Parsed, new:", store_alerts(engine, messages))
    elif args.command == "mail":
        mail = authorized_mail(settings, args.provider, args.folder, args.limit)
        print("Parsed, new:", store_alerts(engine, mail, linkedin_only=args.linkedin_only))
    else:
        with Session(engine) as session, session.begin():
            if args.command == "import-sources":
                print(import_registry(session))
                import_website_snapshot(session)
                sync_registry(session)
            elif args.command == "onboarding-status":
                from collections import Counter

                entries = sync_registry(session)
                print(
                    json.dumps(
                        {
                            "registered": len(entries),
                            "states": dict(Counter(entry.status for entry in entries)),
                        },
                        indent=2,
                    )
                )
            elif args.command == "status":
                counts = summary(session, settings.timezone)
                counts["total_vacancies"] = session.scalar(
                    select(func.count())
                    .select_from(Vacancy)
                    .where(
                        Vacancy.eligibility == GREECE_BASED,
                        Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
                    )
                )
                counts["validated_employers"] = session.scalar(
                    select(func.count()).select_from(Employer).where(Employer.validated_at.is_not(None))
                )
                counts["operational_adapter_types"] = len(
                    set(
                        session.scalars(
                            select(Source.adapter).where(
                                Source.enabled.is_(True), Source.operational_at.is_not(None)
                            )
                        )
                    )
                )
                print(json.dumps(counts, indent=2))
            elif args.command == "rescore":
                print(f"Rescored vacancies: {rescore(session, get_profile(session))}")
            elif args.command == "cancel":
                run = session.get(SearchRun, args.run)
                if run and run.status in {"queued", "running"}:
                    run.cancel_requested = True
                    print(f"Cancellation requested for run {run.id}")
            elif args.command == "report":
                report = generate(
                    session,
                    settings.timezone,
                    local_model=settings.local_evidence_model,
                    profile_model=settings.profile_review_model,
                )
                args.output.mkdir(parents=True, exist_ok=True)
                for extension, content in (("md", report.markdown), ("html", report.html)):
                    path = args.output / f"executive-{report.day}.{extension}"
                    path.write_text(content, encoding="utf-8")
                    print(path)
            elif args.command == "analyse":
                vacancy = session.get(Vacancy, args.vacancy)
                if not vacancy or vacancy.eligibility != GREECE_BASED:
                    raise ValueError("Greece-based vacancy was not found")
                result = asyncio.run(analyse(session, settings, vacancy, args.task))
                print(result.model_dump_json(indent=2) if result else "AI route is disabled")


if __name__ == "__main__":
    main()
