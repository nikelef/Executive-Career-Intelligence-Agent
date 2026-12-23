import imaplib
from datetime import timedelta
from email.message import EmailMessage

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import main
from app.config import ROOT, Settings
from app.db import utcnow
from app.linkedin_alerts import job_id, linkedin_postings
from app.mail import parse_email, yahoo_alerts
from app.models import Execution, Match, Observation, Vacancy, Verification
from app.operations import store_alerts
from app.orchestration import reverify
from app.vacancies import ingest
from collectors.base_collector import Posting

CARD = """Technical Director
Example Marine
Piraeus, Attiki, Greece (Hybrid)
View job: https://www.linkedin.com/comm/jobs/view/1234567890/?trk=SECRET"""


def alert(plain=CARD, html=None):
    message = EmailMessage()
    message["Date"] = "Tue, 01 Dec 2026 10:00:00 +0200"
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
            assert str(url).endswith("/api/mail/linkedin")
            assert "EXAMPLEONLY" not in repr(kwargs) and "fixture@yahoo.com" not in repr(kwargs)
            return client.request(method, "/api/mail/linkedin", **kwargs)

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
