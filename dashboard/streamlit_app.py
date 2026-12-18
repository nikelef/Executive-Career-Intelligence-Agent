import json
import os
from datetime import timedelta

import httpx
import pandas as pd
import streamlit as st
import yaml

from app.config import CONFIG, VACANCY_SCOPE_HEADER, Settings, load_yaml
from app.operations import STATUSES
from app.ranking import GREECE_BASED

SETTINGS = Settings()
API_URL = os.environ.get("ECIA_DASHBOARD_API_URL", "http://127.0.0.1:8000").rstrip("/")
PAGES = (
    "Executive Overview",
    "Vacancy Explorer",
    "Source Coverage",
    "Source Onboarding",
    "Employer Registry",
    "Maritime Intelligence",
    "Aerospace and Defence Intelligence",
    "Energy and Environmental Intelligence",
    "AI Recruitment Agents",
    "Candidate Profile",
    "Application Tracker",
    "Settings",
)
PENDING_RECRUITERS = "Pending recruiters"
PENDING_PUBLISHERS = "Publishers awaiting a route"
SOURCE_MARKETS = {"All markets": "all", "Greece": "greece", "International / untagged": "international"}

st.set_page_config(page_title="ECIA Executive Intelligence", page_icon="📊", layout="wide")
st.markdown(
    """<style>
    [data-testid="stAppViewContainer"]{background:#f2f5f8}
    [data-testid="stSidebar"]{background:#e5edf6}
    [data-testid="stMetric"]{background:white;border:1px solid #dce5ed;border-radius:12px;padding:1rem}
    h1,h2,h3{color:#102d4c}
    </style>""",
    unsafe_allow_html=True,
)


def request(method: str, path: str, **kwargs):
    token = SETTINGS.auth_token.get_secret_value()
    with httpx.Client(
        timeout=30, auth=("ecia", token) if token else None, trust_env=False, follow_redirects=False
    ) as client:
        response = client.request(method, f"{API_URL}/api{path}", **kwargs)
    if response.is_error:
        try:
            reason = response.json().get("detail", response.reason_phrase)
        except ValueError:
            reason = response.reason_phrase
        st.error(f"Request failed ({response.status_code}). {reason}")
        st.stop()
    if response.headers.get(VACANCY_SCOPE_HEADER) != GREECE_BASED:
        st.error("Restart the ECIA API to load the Greece-only vacancy policy.")
        st.stop()
    if "application/json" in response.headers.get("content-type", ""):
        return response.json()
    return response.content


def get(path, **kwargs):
    return request("GET", path, **kwargs)


def table(rows, *, key=None):
    if not rows:
        st.info("No records match this view.")
        return
    frame = pd.DataFrame(rows)
    if "job_description_url" in frame:
        frame = frame.drop(columns=["source_url"], errors="ignore")
        primary = ["company", "position", "job_description_url", "application_url", "location"]
        if "local_fit" in frame:
            frame = frame.rename(columns={"local_fit": "CV fit", "assessed_scope": "Role scope"})
            primary[2:2] = ["CV fit", "Role scope"]
        frame = frame[[*primary, *(column for column in frame if column not in primary)]]
    elif "website_url" in frame:
        primary = [
            "name",
            "postings_fetched",
            "greece_based_vacancies",
            "postings_outside_scope",
            "profile_matched_open",
            "website_url",
            "candidate_careers_url",
            "published_careers_page",
            "audit_status",
            "website_evidence_url",
        ]
        frame = frame[
            [
                *(column for column in primary if column in frame),
                *(column for column in frame if column not in primary),
            ]
        ]
        frame = frame.rename(
            columns={
                "postings_fetched": "Ads checked",
                "greece_based_vacancies": "Greece confirmed",
                "postings_outside_scope": "Outside or unconfirmed",
                "profile_matched_open": "Recent matches",
            }
        )
    for column in frame.columns:
        if column.endswith("_utc") or column in {"published_at", "publication_date", "last_interaction"}:
            values = pd.to_datetime(frame[column], format="mixed", utc=True, errors="coerce")
            if values.notna().any():
                frame[column] = values.dt.tz_convert(SETTINGS.timezone).dt.strftime("%Y-%m-%d %H:%M %Z")
        elif any(isinstance(value, (dict, list)) for value in frame[column]):
            frame[column] = frame[column].map(
                lambda value: (
                    json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                )
            )
    columns = {
        name: st.column_config.LinkColumn(label)
        for name, label in {
            "job_description_url": "Job description",
            "application_url": "Apply",
            "source_url": "Source URL",
            "career_url": "Careers URL",
            "website": "Website",
            "website_url": "Website",
            "published_careers_page": "Published careers page",
            "candidate_careers_url": "Careers lead to review",
            "website_evidence_url": "Website evidence",
        }.items()
        if name in frame
    }
    st.dataframe(frame, hide_index=True, width="stretch", column_config=columns, key=key)


