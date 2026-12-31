"""Advisory views over existing evidence. No network, source approvals or changes to match scores."""

from collections import Counter, defaultdict

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from agents.discovery import LOCK, enabled, pool, saved
from agents.fields import BY_NAME, FIELDS, contains, duty_options
from agents.local_fit import review_rows
from app.assessments import requirement_checks
from app.briefing import link
from app.config import Settings
from app.db import utcnow
from app.models import DiscoveryReview, Employer, Lease, Match, RoleFeedback, Source, Vacancy
from app.performance import publisher_performance
from app.publisher_discovery import discovery_rows, named_company
from app.radar import radar
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, normalize
from app.reporting import recent_active_vacancies
from app.source_websites import identity_key
from app.vacancies import ARCHIVED_VACANCY_STATUSES


def available():
    return (
        (Vacancy.eligibility == GREECE_BASED)
        & Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES)
        & Vacancy.source_id.not_in(excluded_source_ids())
    )


def family(job: Vacancy) -> str:
    for text in (job.normalized_title, normalize(job.description[:3500])):
        for field in FIELDS:
            if contains(field.duties, text):
                return field.name
    return job.industry if job.industry and job.industry != "general" else job.normalized_title


def preferences(session: Session, *, public_only: bool = False) -> dict:
    entries = []
    counts: dict[str, Counter] = defaultdict(Counter)
    for job, note in session.execute(
        select(Vacancy, RoleFeedback)
        .outerjoin(RoleFeedback)
        .where(
            available() & (Vacancy.source_id != "local-job-alerts") if public_only else available(),
            or_(
                RoleFeedback.choice.is_not(None),
                Vacancy.application_status.in_(("interested", "shortlisted")),
            ),
        )
        .order_by(RoleFeedback.updated_at.desc(), Vacancy.id.desc())
    ):
        choice = note.choice if note else "interested"
        topic = family(job)
        counts[topic][choice] += 1
        entries.append(
            dict(
                id=job.id,
                title=job.title,
                company=job.company_name,
                topic=topic,
                choice=choice,
                explicit=bool(note),
            )
        )
    trends = []
    for topic, votes in counts.items():
        margin = votes["interested"] - votes["pass"]
        action = (
            "Explore similar roles"
            if margin >= 2
            else "Review whether to narrow this field"
            if margin <= -2
            else "More feedback needed"
        )
        trends.append(
            dict(topic=topic, positive=votes["interested"], negative=votes["pass"], suggestion=action)
        )
    return {"entries": entries, "trends": trends}


def busy(session: Session) -> bool:
    lease = session.get(Lease, LOCK)
    return bool(lease and lease.expires_at > utcnow())


def status(session: Session, settings: Settings) -> dict:
    run = session.scalar(select(DiscoveryReview).order_by(DiscoveryReview.id.desc()).limit(1))
    running = busy(session)
    last = None
    if run:
        state = "interrupted" if run.status == "running" and not running else run.status
        last = dict(
            status=state,
            days=run.days,
            model=run.model,
            started=run.started_at,
            finished=run.finished_at,
            **run.totals,
        )
    return dict(
        enabled=enabled(settings),
        model=settings.profile_review_model,
        limit=settings.local_discovery_limit,
        days=settings.local_review_days,
        last=last,
        busy=running,
    )


def second_chance(session: Session, settings: Settings, days: int) -> dict:
    summary = status(session, settings)
    jobs = list(session.scalars(pool(days))) if summary["enabled"] else []
    results = saved(session, jobs, settings.profile_review_model)
    votes = preferences(session)
    choices = {row["id"]: row["choice"] for row in votes["entries"]}
    preferred = {r["topic"] for r in votes["trends"] if r["positive"] - r["negative"] >= 2}
    rows = []
    for job in jobs:
        clue = results.get(job.id, {}).get("evidence")
        if not clue or job.qualification_gaps or not link(job.source_url):
            continue
        rows.append(
            dict(
                id=job.id,
                company=job.company_name,
                employer_id=job.employer_id,
                title=job.title,
                published=job.published_at,
                verification=job.verification_status,
                url=job.source_url,
                choice=choices.get(job.id),
                preferred=family(job) in preferred,
                checks=requirement_checks(job),
                **clue,
            )
        )
    rows.sort(key=lambda r: (r["choice"] == "pass", not r["preferred"]))
    return {**summary, "rows": rows, "reviewed": len(results), "eligible": len(jobs)}


