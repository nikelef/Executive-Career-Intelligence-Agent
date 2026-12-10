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
    "Corporate Intelligence",
    "Candidate Profile",
    "Application Tracker",
    "Settings",
)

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
        frame = frame[[*primary, *(column for column in frame if column not in primary)]]
    elif "website_url" in frame:
        primary = [
            "name",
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
    st.caption("Automatic search runs every 24 hours while ECIA is running and the computer is awake.")
    search_summary()
    if st.button("Generate executive report"):
        st.success(f"Report generated for {request('POST', '/report')['date']}")
        st.download_button("Download Markdown", get("/report/md"), "executive.md")
        st.download_button("Download HTML", get("/report/html"), "executive.html")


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
        st.caption(
            f"Latest targeted search #{targeted['id']} · {targeted['status'].capitalize()} · "
            f"{targeted['completed']:,} of {targeted['sources']:,} selected sources completed · "
            f"{targeted['failed_or_partial']:,} failed or partial."
        )
    st.subheader("Current coverage")
    st.caption("Today's completion totals include full and targeted searches.")
    data = get("/overview")
    if publishers := data.get("vacancy_publisher_coverage"):
        publisher_columns = st.columns(2)
        for column, key, label in zip(
            publisher_columns,
            ("all", "greece"),
            ("Vacancy publishers", "Publishers tagged Greece"),
            strict=True,
        ):
            stats = publishers[key]
            column.metric(
                f"{label} completed today", f"{stats['completed']:,} / {stats['registered']:,}"
            )
            column.caption(
                f"{stats['enabled']:,} configured for daily search · "
                f"{stats['outside_daily_search']:,} outside daily search"
            )
        st.caption(
            f"Tracked separately · {publishers['directories']:,} directories · "
            f"{publishers['ats_vendors']:,} ATS vendors · "
            f"{publishers['shared_entries']:,} entries with a shared collection route"
        )
    fields = {
        "discovered": "Registered sources",
        "enabled": "Configured for daily search",
        "successful_enabled": "Daily sources completed today",
        "registry_backlog": "Entries outside daily search",
        "coverage_registry_pct": "Share of all registered sources completed today",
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
        if field == "successful_enabled":
            value = f"{data[field]} / {data['enabled']}"
        elif field == "registry_backlog":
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


def vacancy_explorer(sector=None):
    params = {}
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
    st.caption("Active Greece-based matches with a published date in the past 72 hours.")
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
    if (
        not rows
        and sector
        and not params["query"]
        and not params["minimum"]
        and status == "All"
        and page == 1
    ):
        feeds = [
            source for source in get("/sources") if source["enabled"] and source["sector"] == sector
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


def source_onboarding():
    rows = get("/onboarding")
    jobs = get("/onboarding/matches")
    names = {row["id"]: row["name"] for row in rows}
    jobs_by_source: dict[str, list[dict]] = {}
    for job in jobs:
        job.pop("id")
        source_ids = job.pop("source_ids")
        primary_source = job.pop("source_id")
        job["source"] = names.get(primary_source, primary_source)
        for observed in source_ids:
            jobs_by_source.setdefault(observed, []).append(job)
    enabled_states = ("daily_operational", "daily_configured", "daily_partial", "access_restricted")
    a, b, c = st.columns(3)
    a.metric("Registry entries reviewed", sum(bool(row["reviewed_utc"]) for row in rows))
    b.metric("Configured for daily collection", sum(row["status"] in enabled_states for row in rows))
    c.metric(
        "Feeds ready for validation",
        sum(row["status"] in ("validation_ready", "validation_retry") for row in rows),
    )
    st.caption(
        "A full search reviews the register and checks approved websites and feeds before collecting vacancies."
    )
    if st.button("Search now", type="primary"):
        run = request("POST", "/search")
        st.success(f"Search {run['run_id']} requested.")
    view = st.radio("View", ("Matching jobs", "Full registry"), horizontal=True)
    if view == "Matching jobs":
        st.caption("Active Greece-based profile matches posted in the past 72 hours.")
        if jobs:
            table(jobs, key="onboarding-matches")
        else:
            st.info("No active Greece-based profile matches were posted in the past 72 hours.")
        return
    left, middle, right = st.columns(3)
    term = left.text_input("Find a registry entry").casefold()
    state = middle.selectbox(
        "Onboarding state",
        ["all", *sorted({row["status"] for row in rows})],
        format_func=lambda value: value.replace("_", " ").capitalize(),
    )
    market = right.selectbox("Source market", ("All markets", "Greece"))
    rows = [
        row
        for row in rows
        if term in row["name"].casefold()
        and (state == "all" or row["status"] == state)
        and (market != "Greece" or row.get("market") == "GR")
    ]
    table(rows, key="onboarding-table")
    choices = {row["id"]: row for row in rows}
    source_id = st.selectbox(
        "Review registry entry", list(choices), format_func=lambda key: choices[key]["name"], index=None
    )
    if not source_id:
        return
    selected = choices[source_id]
    st.caption(selected["next_action"])
    st.subheader("Matching jobs from this source")
    related = jobs_by_source.get(selected["shared_source"] or source_id, [])
    if related:
        table(related, key="onboarding-source-matches")
    else:
        st.info("No active Greece-based profile matches from this source in the past 72 hours.")
    details = get(f"/onboarding/{source_id}")
    table(details["history"], key="onboarding-history")
    if selected["status"] in enabled_states:
        return
    phase = st.radio(
        "Approve a route",
        ("homepage", "feed"),
        format_func=lambda x: {"homepage": "Official website", "feed": "Public ATS board"}[x],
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
                st.success("Approval saved. The next full search will advance this entry.")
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
    st.metric("Validated Greek shipping employers", f"{overview['validated_greek_shipping']} / 700")
    query = st.text_input("Find employers")
    page = st.number_input("Result page", min_value=1, value=1, step=1)
    rows = get("/employers", params={"query": query, "offset": (page - 1) * 500})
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
    st.caption("This register tracks external recruitment platforms and authorised integrations.")
    if SETTINGS.local_evidence_model:
        st.info(f"Local vacancy evidence uses {SETTINGS.local_evidence_model}. See Vacancy Explorer.")
    elif not SETTINGS.ai_routes:
        st.info("AI vacancy analysis is off. The vacancy search and matching use local Python rules.")
    rows = get("/platforms")
    table(rows)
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


with st.sidebar:
    st.title("ECIA")
    page = st.radio("Executive intelligence", PAGES, label_visibility="collapsed")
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
        vacancy_explorer("maritime")
    elif page == "Aerospace and Defence Intelligence":
        vacancy_explorer("aerospace")
    elif page == "Energy and Environmental Intelligence":
        vacancy_explorer("energy")
    elif page == "AI Recruitment Agents":
        ai_platforms()
    elif page == "Corporate Intelligence":
        table(get("/intelligence"))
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