def downloads(table_name):
    columns = st.columns(2)
    for button, extension in zip(columns, ("csv", "xlsx")):
        if button.button(f"Prepare {extension.upper()}", key=f"{table_name}-{extension}"):
            data = get(f"/exports/{table_name}/{extension}")
            button.download_button(
                f"Download {extension.upper()}", data, file_name=f"{table_name}.{extension}"
            )


def executive_overview():
    if st.button("Search now", type="primary"):
        run = request("POST", "/search")
        st.success(f"Search {run['run_id']} requested. Results appear as each source finishes.")
    st.caption("Press Search now to start a full search.")
    search_summary()
    if st.button("Generate executive report"):
        st.success(f"Report generated for {request('POST', '/report')['date']}")
        st.download_button("Download Markdown", get("/report/md"), "executive.md")
        st.download_button("Download HTML", get("/report/html"), "executive.html")


def open_onboarding(view: str):
    st.session_state["next_page"] = "Source Onboarding"
    st.session_state["onboarding_view"] = view
    st.rerun()


def run_issues(run: dict):
    run_id = run["id"]
    if not st.toggle(f"Show failed or partial sources for search #{run_id}", key=f"run-issues-{run_id}"):
        return
    rows = get(f"/runs/{run_id}/issues")
    table(
        [
            {
                "Source": row["source"],
                "Market tag": row["market"],
                "Outcome": row["outcome"].replace("_", " "),
                "Details": row["details"],
                "HTTP status": row["http_status"],
            }
            for row in rows
        ],
        key="run-issue-table",
    )
    retryable = {row["source_id"]: row["source"] for row in rows if row["can_retry"]}
    if retryable:
        source_id = st.selectbox(
            "Source with a temporary failure", list(retryable), format_func=retryable.__getitem__
        )
        if st.button("Retry selected source"):
            result = request("POST", "/runs", json={"source_id": source_id})
            st.success(f"Retry queued as search #{result['run_id']}.")