def role_signals(session: Session, settings: Settings) -> list[dict]:
    """Count evidence by recorded employer and primary publisher. Never attribute a client by inference."""
    if not enabled(settings):
        return []
    jobs = list(
        session.scalars(
            select(Vacancy)
            .join(Match)
            .join(Source, Source.id == Vacancy.source_id)
            .where(
                available(),
                recent_active_vacancies(days=30),
                Match.gate == "eligible",
                Source.enabled.is_(True),
                Source.settings["access_policy"].as_string() == "approved_public",
                Vacancy.source_id != "local-job-alerts",
            )
        )
    )
    reviews = review_rows(session, jobs, settings.profile_review_model)
    second = saved(session, jobs, settings.profile_review_model)
    signals = []
    for job in jobs:
        clue = second.get(job.id, {}).get("evidence")
        review = reviews.get(job.id, {})
        if not clue and review.get("fit") not in {"direct", "transferable"}:
            continue
        signals.append(
            dict(
                id=job.id,
                source=job.source_id,
                employer_id=job.employer_id,
                title=job.title,
                url=link(job.source_url),
                field=clue["field"] if clue else family(job),
                evidence=clue["line"] if clue else review["evidence"],
                basis="Second chance" if clue else "CV review",
            )
        )
    return signals


def sources(session: Session, settings: Settings) -> dict:
    signals = role_signals(session, settings)
    by_employer: dict[int, list] = defaultdict(list)
    by_source: dict[str, list] = defaultdict(list)
    for row in signals:
        by_employer[row["employer_id"]].append(row)
        by_source[row["source"]].append(row)
    leads = []
    names = {
        identity_key(name): eid for eid, name in session.execute(select(Employer.id, Employer.name))
    }
    for row in discovery_rows(session):
        if row["possible_overlap"] or not named_company(row["name"]):
            continue
        eid = names.get(identity_key(row["name"]))
        evidence = by_employer.get(eid, []) if eid else []
        if not evidence and not row["matches"] and row["vacancies"] < 2:
            continue
        leads.append(
            dict(
                name=row["name"],
                origin=row["origin"],
                sector=row["sector"],
                matches=row["matches"],
                listings=row["vacancies"],
                status=row["status"],
                employer_id=eid,
                examples=evidence,
                next_step="Review identity and website"
                if row["has_review_link"]
                else "Find the official careers page",
            )
        )
    leads.sort(key=lambda r: (-len(r["examples"]), -r["matches"], -r["listings"], r["name"]))
    feeds = []
    for row in publisher_performance(session, 30, settings.timezone)["rows"]:
        evidence = by_source.get(row["id"], [])
        if not row["enabled"] or not (row["matches"] or evidence):
            continue
        feeds.append(
            dict(
                name=row["name"],
                matches=row["matches"],
                distinct=row["distinct"],
                overlap=row["overlap_pct"],
                reliability=row["reliability_pct"],
                examples=evidence,
            )
        )
    feeds.sort(key=lambda r: (-len(r["examples"]), -r["matches"], r["name"]))
    return {"leads": leads, "publishers": feeds}


EVENT_FIELDS = {
    "engineering_contract": "Engineering delivery",
    "project_award": "Engineering delivery",
    "industrial_facility": "Reliability and commissioning",
    "new_operations": "Engineering delivery",
    "fleet_expansion": "Fleet engineering",
    "project_commissioning": "Reliability and commissioning",
    "expansion": "Engineering delivery",
    "investment": "Engineering delivery",
}


def outlook(session: Session, settings: Settings) -> list[dict]:
    """Watch hypotheses only. Neither an event nor a burst of postings proves a future opening."""
    data = radar(session, 14, settings.timezone, environment=settings.environment)
    signals = {s["id"]: s for s in role_signals(session, settings)}
    posting_ids = {
        p["id"] for r in data["rows"] for p in r["listings"] if r["momentum"] == "Rising" and p["match"]
    }
    jobs = {j.id: j for j in session.scalars(select(Vacancy).where(Vacancy.id.in_(posting_ids)))}
    fields_only = {f.name: ("", "") for f in FIELDS}
    rows = []
    for row in data["rows"]:
        events = [
            e
            for e in row["announcements"]
            if e["event"] in EVENT_FIELDS and e["attribution"] != "Possible headline match"
        ]
        rising = row["momentum"] == "Rising"
        if not rising and not events:
            continue
        fields: Counter = Counter()
        for post in row["listings"]:
            # Repeated words in unrelated occupations do not predict a suitable role.
            if not rising or not (post["match"] or post["id"] in signals):
                continue
            subject = signals.get(post["id"], {}).get("field")
            job = jobs.get(post["id"])
            if subject not in BY_NAME and job:
                subject = next(
                    (f.name for f in FIELDS if contains(f.duties, job.normalized_title)), None
                )
                if not subject and (options := duty_options(job, fields_only)):
                    subject = options[0]["field"]
            if subject in BY_NAME:
                fields[subject] += 1
                post["field"] = subject
        aligned = [name for name, _ in fields.most_common()]
        topics = list(dict.fromkeys(aligned + [EVENT_FIELDS[e["event"]] for e in events]))
        if not topics:
            continue
        rows.append(
            dict(
                company=row["company"],
                employer_id=row["employer_id"],
                watched=row["watched"],
                recent=row["recent"],
                previous=row["previous"],
                comparable=row["comparable"],
                basis="Growth and announcement"
                if rising and events
                else "Comparable growth"
                if rising
                else "Announcement only",
                topics=[dict(name=t, roles=BY_NAME[t].roles, postings=fields[t]) for t in topics],
                listings=row["listings"],
                announcements=events,
                follow_up=events[0]["follow_up"]
                if events
                else "Check for repeated technical hiring in the next 14 days.",
            )
        )
    return rows


