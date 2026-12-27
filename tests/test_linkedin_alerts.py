import csv
import hashlib
import imaplib
import io
from datetime import UTC, timedelta
from email.message import EmailMessage
from email.utils import format_datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import func, select

from app import main
from app.config import ROOT, Settings
from app.db import utcnow
from app.linkedin_alerts import job_id, linkedin_postings
from app.mail import parse_email, yahoo_alerts
from app.models import Execution, Match, Observation, SearchRun, Vacancy, VacancyHistory, Verification
from app.operations import store_alerts, store_listings
from app.orchestration import enqueue, reverify, run_collection
from app.profile import Profile, save_profile, store_document
from app.reporting import export_table
from app.vacancies import ingest
from collectors.base_collector import Posting

CARD = """Technical Director
Example Marine
Piraeus, Attiki, Greece (Hybrid)
View job: https://www.linkedin.com/comm/jobs/view/1234567890/?trk=SECRET"""


def alert(plain=CARD, html=None, *, date=None):
    message = EmailMessage()
    message["Date"] = date or format_datetime(utcnow().replace(tzinfo=UTC))
    message["From"] = "Synthetic job alerts <alerts@example.invalid>"
    message["Subject"] = "Greece"
    message.set_content(plain)
    if html:
        message.add_alternative(html, subtype="html")
    return message.as_bytes()


@pytest.mark.parametrize(
    "url",
    [
        "https://linkedin.com.example.net/jobs/view/12345",
        "https://www.linkedin.com@other.example/jobs/view/12345",
        "https://www.linkedin.com:8443/jobs/view/12345",
        "https://other.example@www.linkedin.com/jobs/view/12345",
        "http://www.linkedin.com/jobs/view/12345",
        "https://www.linkedin.com/jobs/search/?currentJobId=12345",
        "https://www.linkedin.com/redir/redirect?url=https://www.linkedin.com/jobs/view/12345",
        "https://lnkd.in/12345",
        "https://[bad-url/jobs/view/12345",
    ],
)
def test_job_links_must_be_direct(url):
    assert job_id(url) is None
    assert not linkedin_postings("Technical Director\nExample Marine\nAthens\n" + url)


def test_plain_alerts_and_html_cards_are_deduplicated():
    raw = alert(
        date="Tue, 01 Dec 2026 10:00:00 +0200",
        html="""
        <table><tr><td><a href="https://gr.linkedin.com/jobs/view/director-1234567890?key=SECRET">
            Technical Director</a><p>Example Marine · Piraeus, Attiki, Greece (Hybrid)</p></td></tr>
        <tr><td><a href="https://www.linkedin.com/comm/jobs/view/22222/?trk=SECRET">
            <p>Τεχνικός Διευθυντής</p><p>Δείγμα</p><p>Αθήνα, Αττική, Ελλάδα</p></a>
            <a href="https://www.linkedin.com/jobs/view/22222/">View job</a></td></tr>
        <tr><td><a href="https://www.linkedin.com/jobs/view/33333/">Incomplete</a></td></tr>
        <tr><td><a href="https://www.linkedin.com/jobs/view/44444/">Head of Engineering</a>
            <p>Example Power</p><p>Athens, Greece</p></td></tr></table>
        <a href="https://example.org/jobs/42">Engineering Director at Other | Greece</a>
    """
    )
    jobs = parse_email(raw)
    assert [(j.title, j.company) for j in jobs] == [
        ("Technical Director", "Example Marine"),
        ("Τεχνικός Διευθυντής", "Δείγμα"),
        ("Head of Engineering", "Example Power"),
    ]
    assert jobs[0].url == "https://www.linkedin.com/jobs/view/1234567890"
    assert jobs[0].location == "Piraeus, Attiki, Greece (Hybrid)"
    assert jobs[0].evidence["alert_date"] == "2026-12-01T08:00:00"
    assert all(not job.published_at and not job.description for job in jobs)
    assert "SECRET" not in repr(jobs)