@st.fragment(run_every=timedelta(seconds=30))
def search_summary():
    runs = get("/runs")
    last_search = next(
        (
            row
            for row in runs
            if row.get("full_registry")
            and not any(row.get(scope) for scope in ("source_id", "sector", "due_only", "retry_run"))
        ),
        None,
    )
    if last_search:
        st.caption(
            f"Latest full search #{last_search['id']} · {last_search['status'].capitalize()} · "
            f"{last_search['completed']:,} completed · "
            f"{last_search['failed_or_partial']:,} failed or partial · "
            f"{last_search['not_searched']:,} outside vacancy collection for this run."
        )
        if onboarding := last_search.get("onboarding"):
            checked = onboarding["homepages_checked"]
            feeds = onboarding["feeds_checked"]
            if checked or feeds:
                details = []
                if checked:
                    details.append(f"{checked:,} approved homepages checked for careers links")
                if feeds:
                    details.append(f"{onboarding['feeds_validated']:,} of {feeds:,} feeds validated")
                st.caption("Source onboarding · " + " · ".join(details))
    if runs and runs[0] != last_search:
        targeted = runs[0]
        if targeted.get("mode") == "recruiter_onboarding":
            onboarding = targeted.get("onboarding", {})
            st.caption(
                f"Latest recruiter check #{targeted['id']} · {targeted['status'].capitalize()} · "
                f"{onboarding.get('homepages_checked', 0):,} homepages checked · "
                f"{onboarding.get('feeds_validated', 0):,} of {onboarding.get('feeds_checked', 0):,} feeds validated"
            )
        else:
            st.caption(
                f"Latest targeted search #{targeted['id']} · {targeted['status'].capitalize()} · "
                f"{targeted['completed']:,} of {targeted['sources']:,} selected sources completed · "
                f"{targeted['failed_or_partial']:,} failed or partial."
            )
    st.subheader("Current coverage")
    st.caption("Today's completion totals include full and targeted searches.")
    data = get("/overview")
    configured, *publisher_columns = st.columns(3)
    configured.metric(
        "Configured sources completed today", f"{data['successful_enabled']:,} / {data['enabled']:,}"
    )
    if (percent := data.get("coverage_enabled_pct")) is not None:
        configured.caption(f"{percent:.2f}% of configured sources")
    if publishers := data.get("vacancy_publisher_coverage"):
        for column, key, label in zip(
            publisher_columns,
            ("all", "greece"),
            ("Registered vacancy publishers covered today", "Publishers tagged Greece covered today"),
            strict=True,
        ):
            stats = publishers[key]
            column.metric(label, f"{stats['completed']:,} / {stats['registered']:,}")
            details = [f"{stats['outside_daily_search']:,} outside the configured search"]
            if (percent := stats.get("coverage_pct")) is not None:
                details.insert(0, f"{percent:.2f}% of registered publishers")
            column.caption(" · ".join(details))
            if later_failures := stats.get("failed_after_success"):
                column.caption(
                    f"{later_failures:,} completed earlier today but failed or returned partial results "
                    "on their latest check."
                )
        st.caption(
            f"Tracked separately · {publishers['directories']:,} directories · "
            f"{publishers['ats_vendors']:,} ATS vendors · "
            f"{publishers['shared_entries']:,} entries with a shared collection route"
        )
        gaps, recruiters = st.columns(2)
        if gaps.button("Review publisher onboarding gaps"):
            open_onboarding(PENDING_PUBLISHERS)
        if recruiters.button("Review pending recruiters"):
            open_onboarding(PENDING_RECRUITERS)
    if last_search and last_search["failed_or_partial"]:
        run_issues(last_search)
    if runs and runs[0] != last_search and runs[0]["failed_or_partial"]:
        run_issues(runs[0])
    if "weekly_matches" in data:
        st.caption(
            f"Vacancy Explorer · Past seven days · {data['weekly_matches']} active matches · "
            f"{data['weekly_verified']} directly verified"
        )
    fields = {
        "discovered": "Registered sources",
        "enabled": "Configured for search",
        "registry_backlog": "Entries outside the configured search",
        "new_vacancies": "Active matches posted in 3 days",
        "verified_active": "Directly verified in this window",
        "priority": "Priority opportunities",
        "published_base_salary_with_eur_minimum": "Published base in EUR",
        "new_directory_records": "New directory records",
        "intelligence_signals": "Recruitment signals",
        "ai_calls": "AI inference requests today",
        "ai_cost_recorded_eur": "Recorded AI costs (EUR)",
    }
    for index, (field, label) in enumerate(fields.items()):
        if index % 4 == 0:
            columns = st.columns(4)
        if field == "registry_backlog":
            value = data["discovered"] - data["enabled"]
        else:
            value = data[field]
        columns[index % 4].metric(
            label,
            f"{value}%"
            if field.endswith("_pct") and value is not None
            else "Unavailable"
            if value is None
            else value,
        )


def cv_review(review):
    st.subheader("Local CV review")
    st.caption(f"{review['model']} · Advisory only. Eligibility and scores use ECIA rules.")
    st.write(f"**{review['fit'].capitalize()} fit** · {review['scope'].capitalize()} scope")
    if review["fit"] == "direct":
        st.caption(
            "A work skill matches the title. Check sector experience and qualifications separately."
        )
    for key, label in (
        ("work", "Employment"),
        ("project", "Independent project"),
        ("cv", "Other CV term"),
    ):
        if review[key]:
            st.text(f"{label} · {review[key]}")
    st.caption("Evidence from the posting")
    st.text(review["evidence"])
    if review["check"] and review["check"] != review["evidence"]:
        st.caption("Requirement to check")
        st.text(review["check"])
    if review.get("other_requirements"):
        st.caption("Additional experience or credential wording")
        for line in review["other_requirements"]:
            st.text(line)
    for action in review["actions"]:
        st.info(action)


def show_weekly_vacancies():
    st.session_state["vacancy-period"] = 7