def prospect_rows(session: Session, settings: Settings) -> list[dict]:
    """Rank public leads for investigation. Keep saved local opinions outside the score."""
    from app.models import CompanyWatch, EmployerAlias
    from app.publisher_metrics import focus_sectors
    from app.reporting import visible_employer
    from app.site_review import review_notes

    rows = discovery_rows(session)
    if not rows:
        return []
    companies = {c.id: c for c in session.scalars(select(Employer).where(visible_employer()))}
    identities: dict[str, set[int]] = defaultdict(set)
    for name, identity_id in [(c.name, c.id) for c in companies.values()] + list(
        session.execute(select(EmployerAlias.alias, EmployerAlias.employer_id)).tuples()
    ):
        if identity_id in companies and named_company(name):
            identities[identity_key(name)].add(identity_id)
    watches = set(session.scalars(select(CompanyWatch.employer_id)))
    activity = {
        r["employer_id"]: r
        for r in radar(
            session, 14, settings.timezone, environment=settings.environment, include_activity=True
        )["rows"]
    }
    clues: dict[int, list] = defaultdict(list)
    if settings.environment == "local" and enabled(settings):
        for signal in role_signals(session, settings):
            clues[signal["employer_id"]].append(signal)
    focus = focus_sectors()
    for row in rows:
        if related := review_notes().get(row["key"], {}).get("compare"):
            row["possible_overlap"] = related
        ids = identities.get(identity_key(row["name"]), set())
        hold = bool(
            row["possible_overlap"]
            or not named_company(row["name"])
            or identity_key(row["name"]) in {"global engineering firm", "φαρμακευτικη βιομηχανια"}
            or len(ids) > 1
            or row["status"] == "check_identity"
        )
        eid = next(iter(ids)) if len(ids) == 1 and not hold else None
        company = activity.get(eid, {}) if eid else {}
        events = [
            e
            for e in company.get("announcements", [])
            if e["event"] in EVENT_FIELDS
            and e["attribution"] in {"Operator link", "Operator citation", "Publisher attribution"}
        ]
        momentum = company.get("momentum")
        signals = clues.get(eid, []) if eid else []
        points = (
            {
                "Past profile matches": min(30, 15 * row["matches"]),
                "Greek listing history": min(10, 2 * row["vacancies"]),
                "Dated posting activity": 20
                if momentum == "Rising"
                else 8
                if momentum == "Cluster"
                else min(6, 2 * company.get("recent", 0)),
                "Attributed development": 15 if events else 0,
                "Focus sector": 10 if row["sector"] in focus else 0,
                "Greek publisher": 5 if row["market"] == "GR" else 0,
                "Watchlist": 10 if eid in watches else 0,
            }
            if not hold
            else {}
        )
        row.update(
            employer_id=eid,
            watched=eid in watches,
            identity_review=hold,
            review_score=sum(points.values()),
            points=points,
            momentum=momentum if momentum in {"Rising", "Cluster"} else None,
            recent=company.get("recent"),
            previous=company.get("previous"),
            comparable=company.get("comparable"),
            postings=company.get("listings", [])[:5],
            developments=events,
            local_signals=len(signals),
            local_examples=[
                {k: s[k] for k in ("id", "field", "basis", "url")}
                for s in sorted(signals, key=lambda item: item["id"])[:3]
            ],
            next_step="Resolve the name or shared website before attributing evidence."
            if hold
            else events[0]["follow_up"]
            if events
            else "Review the recorded link and access policy."
            if row["has_review_link"]
            else "Identify the employer's official careers page.",
        )
    return sorted(
        rows,
        key=lambda r: (
            r["identity_review"],
            -r["review_score"],
            -r["matches"],
            not r["has_review_link"],
            r["name"].casefold(),
            r["key"],
        ),
    )