def test_plain_text_formats_and_card_boundaries():
    jobs = linkedin_postings(
        "Alert for Greece\n"
        + CARD
        + "\nTechnical Superintendent – Tankers\nExample Fleet · Athens, Greece\nEasy Apply\n"
        "https://linkedin.com/jobs/view/24680\n"
        "Head of Engineering at Test Power | Greece\nhttps://gr.linkedin.com/jobs/view/24681\n"
        "Technical Director\nhttps://www.linkedin.com/jobs/view/99999"
    )
    assert [j.company for j in jobs] == ["Example Marine", "Example Fleet", "Test Power"]
    assert jobs[1].title == "Technical Superintendent – Tankers"


def test_linkedin_only_does_not_import_other_mail(engine, session):
    ordinary = (ROOT / "tests/fixtures/job-alert.eml.fixture").read_bytes()
    assert store_alerts(engine, [ordinary], linkedin_only=True) == (0, 0)
    assert store_alerts(engine, [ordinary, alert()], linkedin_only=True) == (1, 1)
    assert session.scalars(select(Vacancy)).one().requisition_id == "linkedin:1234567890"


def test_yahoo_folder_is_read_only_and_credentials_are_ephemeral(monkeypatch):
    settings = Settings(environment="local", imap_host="", imap_user="", imap_password="")
    raw = alert()
    calls = []

    class Mailbox:
        def __init__(self, host, timeout, ssl_context):
            assert host == "imap.mail.yahoo.com" and ssl_context.check_hostname

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def login(self, user, password):
            assert user == "fixture@yahoo.com" and password == "EXAMPLEONLY"

        def select(self, folder, readonly):
            assert folder == '"LinkedIn Jobs"' and readonly
            return "OK", []

        def uid(self, command, *args):
            if command == "search":
                assert args == ("ALL",)
                return "OK", [b"1 2 3 4 5 6 7 8 9 10 11"]
            assert command == "fetch" and "BODY.PEEK" in args[1]
            calls.append(args[0])
            return "OK", [(b"message", raw)]

    monkeypatch.setattr(imaplib, "IMAP4_SSL", Mailbox)
    assert yahoo_alerts(settings, "fixture@yahoo.com", "EXAMPLE ONLY") == [raw] * 10
    assert calls == [str(i) for i in range(2, 12)]
    assert (
        not settings.imap_user
        and not settings.imap_host
        and not settings.imap_password.get_secret_value()
    )
    with pytest.raises(ValueError, match="local dashboard"):
        yahoo_alerts(
            settings.model_copy(update={"environment": "production"}), "fixture@yahoo.com", "EXAMPLE"
        )
    with pytest.raises(ValueError, match="email address"):
        yahoo_alerts(settings, "fixture@example.org", "EXAMPLE")

    def reject(*args):
        raise imaplib.IMAP4.error("EXAMPLEONLY")

    monkeypatch.setattr(Mailbox, "login", reject)
    with pytest.raises(ValueError, match="Could not read") as caught:
        yahoo_alerts(settings, "fixture@yahoo.com", "EXAMPLEONLY")
    assert "EXAMPLEONLY" not in str(caught.value)