def vacancy_explorer(sector=None):
    params = {}
    sector_page = sector is not None
    if sector is None:
        sectors = {
            "All sectors": None,
            "Maritime": "maritime",
            "Aerospace and defence": "aerospace",
            "Energy and environment": "energy",
            "Technology": "technology",
        }
        sector = sectors[st.selectbox("Sector", list(sectors))]
    if sector:
        params["sector"] = sector
    st.caption("Active Greece-based vacancies that match your profile.")
    params["days"] = st.selectbox(
        "Posted in the past",
        (3, 7, 30),
        index=2 if sector_page else 0,
        key="sector-period" if sector_page else "vacancy-period",
        format_func=lambda days: f"{days} days",
    )
    left, middle = st.columns(2)
    params["query"] = left.text_input("Company or position")
    params["minimum"] = middle.slider("Minimum provisional score", 0, 100, 0)
    status = st.selectbox(
        "Verification",
        [
            "All",
            "verified_active",
            "employer_listed",
            "recruiter_listed",
        ],
    )
    if status != "All":
        params["verification"] = status
    page = st.number_input("Result page", min_value=1, value=1, step=1)
    params["offset"] = (page - 1) * 500
    rows = get("/vacancies", params=params)
    if not rows and not sector_page and params["days"] == 3 and page == 1:
        week = get("/vacancies", params={**params, "days": 7})
        if week:
            st.info("No matching vacancies were posted in the past 72 hours.")
            count = f"{len(week)}" if len(week) < 500 else "500+"
            st.button(
                f"Show seven-day results ({count})", on_click=show_weekly_vacancies, type="primary"
            )
            return
    if rows and "local_fit" in rows[0]:
        assessed = sum(bool(row["local_fit"]) for row in rows)
        st.caption(
            f"Local CV review covers {assessed} of {len(rows)} results on this page. Select a vacancy below for evidence and next steps."
        )
        if assessed:
            fit = st.selectbox(
                "CV fit on this page", ["All", "Direct", "Transferable", "Weak", "Unclear", "Unreviewed"]
            )
            if fit != "All":
                rows = [row for row in rows if (row["local_fit"] or "unreviewed") == fit.lower()]
                if not rows:
                    st.info("No vacancies on this page match that CV fit.")
                    return
    if (
        not rows
        and sector
        and not params["query"]
        and not params["minimum"]
        and status == "All"
        and page == 1
    ):
        feeds = [
            source
            for source in get("/sources")
            if source["enabled"]
            and source["sector"] == sector
            and source["adapter"] not in {"directory", "news_rss"}
        ]
        operational = sum(source["operational"] for source in feeds)
        if not feeds:
            st.info("This sector has no enabled vacancy sources. See Source Coverage for the register.")
        elif not operational:
            st.info(
                "Collection has yet to complete successfully for this sector. See Source Coverage for details."
            )
        else:
            st.info(
                f"{operational} operational sources. The current sector results contain zero eligible vacancies."
            )
    else:
        table(rows)
    if not sector_page and params["days"] == 3:
        downloads("vacancies")
    if rows:
        choices = {row["id"]: f"{row['company']} · {row['position']}" for row in rows}
        selected = st.selectbox(
            "Vacancy evidence", list(choices), format_func=lambda item: choices[item], index=None
        )
        if selected:
            record = get(f"/vacancies/{selected}")
            st.link_button("Open job description", record["job_description_url"])
            if record["application_url"]:
                st.link_button("Open application", record["application_url"])
            if record["profile_match_reason"]:
                st.caption(record["profile_match_reason"])
            if record.get("gaps"):
                st.warning("These mandatory qualifications need evidence.")
                for gap in record["gaps"]:
                    st.text(gap)
            if review := record.get("profile_review"):
                cv_review(review)
            if evidence := record.get("role_evidence"):
                method = evidence.get("model") or "Keyword match"
                st.caption(f"Posting excerpt · {evidence['topic']} · {method}")
                st.text(evidence["excerpt"])
            if record["description"]:
                st.text(record["description"])
            else:
                st.caption("Open the employer listing for the full job description.")
            table(record["evidence"])
            with st.form("vacancy-application"):
                state = st.selectbox("Application status", STATUSES)
                notes = st.text_area("Private notes", max_chars=4000)
                if st.form_submit_button("Save application status"):
                    request("PUT", f"/applications/{selected}", json={"status": state, "notes": notes})
                    st.success("Application history updated.")


