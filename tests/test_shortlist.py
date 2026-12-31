from datetime import timedelta

from fastapi.encoders import jsonable_encoder

from app.db import utcnow
from app.main import Preference, overview, record_feedback, runs, shortlist_page
from app.models import Match, SearchRun
from app.shortlist import shortlist
from app.vacancies import ingest
from collectors.base_collector import Posting
from dashboard.shortlist import card_html, summary_html


def role(session, source, number, *, title=None, duty="Manage offices", score=71, days=1):
    job, _ = ingest(
        session,
        Posting(
            company=f"Example {number}",
            title=title or f"Technical Director {number}",
            location="Athens",
            url=f"https://example.org/job/{number}",
            description=f"{duty}. Department {number}.",
            published_at=utcnow() - timedelta(days=days),
        ),
        source,
        {},
    )
    job.verification_status = "verified_active"
    job.last_verified = utcnow()
    job.match_score = score
    job.qualification_gaps = []
    match = session.get(Match, job.id)
    match.tier = "strong"
    match.gate = "eligible"
    match.criteria = {**match.criteria, "profile_relevant": True}
    session.flush()
    return job


def ids(data):
    return [card["id"] for card in data["cards"]]


def test_shortlist_filters_and_recent_page_agree_with_overview(session, source):
    fresh, older, stale, gap, review, applied, closed, remote, expired, old = [
        role(session, source, i, days=6 if i == 1 else 1) for i in range(10)
    ]
    stale.last_verified = utcnow() - timedelta(days=8)
    gap.qualification_gaps = ["Licence"]
    session.get(Match, review.id).gate = "review"
    applied.application_status = "applied"
    closed.status = "closed"
    remote.eligibility = "outside"
    expired.closing_at = utcnow() - timedelta(hours=2)
    old.published_at = utcnow() - timedelta(days=31)
    session.flush()
    default = overview(session)["shortlist"]
    assert sum(default["distribution"]) == default["total"] == 6
    assert default["counts"]["verified_picks"] == 2
    assert set(ids(default)) == {fresh.id, older.id, stale.id}
    assert ids(default)[-1] == stale.id
    assert set(ids(shortlist_page(session, "verified"))) == {fresh.id, older.id}
    assert (
        ids(shortlist_page(session, "recent"))
        == ids(overview(session, "recent")["shortlist"])
        == [fresh.id]
    )


def test_feedback_does_not_change_match_or_promote_past_verification_or_tier(session, source):
    a, b, similar = [role(session, source, i, duty="Maintain vessels", score=66) for i in range(3)]
    unrelated = role(session, source, 3, score=78)
    priority = role(session, source, 4, score=85)
    session.get(Match, priority.id).tier = "priority"
    a.application_status = "shortlisted"
    session.commit()
    assert ids(shortlist_page(session))[:3] == [priority.id, a.id, unrelated.id]
    record_feedback(session, b.id, Preference(choice="interested"))
    ranked = shortlist_page(session)
    assert ids(ranked)[0] == priority.id
    assert ids(ranked)[-2:] == [similar.id, unrelated.id]
    assert ranked["cards"][-2]["topic"] == "Fleet engineering"
    assert ranked["cards"][-2]["affinity"] == 1
    assert set(ids(shortlist_page(session, "interested"))) == {a.id, b.id}
    for job in [a, b]:
        record_feedback(session, job.id, Preference(choice="pass"))
    assert set(ids(shortlist_page(session, "passed"))) == {a.id, b.id}
    assert shortlist_page(session)["cards"][-1]["affinity"] == -1
    assert shortlist_page(session)["total"] == 5
    public = shortlist(session, utcnow(), set(), local=False)
    assert len(public["cards"]) == 5 and not public["personal"]
    assert all(not c["choice"] and not c["affinity"] for c in public["cards"])
    record_feedback(session, a.id, Preference(choice="clear"))
    assert ids(shortlist_page(session, "interested")) == [a.id]
    assert a.application_status == "shortlisted" and a.match_score == 66
    assert session.get(Match, a.id).gate == "eligible"
    assert all(not c["affinity"] for c in shortlist_page(session)["cards"])


def test_distinct_titles_first_without_losing_ads_and_unsafe_markup(session, source):
    jobs = [
        role(session, source, i, title="Technical Director" if i < 2 else None, score=78 - i)
        for i in range(6)
    ]
    first, last = shortlist_page(session), shortlist_page(session, page=999)
    assert first["more"] and not last["more"] and last["page"] == 1
    assert ids(first) + ids(last) == [jobs[i].id for i in (0, 2, 3, 4, 5, 1)]
    data = jsonable_encoder(first)
    card = data["cards"][0]
    card.update(position="<script>", company="<img>", location="A&B", url="javascript:alert(1)")
    markup = card_html(card, "Europe/Athens")
    assert "&lt;script&gt;" in markup and "&lt;img&gt;" in markup and "A&amp;B" in markup
    assert "javascript:" not in markup and "<a " not in markup
    assert summary_html(data, "Europe/Athens").count("<i style=") == 15


def test_compact_runs_retain_active_full_and_latest_mail(session):
    for status, scope in [
        ("completed", {"full_registry": True}),
        ("completed", {"linkedin": {"status": "ok"}}),
        ("completed", {}),
        ("paused", {}),
        ("running", {}),
        ("queued", {}),
        ("completed", {"full_registry": True, "source_id": "example"}),
    ]:
        session.add(SearchRun(status=status, scope=scope, selected=[]))
    session.commit()
    assert len(runs(session)) == 7
    assert [row["id"] for row in runs(session, compact=True)] == [7, 6, 5, 4, 2, 1]


def test_dashboard_bookmark_and_undo_only_change_local_feedback(session, source, monkeypatch):
    import httpx
    from streamlit.testing.v1 import AppTest

    from app.config import ROOT

    job = role(session, source, 1)
    session.commit()
    job_id = job.id
    initial = jsonable_encoder(overview(session))
    writes = []

    def fixture_api(client, method, url, **kwargs):
        if method == "PUT":
            assert url.endswith(f"/insights/feedback/{job_id}")
            choice = kwargs["json"]["choice"]
            writes.append(choice)
            body = record_feedback(session, job_id, Preference(choice=choice))
        elif url.endswith("/runs"):
            assert method == "GET" and kwargs["params"]["compact"]
            body = []
        else:
            assert method == "GET" and url.endswith(("/overview", "/shortlist"))
            data = shortlist_page(session, **kwargs["params"])
            body = {**initial, "shortlist": data} if url.endswith("/overview") else data
        return httpx.Response(
            200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=jsonable_encoder(body)
        )

    monkeypatch.setattr(httpx.Client, "request", fixture_api)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=15).run()
    assert not app.exception and not writes
    app.button(key=f"save-{job_id}").click().run()
    assert not app.exception and writes == ["interested"]
    assert ids(shortlist_page(session, "interested")) == [job_id]
    app.button(key=f"save-{job_id}").click().run()
    assert not app.exception and writes == ["interested", "clear"]
    assert not ids(shortlist_page(session, "interested"))
    assert job.application_status is None and job.match_score == 71