def test_linkedin_dashboard_paste(engine, monkeypatch):
    from streamlit.testing.v1 import AppTest

    token = "local-test-token-for-isolated-dashboard-app"
    monkeypatch.setenv("ECIA_ENVIRONMENT", "local")
    monkeypatch.setenv("ECIA_DASHBOARD_API_URL", "http://127.0.0.1:8000")
    calls = []

    def fetch_alert(settings, address, password):
        calls.append(True)
        assert address == "fixture@yahoo.com" and password == "EXAMPLEONLY"
        return [alert(CARD.replace("1234567890", "1234567899"))]

    monkeypatch.setattr("app.mail.yahoo_alerts", fetch_alert)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    original = httpx.Client.request
    with TestClient(main.api) as client:
        client.auth = ("ecia", token)

        def route(self, method, url, **kwargs):
            if self is client:
                return original(self, method, url, **kwargs)
            path = httpx.URL(url).path
            assert path == "/api/mail/linkedin" or path.endswith("/close")
            assert "EXAMPLEONLY" not in repr(kwargs) and "fixture@yahoo.com" not in repr(kwargs)
            return client.request(method, path, **kwargs)

        monkeypatch.setattr(httpx.Client, "request", route)
        app = AppTest.from_file(ROOT / "dashboard/streamlit_app.py", default_timeout=15)
        app.session_state["current_page"] = "Settings"
        app.session_state["settings_view"] = "Job alerts"
        app.run()
        next(x for x in app.button if x.label == "LinkedIn alerts").click().run()
        assert not app.exception and not app.error
        assert app.radio(key="opportunity_view").value == "LinkedIn"
        assert len(app.selectbox[0].options) == 9
        assert "No matching LinkedIn leads" in app.info[0].value
        search = app.get("link_button")[0].proto
        assert search.label == "View jobs on LinkedIn"
        assert search.url.startswith("https://www.linkedin.com/jobs/search/?")
        assert "location=Greece" in search.url
        next(x for x in app.radio if x.label == "Alert format").set_value("Paste text").run()
        app.text_area[0].set_value(CARD).run()
        next(x for x in app.button if x.label == "Import and match").click().run()
        assert not app.exception and not app.error
        assert list(app.dataframe[0].value.columns[:4]) == [
            "Position",
            "Company",
            "LinkedIn",
            "Location",
        ]
        assert app.dataframe[0].value["Company"].tolist() == ["Example Marine"]
        assert app.dataframe[0].value["LinkedIn"].tolist() == [
            "https://www.linkedin.com/jobs/view/1234567890"
        ]
        assert app.get("download_button")
        next(x for x in app.radio if x.label == "Alert format").set_value("Yahoo Mail").run()
        assert calls == []
        app.text_input[0].set_value("fixture@yahoo.com")
        app.text_input[1].set_value("EXAMPLEONLY")
        next(x for x in app.button if x.label == "Import from Yahoo Mail").click().run()
        assert not app.exception and not app.error
        assert calls == [True] and len(app.dataframe[0].value) == 2
        app.run()
        assert calls == [True]
        next(x for x in app.button if x.label == "Mark as closed").click().run()
        assert not app.exception and not app.error
        assert len(app.dataframe[0].value) == 1 and calls == [True]