def source_coverage():
    window = st.radio("Coverage period", ("daily", "weekly", "monthly"), horizontal=True)
    stats = get("/coverage", params={"window": window})
    a, b, c = st.columns(3)
    a.metric(
        "Full register searched",
        f"{stats['coverage_registry_pct']}%" if stats["coverage_registry_pct"] is not None else "—",
    )
    b.metric(
        "Enabled-register coverage",
        f"{stats['coverage_enabled_pct']}%" if stats["coverage_enabled_pct"] is not None else "—",
    )
    c.metric("Sources unattempted", stats["not_attempted_total"])
    st.caption("Coverage counts sources with a successful collection during this period.")
    term = st.text_input("Find a source").casefold()
    filter_type = st.selectbox(
        "Source state",
        [
            "All",
            "Operational",
            "Ads checked, none confirmed in Greece",
            "Website identified",
            "Needs website research",
            "Careers page identified",
            "Careers leads",
            "Needs careers URL",
            "Separately configured feed",
            "Not attempted",
            "Failed or partial",
        ],
    )
    rows = [source for source in get("/sources") if term in source["name"].casefold()]
    if filter_type == "Operational":
        rows = [row for row in rows if row["operational"]]
    elif filter_type == "Ads checked, none confirmed in Greece":
        rows = [
            row
            for row in rows
            if (row.get("postings_fetched") or 0) > 0
            and row.get("greece_based_vacancies") == 0
            and row["outcome"].startswith("successful")
        ]
    elif filter_type == "Website identified":
        rows = [row for row in rows if row.get("website_url")]
    elif filter_type == "Needs website research":
        rows = [row for row in rows if row["id"].startswith("seed-") and not row.get("website_url")]
    elif filter_type == "Careers page identified":
        rows = [row for row in rows if row.get("published_careers_page")]
    elif filter_type == "Careers leads":
        rows = [row for row in rows if row.get("candidate_careers_url") and not row["enabled"]]
        st.caption(
            "Links found on employer websites. Each needs a live listing check before activation."
        )
    elif filter_type == "Needs careers URL":
        rows = [
            row
            for row in rows
            if row["audit_status"]
            in {"needs_verified_career_url", "website_identified_needs_careers_url"}
        ]
    elif filter_type == "Separately configured feed":
        rows = [row for row in rows if row["audit_status"] == "separately_configured_feed"]
    elif filter_type == "Not attempted":
        rows = [row for row in rows if row["outcome"] == "not_attempted"]
    elif filter_type == "Failed or partial":
        rows = [
            row
            for row in rows
            if not row["outcome"].startswith("successful") and row["outcome"] != "not_attempted"
        ]
    st.caption(
        "Ad counts reflect each publisher’s latest search. A blank means no count was recorded. "
        "Recent matches also have to pass the date and relevance filters."
    )
    table(
        [
            {key: value for key, value in row.items() if key not in {"due", "next_due_utc"}}
            for row in rows
        ]
    )
    downloads("sources")
    names = {row["id"]: row["name"] for row in rows}
    name = st.selectbox("Source detail", list(names), format_func=lambda item: names[item], index=None)
    if name:
        detail = get(f"/sources/{name}")
        table(detail["executions"])
        if st.button("Queue source collection"):
            st.success(request("POST", "/runs", json={"source_id": name}))
        with st.form("source-edit"):
            editable = st.text_area(
                "Source settings (YAML)",
                yaml.safe_dump(detail["configuration"], sort_keys=False),
                height=340,
                key=f"settings-{name}",
            )
            if st.form_submit_button("Save reviewed source"):
                request("PUT", f"/sources/{name}", json=yaml.safe_load(editable))
                st.success("Saved.")


def onboarding_jobs(names: dict, source_id: str | None = None):
    for job in get("/onboarding/matches"):
        if source_id is not None and source_id not in job["source_ids"]:
            continue
        job.pop("id")
        job.pop("source_ids")
        primary_source = job.pop("source_id")
        job["source"] = names.get(primary_source, primary_source)
        yield job