async def test_alerts_are_not_live_evidence(engine, session, monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("A local alert triggered a network request")

    monkeypatch.setattr("collectors.http.PublicHTTP.get", unexpected)
    assert store_alerts(engine, [alert()]) == (1, 1)
    assert store_alerts(engine, [alert(CARD.replace("Example Marine", "Example Marine Ltd"))]) == (1, 0)
    job = session.scalars(select(Vacancy)).one()
    assert job.source_id == "local-job-alerts" and job.verification_status == "indexed_only"
    assert job.working_arrangement == "hybrid" and job.published_at is None
    assert job.eligibility == "greece_based" and session.get(Match, job.id).criteria["profile_relevant"]
    assert "SECRET" not in repr(session.scalars(select(Observation)).one().evidence)
    assert not session.execute(main.vacancy_query(undated=True)).all()
    job.published_at = utcnow() - timedelta(hours=1)
    session.commit()
    assert not session.execute(main.vacancy_query()).all()
    assert await reverify(engine, Settings(), force=True) == 0
    assert session.scalar(select(Verification)) is None and session.scalar(select(Execution)) is None


def test_import_and_comparison_api(engine, session, source, monkeypatch):
    monkeypatch.setattr(main, "engine", engine)
    token = "private-local-app-test-token-of-sufficient-length"
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    existing, _ = ingest(
        session,
        Posting(
            title="Technical Director",
            company="Example Marine",
            location="Athens, Greece",
            url="https://careers.example.com/jobs/123",
            published_at=utcnow() - timedelta(days=2),
        ),
        source,
        {},
    )
    existing.verification_status = "verified_active"
    existing.last_verified = utcnow()
    session.commit()
    other = """Technical Director
Another Firm
Athens, GA
https://www.linkedin.com/jobs/view/1234567891
Senior Accountant | Test Firm | Greece
https://www.linkedin.com/jobs/view/1234567892
Technical Director
Test Firm
Remote, Europe
https://www.linkedin.com/jobs/view/1234567893
Τεχνικός Διευθυντής
Δείγμα
Αθήνα, Αττική, Ελλάδα
https://www.linkedin.com/jobs/view/1234567894
"""
    path = "/api/mail/linkedin"
    files = [
        ("files", ("alert.eml", alert())),
        ("files", ("second.txt", other.encode())),
        ("files", ("empty.txt", b"nothing")),
    ]
    with TestClient(main.api) as client:
        assert client.get(path).status_code == 401
        client.auth = ("ecia", token)
        assert (
            client.post(path, files=files, headers={"origin": "https://other.example"}).status_code
            == 403
        )
        assert client.get(path).json() == []
        assert client.post(path, files=files).json() == {
            "parsed": 5,
            "new": 2,
            "repeated": 0,
            "outside_greece": 2,
            "outside_focus": 1,
            "empty_files": 1,
        }
        assert client.post(path, files=files).json()["repeated"] == 2
        rows = client.get(path).json()
        assert len(rows) == 2
        assert all(r["verification"] == "indexed_only" and "salary" not in r for r in rows)
        example = next(r for r in rows if r["company"] == "Example Marine")
        assert example["compare_url"] == existing.source_url
        assert example["cv_status"] == "absent"
        assert session.scalar(select(func.count()).select_from(Vacancy)) == 3
        assert len(client.get("/api/vacancies").json()) == 1
        existing.last_verified = utcnow() - timedelta(days=8)
        session.commit()
        assert all(r["compare_url"] is None for r in client.get(path).json())
        assert client.post(f"{path}/{existing.id}/close").status_code == 404
        close = f"{path}/{example['id']}/close"
        assert client.post(close, headers={"origin": "https://other.example"}).status_code == 403
        for _ in range(2):
            assert client.post(close).json() == {"id": example["id"], "status": "withdrawn"}
        assert client.post(path, files=files).json()["new"] == 0
        assert [r["company"] for r in client.get(path).json()] == ["Δείγμα"]
        assert not client.get(path, params={"history": True}).json()
        assert session.get(Vacancy, example["id"]).verification_status == "indexed_only"
        assert len(session.scalars(select(VacancyHistory).filter_by(event="linkedin_closed")).all()) == 1
        assert existing.status == "active"


@pytest.fixture
def auto_mail(tmp_path, monkeypatch):
    path = tmp_path / "example.txt"
    path.write_text("\ufeffEXAMPLE ONLY\n", encoding="utf-8")
    config = Settings(
        environment="local",
        linkedin_yahoo_password_file=str(path),
        linkedin_yahoo_address="fixture@yahoo.com",
    )

    class Mailbox:
        messages = {1: alert()}
        validity = b"10"
        logins: list[str] = []
        requests: list[str] = []

        def __init__(self, host, timeout, ssl_context):
            assert host == "imap.mail.yahoo.com" and ssl_context.check_hostname

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def login(self, user, password):
            assert user == "fixture@yahoo.com"
            self.logins.append(password)

        def select(self, folder, readonly):
            assert folder == '"LinkedIn Jobs"' and readonly
            return "OK", []

        def response(self, name):
            assert name == "UIDVALIDITY"
            return name, [self.validity]

        def uid(self, command, *args):
            if command == "search":
                assert args[0] == "UID"
                return "OK", [" ".join(map(str, self.messages)).encode()]
            assert command == "fetch" and "BODY.PEEK" in args[1]
            self.requests.append(args[0])
            return "OK", [(b"message", self.messages[int(uid)]) for uid in args[0].split(",")]

    monkeypatch.setattr(imaplib, "IMAP4_SSL", Mailbox)
    return config, path, Mailbox


async def test_auto_import_uses_search_lease_and_commits_cursor_with_cv(engine, session, auto_mail):
    settings, path, mailbox = auto_mail
    profile = Profile(headline="Synthetic", location="Example", experience=[{"skills": ["technical"]}])
    save_profile(session, profile)
    doc = store_document(session, "example.txt", b"Technical skills", "cv")
    profile.references = {
        "cv_document_id": str(doc.id),
        "cv_sha256": hashlib.sha256(doc.content).hexdigest(),
    }
    save_profile(session, profile)
    session.commit()

    async def search(mode):
        run = enqueue(session, mode=mode, source_ids=set())
        session.commit()
        assert await run_collection(engine, settings, run.id) == run.id
        session.refresh(run)
        assert run.status == "completed"
        return run.scope["linkedin"]

    first = await search("manual_registry")
    assert first["messages"] == first["parsed"] == first["new"] == first["cv_checked"] == 1
    assert first["cv_work"] == 1
    job = session.scalars(select(Vacancy)).one()
    before = job.first_seen
    assert job.verification_status == "indexed_only" and not job.published_at
    path.write_text("SECOND", encoding="utf-8")
    assert (await search("recruiter_search"))["messages"] == 0
    assert mailbox.requests == ["1"] and mailbox.logins == ["EXAMPLEONLY", "SECOND"]
    mailbox.messages[2] = alert()
    mailbox.messages[3] = alert(CARD.replace("Piraeus, Attiki, Greece", "Paris, France"))
    mailbox.messages[4] = alert("No job cards")
    update = await search("collect")
    assert update["repeated"] == update["outside_greece"] == update["empty_files"] == 1
    assert mailbox.requests[-1] == "2,3,4"
    mailbox.validity = b"11"
    assert (await search("full"))["messages"] == 4
    assert session.scalars(select(Vacancy)).one().first_seen == before
    assert not session.scalar(select(Execution))
    runs = str(main.runs(session))
    assert all(value not in runs for value in ("_linkedin_cursor", "SECOND", "fixture@yahoo.com"))


async def test_search_retries_mail_failure_without_losing_alerts(
    engine, session, auto_mail, monkeypatch, caplog
):
    settings, path, mailbox = auto_mail
    mailbox.messages.update({n: alert("no listings") for n in range(2, 13)})
    run = enqueue(session, mode="full")
    session.commit()
    with monkeypatch.context() as patch:
        def reject(*args):
            raise imaplib.IMAP4.error("EXAMPLEONLY")

        patch.setattr(mailbox, "login", reject)
        await run_collection(engine, settings, run.id)
    session.refresh(run)
    assert run.status == "completed" and run.scope["linkedin"]["status"] == "failed"
    assert "EXAMPLEONLY" not in caplog.text + str(run.scope) and "_linkedin_cursor" not in run.scope
    retry = enqueue(session, mode="collect")
    session.commit()
    await run_collection(engine, settings, retry.id)
    session.refresh(retry)
    assert retry.scope["linkedin"]["new"] == 1 and retry.scope["linkedin"]["messages"] == 12
    assert len(mailbox.requests) == 2
    assert str(path) not in str(main.runs(session))


async def test_only_local_explicit_vacancy_searches_read_mail(engine, session, auto_mail, monkeypatch):
    settings, _, mailbox = auto_mail
    for mode in ("smoke", "validate", "recruiter_onboarding", "full", "collect"):
        run = enqueue(session, mode=mode, source_ids=set())
        run.cancel_requested = mode == "full"
        session.commit()
        cfg = settings.model_copy(update={"environment": "production"}) if mode == "collect" else settings
        await run_collection(engine, cfg, run.id)
    assert mailbox.logins == []
    monkeypatch.setattr(main, "settings", settings)
    result = main.queue_linkedin(session)
    assert result == main.queue_linkedin(session)
    check = session.get(SearchRun, result["run_id"])
    assert check.selected == [] and check.scope["mode"] == "linkedin"
    await run_collection(engine, settings, check.id)
    assert mailbox.logins == ["EXAMPLEONLY"]


def test_linkedin_in_all_roles_filters_and_expires_once(engine, session):
    assert store_alerts(engine, [alert()], linkedin_only=True) == (1, 1)
    job = session.scalars(select(Vacancy)).one()
    rows = main.vacancies(session, include_linkedin=True)
    assert len(rows) == 1 and rows[0]["lead_source"] == "LinkedIn"
    assert rows[0]["verification"] == "indexed_only" and rows[0]["action"] == "Investigate"
    assert not rows[0]["publication_date"] and rows[0]["cv_evidence"] == "CV unavailable"
    for filters in [
        {"verification": "verified_active"}, {"sector": "energy"}, {"query": "unrelated"},
        {"undated": True}, {"minimum": 101}, {"source_id": "unrelated-board"},
    ]:
        assert not main.vacancies(session, include_linkedin=True, **filters)
    job.first_seen = utcnow() - timedelta(hours=72)
    session.commit()
    assert store_alerts(engine, [alert()], linkedin_only=True) == (1, 0)
    assert not main.vacancies(session, include_linkedin=True, days=30)
    assert not main.linkedin_leads(session)
    assert len(main.linkedin_leads(session, history=True)) == 1


def test_linkedin_old_email_and_known_posting_date(engine, session):
    old = utcnow() - timedelta(days=30)
    old_mail = alert(date=format_datetime(old.replace(tzinfo=UTC)))
    store_alerts(engine, [old_mail, alert()], linkedin_only=True)
    assert not main.linkedin_leads(session)
    assert not main.vacancies(session, include_linkedin=True)
    archived = main.linkedin_leads(session, history=True)
    assert len(archived) == 1 and archived[0]["alert_utc"] == old.replace(microsecond=0).isoformat()
    job = session.get(Vacancy, archived[0]["id"])
    assert job.published_at is None and job.status == "active"
    main.mark_linkedin_closed(session, job.id)
    assert not main.linkedin_leads(session, history=True)
    store_alerts(engine, [alert(CARD.replace("1234567890", "7890"))], linkedin_only=True)
    recent = session.scalars(select(Vacancy).filter_by(requisition_id="linkedin:7890")).one()
    recent.published_at = old
    session.commit()
    assert not main.linkedin_leads(session) and not main.vacancies(session, include_linkedin=True)
    assert len(main.linkedin_leads(session, history=True)) == 1
    recent.closing_at = utcnow() - timedelta(minutes=5)
    session.commit()
    assert not main.linkedin_leads(session, history=True)


@pytest.mark.parametrize("age", ["1 month ago", "Posted 3 days ago", "Πριν από 1 μήνα"])
def test_linkedin_card_age_and_closure_are_specific_to_one_job(engine, session, age):
    closed = CARD.replace("View job:", "No longer accepting applications\nView job:")
    older = CARD.replace("1234567890", "23456").replace("View job:", f"{age}\nView job:")
    fresh = CARD.replace("1234567890", "34567").replace("View job:", "1 hour ago\nView job:")
    html = """<a href="https://linkedin.com/jobs/view/1234567890">
        <p>Technical Director</p><p>Example Marine</p><p>Piraeus, Attiki, Greece</p></a>"""
    cards = parse_email(alert("\n".join([closed, older, fresh]), html))
    result = store_listings(engine, cards)
    assert result["new"] == result["closed"] == result["older"] == 1
    assert [r["linkedin_url"].split("/")[-1] for r in main.linkedin_leads(session)] == ["34567"]
    history = main.linkedin_leads(session, history=True)
    assert len(history) == 1 and history[0]["linkedin_url"].endswith("/23456")
    assert len(main.vacancies(session, include_linkedin=True)) == 1
    assert store_alerts(engine, [alert()]) == (1, 0)
    assert not session.scalar(select(Verification))
    assert all(not job.published_at for job in session.scalars(select(Vacancy)))


def test_repeat_can_reveal_older_or_closed_job_without_reopening_it(engine, session):
    store_alerts(engine, [alert()])
    old = format_datetime((utcnow() - timedelta(days=30)).replace(tzinfo=UTC))
    store_alerts(engine, [alert(date=old), alert(date=old), alert()])
    assert not main.linkedin_leads(session)
    assert len(main.linkedin_leads(session, history=True)) == 1
    html = """<div><a href="https://linkedin.com/jobs/view/1234567890">
        <p>Technical Director</p><p>Example Marine</p><p>Piraeus, Attiki, Greece</p></a>
        <span>Applications are closed</span></div>"""
    store_alerts(engine, [alert(html=html), alert()])
    assert not main.linkedin_leads(session, history=True)
    assert not main.vacancies(session, include_linkedin=True)
    assert session.scalars(select(Vacancy)).one().status == "withdrawn"


@pytest.mark.parametrize("reverse", [True, False])
def test_mixed_alert_exports_keep_optional_fields_aligned(reverse):
    rows = [
        {"company": "Example", "position": "Director"},
        {"position": "=formula", "lead_source": "LinkedIn", "company": "Other"},
    ]
    if reverse:
        rows.reverse()
    decoded = list(csv.DictReader(io.StringIO(export_table(rows, "csv").decode("utf-8-sig"))))
    workbook = load_workbook(io.BytesIO(export_table(rows, "xlsx")))
    fields, *values = workbook.active.values
    workbook.close()
    assert list(fields) == list(decoded[0]) == list(dict.fromkeys(k for row in rows for k in row))
    assert decoded == [dict(zip(fields, (v or "" for v in row), strict=True)) for row in values]
    assert sorted(decoded, key=lambda row: row["company"]) == [
        {"company": "Example", "position": "Director", "lead_source": ""},
        {"company": "Other", "position": "'=formula", "lead_source": "LinkedIn"},
    ]


def test_all_roles_shows_linkedin_next_to_dated_jobs(engine, session, source, monkeypatch):
    from fastapi.encoders import jsonable_encoder
    from streamlit.testing.v1 import AppTest

    job, _ = ingest(
        session,
        Posting(
            title="Technical Director", company="Example Shipyard", location="Athens, Greece",
            url="https://careers.example.com/jobs/88", published_at=utcnow() - timedelta(hours=5),
        ),
        source,
        {},
    )
    job.verification_status = "verified_active"
    job.last_verified = utcnow()
    session.commit()
    store_alerts(engine, [alert()], linkedin_only=True)
    rows = main.vacancies(session, include_linkedin=True)
    assert len(rows) == 2
    rows.sort(key=lambda row: bool(row.get("lead_source")))
    for row in rows:
        row.update(local_fit=None, assessed_scope=None)

    def api_request(self, method, url, **kwargs):
        assert method == "GET" and url.endswith("/vacancies")
        assert kwargs["params"]["include_linkedin"]
        return httpx.Response(
            200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=jsonable_encoder(rows)
        )

    monkeypatch.setattr(httpx.Client, "request", api_request)
    app = AppTest.from_file(ROOT / "dashboard/streamlit_app.py", default_timeout=20)
    app.session_state["current_page"] = "Opportunities"
    app.run()
    assert not app.exception and not app.error
    frame = app.dataframe[0].value
    assert app.get("download_button")
    assert set(frame["Status"]) == {"LinkedIn lead", "Verified active"}
    lead = frame.loc[frame["Status"] == "LinkedIn lead"].iloc[0]
    assert lead["job_description_url"].endswith("/1234567890") and lead["CV fit"] == "Title only"
    assert lead["Imported"] and lead["CV evidence"] == "CV unavailable"