def source_onboarding():
    rows = get("/onboarding")
    names = {row["id"]: row["name"] for row in rows}
    publishers = [row for row in rows if row["vacancy_publisher"]]
    pending = [row for row in publishers if not row["enabled"]]
    view = st.radio(
        "View",
        (PENDING_RECRUITERS, PENDING_PUBLISHERS, "Matching jobs", "Full registry"),
        horizontal=True,
        key="onboarding_view",
    )
    if view == "Matching jobs":
        st.caption("Active Greece-based profile matches posted in the past 72 hours.")
        if jobs := list(onboarding_jobs(names)):
            table(jobs, key="onboarding-matches")
        else:
            st.info("No active Greece-based profile matches were posted in the past 72 hours.")
        return
    if view == PENDING_RECRUITERS:
        rows = sorted(
            (row for row in rows if row["pending_recruiter"]),
            key=lambda row: (row["market"] != "GR", not row.get("candidate_careers_url"), row["name"]),
        )
        greek = sum(row["market"] == "GR" for row in rows)
        greece, international = st.columns(2)
        greece.metric("Pending recruiters tagged Greece", greek)
        international.metric("Pending international or untagged recruiters", len(rows) - greek)
    else:
        if view == PENDING_PUBLISHERS:
            rows = pending
        a, b, c = st.columns(3)
        a.metric("Vacancy publishers in scope", len(publishers))
        b.metric("Configured vacancy publishers", len(publishers) - len(pending))
        c.metric("Publishers awaiting a collection route", len(pending))
        if st.button("Search now", type="primary"):
            run = request("POST", "/search")
            st.success(f"Search {run['run_id']} requested.")
    left, middle, right = st.columns(3)
    term = left.text_input("Find a registry entry").casefold()
    state = middle.selectbox(
        "Onboarding state",
        ["all", *sorted({row["status"] for row in rows})],
        format_func=lambda value: value.replace("_", " ").capitalize(),
    )
    market = SOURCE_MARKETS[right.selectbox("Source market", tuple(SOURCE_MARKETS))]
    if view == PENDING_RECRUITERS and st.button("Check approved recruiter routes", type="primary"):
        result = request("POST", "/onboarding/recruiters/check", params={"market": market})
        if result["run_id"] is None:
            st.info("No approved recruiter routes are due for a check in this market.")
        else:
            st.success(f"Recruiter check #{result['run_id']} queued for {result['selected']} sources.")
    rows = [
        row
        for row in rows
        if term in row["name"].casefold()
        and (state == "all" or row["status"] == state)
        and (market == "all" or (market == "greece") == (row["market"] == "GR"))
    ]
    table(
        [{key: value for key, value in row.items() if key != "pending_recruiter"} for row in rows],
        key="onboarding-table",
    )
    choices = {row["id"]: row for row in rows}
    source_id = st.selectbox(
        "Review registry entry", list(choices), format_func=lambda key: choices[key]["name"], index=None
    )
    if not source_id:
        return
    selected = choices[source_id]
    st.caption(selected["next_action"])
    st.subheader("Matching jobs from this source")
    related = list(onboarding_jobs(names, selected["shared_source"] or source_id))
    if related:
        table(related, key="onboarding-source-matches")
    else:
        st.info("No active Greece-based profile matches from this source in the past 72 hours.")
    details = get(f"/onboarding/{source_id}")
    table(details["history"], key="onboarding-history")
    if selected["enabled"]:
        return
    phase = st.radio(
        "Approve a route",
        ("homepage", "feed"),
        format_func=lambda x: {"homepage": "Official website", "feed": "Public vacancy board"}[x],
        horizontal=True,
    )
    default_url = selected["website_url"] if phase == "homepage" else selected["candidate_careers_url"]
    with st.form(f"onboarding-approval-{source_id}-{phase}"):
        url = st.text_input("Reviewed URL", default_url or "")
        evidence = st.text_input("Evidence URL", default_url or "")
        confirmed = st.checkbox("I verified the organisation, URL and public access terms.")
        if st.form_submit_button("Queue for the next search"):
            if not confirmed:
                st.error("Confirm the access review before queuing the source.")
            else:
                request(
                    "PUT",
                    f"/onboarding/{source_id}/{phase}",
                    json={"url": url, "evidence_url": evidence, "confirmed": confirmed},
                )
                next_search = (
                    "a recruiter check or full search"
                    if selected["pending_recruiter"]
                    else "a full search"
                )
                st.success(f"Approval saved. Run {next_search} to advance this entry.")
    with st.expander("Record a review decision"):
        with st.form(f"onboarding-decision-{source_id}"):
            decision = st.selectbox(
                "Decision",
                ["manual_alert", "no_public_listings", "shared_feed", "excluded"],
                format_func=lambda value: value.replace("_", " ").capitalize(),
            )
            reason = st.text_input("Reason")
            evidence_link = st.text_input("Decision evidence URL", selected["website_url"] or "")
            other = st.text_input("Operational source ID for a shared feed")
            if st.form_submit_button("Save decision"):
                request(
                    "POST",
                    f"/onboarding/{source_id}/decision",
                    json={
                        "status": decision,
                        "reason": reason,
                        "evidence_url": evidence_link,
                        "shared_source_id": other or None,
                    },
                )
                st.success("Review decision saved.")


def employer_registry():
    overview = get("/overview")
    target = load_yaml(CONFIG / "settings.yaml")["discovery"]["validated_greek_shipping_target"]
    st.metric("Validated Greek shipping employers", f"{overview['validated_greek_shipping']} / {target}")
    st.caption(
        "Includes ship operators, marine service providers and equipment suppliers with Greek operations. "
        "Reviewed name variants count once. The registry retains each record and its evidence. "
        "Careers pages may accept general applications. Check Source Onboarding for configured searches."
    )
    greek_shipping = st.toggle("Only show validated Greek shipping employers", value=True)
    query = st.text_input("Find employers")
    page = st.number_input("Result page", min_value=1, value=1, step=1)
    rows = get(
        "/employers",
        params={"query": query, "offset": (page - 1) * 500, "greek_shipping": greek_shipping},
    )
    table(rows)
    names = {row["id"]: row for row in rows}
    selection = st.selectbox(
        "Review employer", list(names), format_func=lambda value: names[value]["company"], index=None
    )
    if selection:
        record = names[selection]
        table(get(f"/employers/{selection}/discoveries"))
        with st.form("employer-review"):
            website = st.text_input("Reviewed official website", record["website"] or "")
            careers = st.text_input("Reviewed careers page", record["career_url"] or "")
            country = st.text_input("Confirmed country code", record["country"] or "")
            sector = st.text_input("Sector", record["sector"] or "")
            confirm = st.checkbox("I verified the organisation and official website")
            if st.form_submit_button("Record employer validation") and confirm:
                request(
                    "PUT",
                    f"/employers/{selection}",
                    json={
                        "website": website,
                        "career_url": careers or None,
                        "country": country or None,
                        "sector": sector or None,
                    },
                )
                st.success("Employer validation recorded.")


def candidate_profile():
    data = get("/profile")
    pinned = data["profile"].get("references", {}).get("cv_document_id")
    if pinned:
        st.caption(
            f"CV document {pinned} is selected for local review. Other uploads are kept separately."
        )
    with st.form("profile"):
        value = st.text_area(
            "Candidate profile YAML", yaml.safe_dump(data["profile"], sort_keys=False), height=460
        )
        if st.form_submit_button("Save profile and rescore vacancies"):
            st.success(request("PUT", "/profile", json=yaml.safe_load(value)))
    kind = st.radio("Document purpose", ("cv", "portfolio"), horizontal=True)
    file = st.file_uploader("Upload DOCX, PDF or TXT", type=("docx", "pdf", "txt"))
    if file and st.button("Store document"):
        request("POST", f"/profile/documents/{kind}", files={"file": (file.name, file.getvalue())})
        st.rerun()
    if data["documents"]:
        table(data["documents"])
    with st.expander("Delete profile and application data"):
        confirm = st.checkbox(
            "Permanently remove stored profile, documents, matching output and application notes"
        )
        if confirm and st.button("Delete stored candidate data"):
            request("DELETE", "/profile")
            st.success("Deleted from the application database.")
            st.caption("The private YAML file, exports and backups are separate local files.")


def ai_platforms():
    rows = get("/platforms")
    view = st.radio("View", ("Public vacancies", "Platform directory"), horizontal=True)
    if view == "Public vacancies":
        feeds = {row["id"]: row for row in rows if row["collection_enabled"] and row["public_jobs_url"]}
        if not feeds:
            st.info("No recruitment platform has an approved public vacancy collection route.")
            return
        source_id = st.selectbox(
            "Recruitment platform", list(feeds), format_func=lambda key: feeds[key]["platform"]
        )
        st.link_button("Open the publisher's job board", feeds[source_id]["public_jobs_url"])
        st.caption(
            "Active Greece-based vacancies published in the past 30 days that match your profile."
        )
        jobs = get("/vacancies", params={"source_id": source_id, "days": 30})
        if jobs:
            table(jobs, key="platform-jobs")
        else:
            st.info(
                "No matching Greece-based postings from this publisher were found in the past 30 days."
            )
        return
    st.caption(
        "Platform profiles and integration records. Public listings are available in Public vacancies."
    )
    table(rows, key="platform-directory")
    names = {row["id"]: row for row in rows}
    key = st.selectbox(
        "Recruitment platform", list(names), format_func=lambda row: names[row]["platform"], index=None
    )
    if key:
        fields = (
            "registration",
            "profile_completeness",
            "integration",
            "latest_opportunities",
            "introductions",
            "greece_eligibility",
            "compensation_model",
            "engagement",
            "approval_required",
        )
        with st.form(f"platform-{key}"):
            values = {
                label: st.text_input(label.replace("_", " ").capitalize(), names[key].get(label, ""))
                for label in fields
            }
            if st.form_submit_button("Save platform record"):
                request("PUT", f"/platforms/{key}", json=values)
                st.success("Saved.")


def recruitment_signals(sector):
    st.caption("Published contracts, investments and other developments that may lead to hiring.")
    rows = get("/intelligence", params={"sector": sector})
    if not rows:
        st.info("No hiring-related developments have been recorded from the monitored feeds.")
        return
    fields = ("headline", "event_type", "published_at", "publisher", "source_url")
    table([{field: row.get(field) for field in fields} for row in rows], key="recruitment-signals")


def sector_intelligence(sector):
    view = st.radio(
        "View", ("Vacancies", "Recruitment signals"), horizontal=True, key=f"sector-view-{sector}"
    )
    if view == "Vacancies":
        vacancy_explorer(sector)
    else:
        recruitment_signals(sector)


def applications():
    rows = get("/applications")
    table(rows)
    if rows:
        ids = {row["application_id"]: row for row in rows}
        chosen = st.selectbox(
            "Application history", list(ids), format_func=lambda item: ids[item]["position"], index=None
        )
        if chosen:
            table(get(f"/applications/{chosen}/history"))


def settings_page():
    st.subheader("Collection worker")
    sector = st.selectbox(
        "Search a single sector", ["maritime", "aerospace", "energy", "technology", "executive"]
    )
    if st.button("Search sector"):
        result = request("POST", "/runs", json={"sector": sector})
        st.success(f"Search {result['run_id']} queued for {result['selected']} sources.")
    runs = get("/runs")
    table(runs)
    if runs:
        selected = st.selectbox("Collection run", [row["id"] for row in runs], index=None)
        if selected:
            a, b = st.columns(2)
            if a.button("Cancel selected run"):
                st.success(request("POST", f"/runs/{selected}/cancel"))
            if b.button("Retry incomplete sources"):
                st.success(request("POST", "/runs", json={"retry_run": selected}))
    st.subheader("Job-alert email")
    file = st.file_uploader("Import a local EML", type="eml")
    if file and st.button("Import job alert"):
        st.success(request("POST", "/mail/eml", files={"file": (file.name, file.getvalue())}))
    st.subheader("Operator configuration")
    st.json(
        {
            "timezone": SETTINGS.timezone,
            "global_http_concurrency": SETTINGS.http_concurrency,
            "domain_http_concurrency": SETTINGS.domain_concurrency,
            "routes_configured": list(SETTINGS.ai_routes),
            "local_evidence_model": SETTINGS.local_evidence_model or "Off",
            "local_cv_review": SETTINGS.profile_review_model or "Off",
            "local_review_days": SETTINGS.local_review_days,
            "cloud_candidate_processing_enabled": SETTINGS.allow_cloud_profile,
            "notifications_enabled": SETTINGS.notification_enabled,
        }
    )
    st.caption(
        "Schedules and scoring are loaded from the project configuration. Store credentials in the environment or Render secrets."
    )
    with st.expander("Schedules and scoring"):
        st.json(load_yaml(CONFIG / "schedules.yaml"))
        st.json(load_yaml(CONFIG / "scoring.yaml"))


if next_page := st.session_state.pop("next_page", None):
    st.session_state["current_page"] = next_page
with st.sidebar:
    st.title("ECIA")
    page = st.radio("Executive intelligence", PAGES, label_visibility="collapsed", key="current_page")
st.title(page)
try:
    if page == "Executive Overview":
        executive_overview()
    elif page == "Vacancy Explorer":
        vacancy_explorer()
    elif page == "Source Coverage":
        source_coverage()
    elif page == "Source Onboarding":
        source_onboarding()
    elif page == "Employer Registry":
        employer_registry()
    elif page == "Maritime Intelligence":
        sector_intelligence("maritime")
    elif page == "Aerospace and Defence Intelligence":
        sector_intelligence("aerospace")
    elif page == "Energy and Environmental Intelligence":
        sector_intelligence("energy")
    elif page == "AI Recruitment Agents":
        ai_platforms()
    elif page == "Candidate Profile":
        candidate_profile()
    elif page == "Application Tracker":
        applications()
    else:
        settings_page()
except httpx.RequestError:
    st.error("The ECIA API is unavailable. Start the local API on port 8000.")
except yaml.YAMLError:
    st.error("The YAML could not be parsed.")
