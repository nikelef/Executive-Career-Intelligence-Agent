import json
import os
from datetime import datetime
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
import streamlit as st
import yaml

from app.config import (
    CONFIG,
    RECENT_VACANCY_DAYS,
    REFRESH_SECONDS,
    UNDATED_WINDOW_DAYS,
    VACANCY_SCOPE_HEADER,
    Settings,
    load_yaml,
)
from app.ranking import GREECE_BASED
from app.source_websites import website_host
from dashboard.briefing import brief_view, publication_html, watch_button, watch_view
from dashboard.insights import feedback_controls, insights_view
from dashboard.publishers import (
    approved_accounts_view,
    discovery_view,
    expansion_view,
    local_time,
    performance_view,
)
from dashboard.shortlist import render_shortlist

SETTINGS = Settings()
API_URL = os.environ.get("ECIA_DASHBOARD_API_URL", "http://127.0.0.1:8000").rstrip("/")
PAGES = {
    "Overview": ":material/dashboard: Overview",
    "Opportunities": ":material/work_outline: Opportunities",
    "Recruiters": ":material/groups: Recruiters",
    "Applications": ":material/checklist: Applications",
    "Settings": ":material/settings: Settings",
}
SECTORS = {"Maritime": "maritime", "Aerospace & defence": "aerospace", "Energy & environment": "energy"}
PENDING_RECRUITERS = "Pending recruiters"
PENDING_PUBLISHERS = "Publishers awaiting a route"
PENDING_ADVERTISERS = "Advertiser accounts"
PUBLISHER_GAPS = {
    "review_website": "websites to review",
    "manual_alert": "manual or alert-only sources",
    "find_website": "websites to identify",
    "discovery_checked": "sites checked without a usable feed",
    "feed_review": "feeds to review",
    "discovery_blocked": "blocked website checks",
    "validation_blocked": "blocked feed checks",
    "no_public_listings": "without public listings",
    "excluded": "excluded",
}
SOURCE_MARKETS = {"All markets": "all", "Greece": "greece", "International / untagged": "international"}
ROLE_SCOPES = {
    "all": "All matches",
    "core": "Core roles",
    "related": "Related roles",
    "scientific": "Scientific & research",
}

st.set_page_config(page_title="ECIA · Career intelligence", page_icon=":material/work:", layout="wide")
st.html(f"<style>{Path(__file__).with_name('style.css').read_text(encoding='utf-8')}</style>")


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


def level_label(tier):
    return {"lower": "Below band", "review": "Needs review"}.get(tier, (tier or "").capitalize())


def table(rows, *, key=None, compact=False):
    if not rows:
        st.info("No records match this view.")
        return
    import pandas as pd

    frame = pd.DataFrame(rows)
    if "job_description_url" in frame:
        frame = frame.drop(columns=["source_url"], errors="ignore")
        primary = ["company", "job_description_url", "location", "position", "application_url"]
        if "local_fit" in frame:
            frame = frame.rename(columns={"local_fit": "CV fit", "assessed_scope": "Role scope"})
            primary[4:4] = ["CV fit", "Role scope"]
        frame = frame[[column for column in dict.fromkeys([*primary, *frame]) if column in frame]]
        if compact:
            fields = {
                "position": "Position",
                "company": "Company",
                "job_description_url": "job_description_url",
                "location": "Location",
                "verification": "Status",
                "cv_evidence": "CV evidence",
                "action": "Next step",
                "tier": "Level",
                "score": "Score",
                "CV fit": "CV fit",
                "role_scope": "Match",
                "working_arrangement": "Arrangement",
                "employment_type": "Contract",
                "application_url": "application_url",
                "publication_date": "Posted",
            }
            if "verification" in frame:
                frame["verification"] = frame["verification"].str.replace("_", " ").str.capitalize()
            if "lead_source" in frame:
                imported = frame["lead_source"].eq("LinkedIn")
                frame.loc[imported, "verification"] = "LinkedIn lead"
                if imported.all():
                    fields.pop("CV fit")
                elif "CV fit" in frame:
                    frame.loc[imported, "CV fit"] = "Title only"
                frame["Imported"] = frame["first_seen_utc"].where(imported)
                fields["Imported"] = "Imported"
            if "publication_date" in frame and frame["publication_date"].isna().all():
                fields.pop("publication_date")
                if "Imported" not in frame:
                    fields["first_seen_utc"] = "First seen"
            frame = frame[[field for field in fields if field in frame]].rename(columns=fields)
            if "Level" in frame:
                frame["Level"] = frame["Level"].map(level_label)
            if "Match" in frame:
                frame["Match"] = frame["Match"].str.capitalize()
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
        if column.endswith("_utc") or column in {
            "published_at",
            "publication_date",
            "last_interaction",
            "Posted",
            "First seen",
            "Imported",
        }:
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
        name: st.column_config.LinkColumn(label, display_text="Open ↗")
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


def navigate(page: str, **state):
    st.session_state.update(state)
    st.session_state["next_page"] = page
    st.rerun()


def executive_overview():
    today = datetime.now(ZoneInfo(SETTINGS.timezone))
    with st.container(key="overview-head"):
        title, brief, report, search = st.columns([3.3, 1.15, 1, 1.2], vertical_alignment="center")
        title.html(
            f'<div class="ecia-kicker">Greece &nbsp; / &nbsp; {today:%a, %d %B %Y}</div>'
            "<h1>Overview</h1>"
        )
    if brief.button("Daily brief", icon=":material/today:", width="stretch"):
        navigate("Opportunities", opportunity_view="Daily brief")
    if search.button(
        "Search now",
        icon=":material/search:",
        type="primary",
        width="stretch",
        help="Full registry, with sources of eligible executive and strong senior matches first.",
    ):
        run = request("POST", "/search")
        st.success(f"Search {run['run_id']} requested. Results appear as each source finishes.")
    if report.button(
        "Report", icon=":material/description:", width="stretch", help="Generate executive report"
    ):
        st.success(f"Report generated for {request('POST', '/report')['date']}")
        left, right = st.columns(2)
        left.download_button("Download Markdown", get("/report/md"), "executive.md")
        right.download_button("Download HTML", get("/report/html"), "executive.html")
    search_summary()


def highlights(values):
    parts = "".join(
        f'<div class="ecia-stat"><span>{escape(label)}</span><b>{value:,}</b></div>'
        for label, value in values
    )
    st.html(f'<div class="ecia-highlights">{parts}</div>')


def open_opportunities(focus="all", *, days=RECENT_VACANCY_DAYS):
    navigate(
        "Opportunities",
        **{"vacancy-period": days, "opportunity_view": "All roles", "role_focus": focus},
    )


def match_preview(data):
    title, action = st.columns([3, 1], vertical_alignment="center")
    title.subheader("Today’s shortlist · Past 72 hours")
    if action.button("All opportunities", icon=":material/arrow_forward:", width="stretch"):
        open_opportunities()
    preview = data.get("preview", [])
    if not preview:
        st.info("No recent matches. Open Opportunities to explore a longer period.")
        return
    roles = []
    for job in preview:
        link = job["url"] or ""
        safe = website_host(link)
        tag = "a" if safe else "div"
        href = f' href="{escape(link)}" target="_blank" rel="noopener noreferrer"' if safe else ""
        company = job["company"]
        if company and company.count("(") > company.count(")"):
            company = company.rsplit("(", 1)[0].strip() or company
        subtitle = " · ".join(filter(None, (company, job["location"])))
        status = "Verified" if job["verified"] else "Listed"
        score = f" · {job['score']:g}/100" if job.get("score") is not None else ""
        if job.get("tier"):
            score += f" · {escape(level_label(job['tier']))}"
        if job.get("cv_evidence"):
            score += f" · CV · {escape(job['cv_evidence'])}"
        decision = job.get("action", "Investigate")
        style = {"Apply": "verified", "Investigate": "review"}.get(decision, "")
        badge = f'<span class="{style}">{escape(decision)}</span>'
        note = f"Check “{job['check']}”" if job.get("check") else job.get("reason", "")
        arrow = "<i>↗</i>" if safe else ""
        roles.append(
            f'<{tag} class="ecia-role"{href}><div><strong>{escape(job["position"])}</strong>'
            f"<small>{escape(subtitle)} · {status}{score}</small>"
            f'<small class="ecia-next">{escape(note)}</small></div>{badge}{arrow}</{tag}>'
        )
    st.html('<div class="ecia-list">' + "".join(roles) + "</div>")


def coverage_bars(data):
    publishers = data.get("vacancy_publisher_coverage", {})
    if "goals" not in publishers:
        st.caption("Restart the local API to load the new publisher goals.")
        return
    group = publishers["all"]
    greek = publishers["greece"]
    goals = publishers["goals"]

    def progress(key):
        goal = goals[key]
        if not publishers[key]["registered"]:
            return "No registered publishers"
        remaining = goal["remaining"]
        status = f"{remaining:,} more needed" if remaining else "Reached"
        return f"{goal['percent']}% goal · {status}"

    stats = [
        (
            "Search reliability today",
            group["completed"],
            group["enabled"],
            "enabled publishers completed",
        ),
        ("Global coverage", group["operational"], group["registered"], progress("all")),
        ("Greek coverage", greek["operational"], greek["registered"], progress("greece")),
    ]
    bars = []
    for label, completed, total, detail in stats:
        count = f"{completed:,} / {total:,}"
        percent = f"{100 * completed / total:.1f}% · " if total else ""
        bars.append(
            f'<div class="ecia-track">{label}<b>{count}</b>'
            f'<meter aria-label="{label}" min="0" max="{max(total, 1)}" value="{min(completed, total)}"></meter>'
            f"<small>{percent}{detail}</small></div>"
        )
    st.html('<div class="ecia-bars">' + "".join(bars) + "</div>")
    with st.expander("Publisher activity and targets"):
        if week := data.get("weekly_publishers"):
            highlights(
                [
                    ("Publishers with new matches · 7 days", week["publishers"]),
                    ("New Strong · 7 days", week["strong"]),
                    ("New Priority · 7 days", week["priority"]),
                    ("Outside automatic search", group["outside_daily_search"]),
                ]
            )
            st.caption(
                "Each Greek vacancy counts once under the publisher that first supplied it. "
                "Seven calendar days including today. These discoveries can include roles that have since closed."
            )
            st.caption(
                f"Onboarding · 7 days · {week['website_checks']:,} publishers checked for website evidence · "
                f"{week['activated']:,} activated · {week['activated_operational']:,} of those operational now."
            )
        st.caption(
            f"{group['enabled'] - group['completed']:,} enabled publishers without a completed search today · "
            f"{group['outside_daily_search']:,} outside automatic search ({greek['outside_daily_search']:,} Greek) · "
            f"{group['indexed_operational']:,} operational indexed routes."
        )
        st.caption(
            f"Even if every enabled route succeeds, reaching the goals requires at least "
            f"{goals['all']['minimum_new']:,} currently disabled publishers globally and "
            f"{goals['greece']['minimum_new']:,} in Greece. Greek publishers contribute to both totals."
        )
        if needed := goals["greece"].get("registrations_needed"):
            st.caption(
                f"Greece needs {goals['greece']['remaining']:,} more successful publishers in the current "
                f"registry. New registrations also increase the total. If existing results stay the same, "
                f"at least {needed:,} new registrations must all succeed to reach the goal."
            )


def open_onboarding(view: str):
    navigate(
        "Settings", settings_view="Advanced", advanced_tool="Source onboarding", onboarding_view=view
    )


def run_issues(run: dict):
    run_id = run["id"]
    if not st.toggle(
        f"Search #{run_id} · {run['failed_or_partial']:,} failed or partial at the time",
        key=f"run-issues-{run_id}",
    ):
        return
    rows = get(f"/runs/{run_id}/issues")
    table(
        [
            {
                "Source": row["source"],
                "Market tag": row["market"],
                "Outcome": row["outcome"].replace("_", " "),
                "Operational now": row.get("operational_now"),
                "Details": row["details"],
                "HTTP status": row["http_status"],
            }
            for row in rows
        ],
        key=f"run-issue-table-{run_id}",
    )
    retryable = {row["source_id"]: row["source"] for row in rows if row["can_retry"]}
    if retryable:
        source_id = st.selectbox(
            "Source with a temporary failure",
            list(retryable),
            format_func=retryable.__getitem__,
            key=f"retry-source-{run_id}",
        )
        if st.button("Retry selected source", key=f"retry-{run_id}"):
            result = request("POST", "/runs", json={"source_id": source_id})
            st.success(f"Retry queued as search #{result['run_id']}.")


def linkedin_import_counts(result):
    counts = [f"{result['new']} new matches", f"{result['repeated']} duplicates"]
    if result.get("older"):
        counts.append(f"{result['older']} older")
    if result.get("closed"):
        counts.append(f"{result['closed']} closed")
    return " · ".join(counts)


def linkedin_summary(runs):
    row = next((row for row in runs if row.get("linkedin")), None)
    if not row:
        return
    result = row["linkedin"]
    if result["status"] == "failed":
        st.warning(
            f"Search #{row['id']} could not import LinkedIn alerts. Check the Yahoo connection, "
            "LinkedIn Jobs folder and app password file. The next search will retry."
        )
        return
    st.caption(
        f"LinkedIn · Search #{row['id']} · {result['messages']} emails · {result['parsed']} job cards · "
        f"{linkedin_import_counts(result)} · "
        f"{result['recent']} recent leads · {result['cv_checked']} checked against your CV"
    )
    if result["skipped"] or result["empty_files"] or result["pending"]:
        st.caption(
            f"{result['skipped']} unreadable or oversized emails · {result['empty_files']} without job cards · "
            f"{result['pending']} waiting for the next search"
        )


@st.fragment(run_every=REFRESH_SECONDS)
def search_summary():
    runs = get("/runs", params={"compact": True})
    paused = [row["id"] for row in runs if row["status"] == "paused"]
    if paused:
        numbers = ", ".join(f"#{number}" for number in sorted(paused))
        st.info(f"Paused searches · {numbers}. Completed source checks are saved.")
        if st.button("Resume paused searches", icon=":material/play_arrow:"):
            request("POST", "/runs/resume", json=paused)
            st.rerun()
    last_search = next(
        (
            row
            for row in runs
            if row.get("full_registry")
            and not any(row.get(scope) for scope in ("source_id", "sector", "due_only", "retry_run"))
        ),
        None,
    )
    data = get(
        "/overview",
        params={
            "view": st.session_state.get("focus-view") or "picks",
            "page": st.session_state.get("focus-page", 0),
        },
    )
    recent = [row for row in (last_search, runs[0] if runs and runs[0] != last_search else None) if row]
    for row in recent:
        if row["status"] in ("queued", "running"):
            st.info(f"Search #{row['id']} {row['status']} · {row['completed']:,} sources completed")
    mail: dict = next((row["linkedin"] for row in runs if row.get("linkedin")), {})
    if mail.get("status") == "failed":
        linkedin_summary(runs)
    if focus := data.get("shortlist"):
        st.session_state["shortlist-snapshot"] = focus
        st.fragment(render_shortlist)(
            get, request, review_opportunity, open_opportunities, SETTINGS.timezone
        )
    else:
        highlights(
            [
                ("Matches · 72 hours", data["new_vacancies"]),
                ("Verified · 72 hours", data["verified_active"]),
                (
                    "Strong or priority · 72 hours",
                    data["priority"] + data.get("opportunity_levels", {}).get("strong", 0),
                ),
                ("Matches · 7 days", data.get("weekly_matches", 0)),
            ]
        )
        match_preview(data)
    with st.container(horizontal=True):
        if st.button("Employer leads", icon=":material/business:", type="tertiary"):
            navigate("Settings", settings_view="Advanced", advanced_tool="Publisher discovery")
        if st.button("Hiring radar", icon=":material/radar:", type="tertiary"):
            navigate("Opportunities", opportunity_view="Hiring radar")
        if SETTINGS.environment == "local" and st.button(
            "AI discovery", icon=":material/explore:", type="tertiary"
        ):
            navigate("Opportunities", opportunity_view="AI discovery")
        if related := data.get("recent_related"):
            if st.button(
                f"Related roles · Past 3 days ({related})",
                icon=":material/work_outline:",
                type="tertiary",
            ):
                open_opportunities("related")
        if scientific := data.get("recent_scientific"):
            if st.button(
                f"Scientific & research · Past 3 days ({scientific})",
                icon=":material/science:",
                type="tertiary",
            ):
                open_opportunities("scientific")
        if count := data.get("undated_matches"):
            if st.button(
                f"Review undated matches ({count})", icon=":material/event_busy:", type="tertiary"
            ):
                navigate("Opportunities", opportunity_view="Undated")
    heading, expansion, performance, recruiters = st.columns(
        [2.5, 1.35, 1.4, 1], vertical_alignment="center"
    )
    heading.subheader("Publisher coverage")
    if expansion.button("Publisher expansion", icon=":material/add_business:", width="stretch"):
        navigate("Settings", settings_view="Advanced", advanced_tool="Publisher expansion")
    if performance.button("Source performance", icon=":material/leaderboard:", width="stretch"):
        navigate("Settings", settings_view="Advanced", advanced_tool="Source performance")
    if recruiters.button("Recruiters", icon=":material/groups:", width="stretch"):
        navigate("Recruiters")
    coverage_bars(data)
    with st.expander("Search history and coverage details"):
        if mail.get("status") != "failed":
            linkedin_summary(runs)
        if not runs:
            st.caption("Use Search now to start your first full search.")
        for row in recent:
            if row["failed_or_partial"]:
                run_issues(row)
            if row == last_search:
                st.caption(
                    f"Latest full search #{row['id']} · {row['status'].capitalize()} · "
                    f"{row['completed']:,} completed · {row['failed_or_partial']:,} failed or partial · "
                    f"{row['not_searched']:,} outside vacancy collection for this run."
                )
            elif row.get("mode") == "site_review":
                st.caption(
                    f"Website review #{row['id']} · {row['status']} · {row.get('sites_checked', 0)} of {row['sources']} pages readable. See Publisher expansion for evidence."
                )
            elif row.get("mode") == "linkedin":
                st.caption(f"Yahoo folder check #{row['id']} · {row['status'].capitalize()}")
            elif row.get("mode") == "executive_publishers":
                st.caption(
                    f"Executive publisher search #{row['id']} · {row['status'].capitalize()} · "
                    f"{row['completed']} of {row['sources']} completed · {row['performance_days']}-day history"
                )
            elif row.get("mode") == "recruiter_onboarding":
                st.caption(
                    f"Latest recruiter check #{row['id']} · {row['status'].capitalize()} · "
                    f"{row['completed']:,} collections completed"
                )
            else:
                label = "recruiter" if row.get("mode") == "recruiter_search" else "targeted"
                st.caption(
                    f"Latest {label} search #{row['id']} · {row['status'].capitalize()} · "
                    f"{row['completed']:,} of {row['sources']:,} selected sources completed · "
                    f"{row['failed_or_partial']:,} failed or partial."
                )
            if onboarding := row.get("onboarding"):
                checks = []
                if checked := onboarding["homepages_checked"]:
                    checks.append(f"{checked:,} approved homepages checked for careers links")
                if feeds := onboarding["feeds_checked"]:
                    checks.append(f"{onboarding['feeds_validated']:,} of {feeds:,} feeds validated")
                if checks:
                    st.caption("Source onboarding · " + " · ".join(checks))
        st.caption("Today's completion totals include full and targeted searches.")
        st.caption(
            f"All sources · {data['successful_enabled']:,} of {data['enabled']:,} configured sources completed today · "
            f"{data['discovered']:,} registered · "
            f"{data['discovered'] - data['enabled']:,} outside the configured search"
        )
        if publishers := data.get("vacancy_publisher_coverage"):
            st.caption(
                "Reliability counts each enabled publisher once after a successful search today. "
                "Coverage counts publishers whose latest live collection succeeded, even if it ran before today."
            )
            for key, label in (("all", "All publishers"), ("greece", "Greek market publishers")):
                stats = publishers[key]
                st.caption(
                    f"{label} · {stats['completed']:,} of {stats['enabled']:,} enabled completed today · {stats['outside_daily_search']:,} outside daily search"
                )
                if failures := stats.get("failed_after_success"):
                    st.caption(
                        f"{failures:,} completed earlier today but failed or returned partial results later."
                    )
            st.caption(
                f"Tracked separately · {publishers['directories']:,} directories · "
                f"{publishers['ats_vendors']:,} ATS vendors · {publishers['shared_entries']:,} shared routes"
            )
            if goals := publishers.get("milestones"):
                st.markdown("**Global coverage milestones**")
                st.dataframe(
                    [
                        {
                            "Goal": f"{g['percent']}%",
                            "Operational needed": g["target"],
                            "Gap": g["remaining"],
                            "Minimum new routes": g["minimum_new"],
                        }
                        for g in goals
                    ],
                    hide_index=True,
                    width="stretch",
                )
            if backlog := publishers.get("outside_by_status"):
                st.markdown("**Why publishers are outside automatic search**")
                st.caption(
                    " · ".join(
                        f"{count:,} {PUBLISHER_GAPS.get(status, status.replace('_', ' '))}"
                        for status, count in sorted(
                            backlog.items(), key=lambda pair: (-pair[1], pair[0])
                        )
                    )
                )
            gaps, pending = st.columns(2)
            if gaps.button("Review publisher onboarding gaps"):
                open_onboarding(PENDING_PUBLISHERS)
            if pending.button("Review pending recruiters"):
                open_onboarding(PENDING_RECRUITERS)
    with st.expander("Verification, CV evidence and activity"):
        cost = data["ai_cost_recorded_eur"]
        st.caption(
            f"{data.get('weekly_verified', 0):,} verified matches in 7 days · "
            f"{data.get('preview_cv_work', 0):,} matches with work skills in the selected CV over {data.get('preview_days', 3)} days"
        )
        st.caption(
            f"Today · {data['new_directory_records']:,} new directory records · "
            f"{data['intelligence_signals']:,} recruitment signals · {data['ai_calls']:,} AI requests · "
            + (f"€{cost:.2f} recorded" if cost is not None else "AI cost unavailable")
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


def posting_period(container, key):
    return container.selectbox(
        "Posted in the past",
        (RECENT_VACANCY_DAYS, 7, 30),
        key=key,
        format_func=lambda days: f"{days} days",
    )


def show_weekly_vacancies():
    st.session_state["vacancy-period"] = 7


def explain_score(record):
    if cv := record.get("cv_comparison"):
        st.subheader(f"CV evidence · {cv['label']}")
        if cv["status"] != "read":
            st.caption("The selected CV could not be checked. Review the document in Settings.")
        elif not any(cv[key] for key in ("work", "related", "projects", "mentions")):
            st.caption(
                "No matching skill phrases found. Check the original duties for equivalent experience."
            )
        for key, label in (
            ("work", "Employment"),
            ("related", "Related work"),
            ("projects", "Independent projects"),
            ("mentions", "Other CV terms"),
        ):
            if cv[key]:
                st.text(f"{label} · " + ", ".join(cv[key]))
        st.caption("Skill overlap alone cannot establish years of experience or credentials.")
    for fields in (
        (("industry", "Industry"), ("seniority", "Seniority"), ("verification", "Listing")),
        (
            ("location", "Location"),
            ("working_arrangement", "Work arrangement"),
            ("employment_type", "Contract"),
        ),
    ):
        st.text(
            " · ".join(
                f"{label} — {str(record.get(key) or 'Unknown').replace('_', ' ')}"
                for key, label in fields
            )
        )
    if assessment := record.get("assessment"):
        st.subheader(f"Next step · {assessment['action']}")
        st.write(assessment["reason"])
        if not record.get("cv_comparison") or record["cv_comparison"]["status"] != "read":
            st.text(assessment["experience"])
        st.text(f"Progression · {assessment['progression']}")
        gaps = record.get("gaps") or []
        if gaps:
            st.warning("These mandatory qualifications need evidence.")
            for gap in gaps:
                st.text(gap)
        if checks := assessment["checks"]:
            st.caption("Qualification and experience wording to check against your CV")
            for phrase in checks:
                st.text(phrase)
        elif not gaps:
            st.caption(
                "No specific qualification gap detected. Check all requirements in the original ad."
            )
        if record.get("preferred"):
            st.caption("Preferred qualifications")
            for item in record["preferred"]:
                st.text(item)
    scoring = record.get("scoring") or {}
    weights = scoring.get("weights", {})
    scores = scoring.get("scores", {})
    if not weights or not scores or record.get("score") is None:
        return
    score = record["score"]
    threshold = scoring["priority_threshold"]
    tier = level_label(record["tier"])
    st.subheader(f"{tier} · {score:g} / 100")
    if score < threshold:
        st.caption(f"{threshold - score:g} points below the priority threshold of {threshold:g}.")
    elif record["eligibility_gate"] != "eligible" or not scoring.get("profile_relevant"):
        st.caption("Priority also requires profile relevance and a cleared eligibility check.")
    with st.expander("How this score was calculated"):
        st.caption(
            f"Seniority · {record['seniority'].capitalize()}   |   "
            f"Eligibility · {record['eligibility_gate'].replace('_', ' ')}"
        )
        components = []
        for key, weight in weights.items():
            value = scores.get(key)
            if value is None:
                continue
            points = value * weight / 100
            components.append(
                {
                    "Factor": key.capitalize(),
                    "Points": round(points, 2),
                    "Maximum": weight,
                    "Score": f"{value:g} / 100",
                }
            )
        st.dataframe(components, hide_index=True, width="stretch")
        for key, label in (
            ("experience", "Professional skills"),
            ("related_experience", "Related work experience"),
            ("independent_projects", "Independent projects"),
        ):
            if matches := scoring.get(key):
                st.text(f"{label} · " + ", ".join(matches))
        if not scoring.get("experience"):
            st.caption("No direct professional skill phrase was found in the available text.")
        if scoring.get("related_experience"):
            st.caption("Related experience contributes to work history only.")
        equivalents = scoring.get("equivalent_skills", {})
        duties = scoring.get("leadership_duties", {})
        if equivalents or duties:
            st.markdown("**Supporting wording from the vacancy**")
            st.caption("Case, accents and punctuation are normalised for comparison.")
            for label, phrase in equivalents.items():
                st.text(f"Professional skill · {label} · {phrase}")
            for label, phrase in duties.items():
                st.text(f"Transferable duty · {label} · {phrase}")
            st.caption("Check degrees, licences and required years of experience separately.")
    description = record.get("description") or ""
    if not description.strip():
        st.caption("Only the title is available for skill matching. Check the original listing.")
    elif description.rstrip().endswith(("...", "…")):
        st.caption("The description appears truncated. Check the original listing for requirements.")


@st.dialog("Review opportunity", width="large")
def review_opportunity(job_id):
    record = get(f"/vacancies/{job_id}")
    st.html(
        f'<div class="focus-detail"><strong>{escape(record["position"])}</strong>'
        f"<small>{escape(record['company'] or '')} · {escape(record['location'] or '')}</small></div>"
    )
    url = record.get("job_description_url") or ""
    if website_host(url):
        st.link_button("Open original listing", url, icon=":material/open_in_new:")
    if SETTINGS.environment == "local":
        feedback_controls(request, job_id, record.get("preference"), "shortlist")
    explain_score(record)
    if record.get("description"):
        with st.expander("Saved job description"):
            st.text(record["description"])


def close_linkedin_button(vacancy_id):
    if st.button(
        "Mark as closed",
        key=f"close-linkedin-{vacancy_id}",
        help="Hide this LinkedIn job from ECIA, including repeat alerts. Nothing is sent to LinkedIn.",
    ):
        request("POST", f"/mail/linkedin/{vacancy_id}/close")
        st.rerun()


def local_date(value):
    if not value:
        return None
    return (
        datetime.fromisoformat(value)
        .replace(tzinfo=ZoneInfo("UTC"))
        .astimezone(ZoneInfo(SETTINGS.timezone))
        .date()
    )


def vacancy_explorer(sector=None, *, undated=False):
    from app.reporting import export_table

    params: dict = {}
    sector_page = sector is not None
    all_roles = not sector_page and not undated
    if undated:
        params.update(undated=True, days=UNDATED_WINDOW_DAYS)
        st.caption(
            f"Openings without a posting date appear for {UNDATED_WINDOW_DAYS * 24} hours from first discovery. "
            "Finding the same opening again does not restart the clock."
        )
    elif all_roles:
        params["include_linkedin"] = True
        st.caption(
            "LinkedIn leads use a 72-hour window starting with the alert or first import, whichever came first. "
            "The CV comparison uses the title. Check availability and duties on LinkedIn."
        )
    else:
        st.caption("Active Greece-based vacancies that match your profile.")
    filters = st.columns([2, 1, 1] if sector_page or undated else [2, 1, 1, 1])
    params["query"] = filters[0].text_input("Company or position")
    if sector is None:
        sectors = {
            "All sectors": None,
            "Maritime": "maritime",
            "Aerospace and defence": "aerospace",
            "Energy and environment": "energy",
            "Technology": "technology",
        }
        sector = sectors[filters[1].selectbox("Sector", list(sectors))]
    if sector:
        params["sector"] = sector
    if not undated:
        params["days"] = posting_period(
            filters[-2], f"sector-period-{sector}" if sector_page else "vacancy-period"
        )
    focus = filters[-1].selectbox(
        "Role focus",
        list(ROLE_SCOPES),
        format_func=ROLE_SCOPES.__getitem__,
        key="role_focus" if not sector_page and not undated else f"role-focus-{sector}-{undated}",
        help=(
            "Related roles have relevant technical or leadership duties. Scientific & research "
            "matches a field or method to work history or independent projects. "
            "All groups use the same scoring and qualification checks."
        ),
    )
    if focus != "all":
        params["role_scope"] = focus
    thresholds = load_yaml(CONFIG / "scoring.yaml")["thresholds"]
    st.caption(
        f"Priority {thresholds['priority']}+ · Strong {thresholds['strong']} to under {thresholds['priority']} · "
        f"Exploratory {thresholds['exploratory']} to under {thresholds['strong']}."
    )
    with st.expander("Level, score and verification"):
        level = st.selectbox(
            "Opportunity level",
            ["all", "priority", "strong", "exploratory", "lower", "review"],
            format_func=level_label,
        )
        if level != "all":
            params["tier"] = level
        left, middle, right = st.columns([2, 2, 1])
        params["minimum"] = left.slider("Minimum match score", 0, 100, 0)
        statuses = ["All", "verified_active", "employer_listed", "recruiter_listed"]
        if all_roles and not sector:
            statuses.append("indexed_only")
        status = middle.selectbox(
            "Verification",
            statuses,
            format_func=lambda value: (
                "LinkedIn leads" if value == "indexed_only" else value.replace("_", " ").capitalize()
            ),
        )
        page = right.number_input("Result page", min_value=1, value=1, step=1)
    if status != "All":
        params["verification"] = status
    params["offset"] = (page - 1) * 500
    rows = get("/vacancies", params=params)
    if rows and "cv_evidence" in rows[0]:
        supported = sum(row["cv_evidence"] == "Work experience" for row in rows)
        if 0 < supported < len(rows) and st.toggle(
            f"Work skills found in CV only ({supported} of {len(rows)} on this page)"
        ):
            rows = [row for row in rows if row["cv_evidence"] == "Work experience"]
    actions = [row.get("action") for row in rows]
    if len(set(actions)) > 1:
        options = [name for name in ("Apply", "Investigate", "Skip") if name in actions]
        decision = st.segmented_control(
            "Next step on this page",
            ["All", *options],
            format_func=lambda value: (
                f"{value} ({len(actions) if value == 'All' else actions.count(value)})"
            ),
            default="All",
            key=f"actions-{sector}-{params['days']}-{undated}-{focus}-{level}",
        )
        if decision in options:
            rows = [row for row in rows if row["action"] == decision]
    if undated and not rows:
        st.info("No new undated openings match this view.")
        return
    if not rows and not sector_page and params["days"] == RECENT_VACANCY_DAYS and page == 1:
        week = get("/vacancies", params={**params, "days": 7})
        if week:
            st.info("No matching vacancies were posted in the past 72 hours.")
            count = f"{len(week)}" if len(week) < 500 else "500+"
            st.button(
                f"Show seven-day results ({count})", on_click=show_weekly_vacancies, type="primary"
            )
            return
    if rows and "local_fit" in rows[0] and any(row.get("lead_source") != "LinkedIn" for row in rows):
        assessed = sum(bool(row["local_fit"]) for row in rows)
        st.caption(
            f"Local advisory review covers {assessed} of {len(rows)} results. Select a vacancy to compare duties, CV evidence and requirements."
        )
        if assessed:
            fit = st.selectbox(
                "CV fit on this page",
                [
                    "All",
                    "Direct or transferable",
                    "Direct",
                    "Transferable",
                    "Weak",
                    "Unclear",
                    "Unreviewed",
                ],
            )
            if fit != "All":
                allowed = (
                    {"direct", "transferable"} if fit == "Direct or transferable" else {fit.lower()}
                )
                rows = [row for row in rows if (row["local_fit"] or "unreviewed") in allowed]
                if not rows:
                    st.info("No vacancies on this page match that CV fit.")
                    return
    if (
        not rows
        and sector
        and not params["query"]
        and not params["minimum"]
        and "tier" not in params
        and "role_scope" not in params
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
            st.info("No enabled vacancy sources. See Settings → Advanced → Source coverage.")
        elif not operational:
            st.info(
                "No completed collections for this sector yet. See Settings → Advanced → Source coverage."
            )
        else:
            st.info(
                f"{operational} operational sources. The current sector results contain zero eligible vacancies."
            )
    else:
        if count := sum(row.get("lead_source") == "LinkedIn" for row in rows):
            st.caption(f"LinkedIn email leads on this page · {count} · Imported shows first discovery.")
        table(rows, compact=True)
    if rows:
        st.download_button(
            f"Download these {len(rows)} results as CSV",
            export_table(rows, "csv"),
            file_name="vacancy-matches.csv",
            mime="text/csv",
            icon=":material/download:",
            type="tertiary",
            on_click="ignore",
        )
        choices = {row["id"]: f"{row['company']} · {row['position']}" for row in rows}
        selected = st.selectbox(
            "Vacancy evidence", list(choices), format_func=lambda item: choices[item], index=None
        )
        if selected:
            record = get(f"/vacancies/{selected}")
            if SETTINGS.environment == "local":
                feedback_controls(request, selected, record.get("preference"), "vacancy")
            if record.get("employer_id"):
                watch_button(request, record["employer_id"], record["watched"], f"job-{selected}")
            if len(record.get("publications", [])) > 1:
                with st.expander("Compare publication history"):
                    st.caption(
                        "Related listings retain their own evidence. An email lead cannot verify a vacancy."
                    )
                    st.html(publication_html(record["publications"], SETTINGS.timezone))
            if record["profile_match_reason"]:
                label = {
                    "related": "Related role",
                    "scientific": ROLE_SCOPES["scientific"],
                }.get(record.get("role_scope"), "Core role")
                st.caption(f"{label} · {record['profile_match_reason']}")
            explain_score(record)
            st.link_button("Open job description", record["job_description_url"])
            if any(row["id"] == selected and row.get("lead_source") == "LinkedIn" for row in rows):
                close_linkedin_button(selected)
            if record["application_url"]:
                st.link_button("Open application", record["application_url"])
            if record.get("gaps") and not record.get("assessment"):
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
            from app.operations import STATUSES

            with st.form("vacancy-application"):
                state = st.selectbox("Application status", STATUSES)
                notes = st.text_area("Private notes", max_chars=4000)
                if st.form_submit_button("Save application status"):
                    request("PUT", f"/applications/{selected}", json={"status": state, "notes": notes})
                    st.success("Application history updated.")
    if not undated and not sector_page and params["days"] == RECENT_VACANCY_DAYS:
        with st.expander("Export all matches from the past 72 hours"):
            downloads("vacancies")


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
    find, state = st.columns(2)
    term = find.text_input("Find a source").casefold()
    filter_type = state.selectbox(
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


def recruiter_state(row):
    if row["shared_source"]:
        return "Shared"
    if row["enabled"]:
        failure = row.get("last_failure_utc")
        if row["status"] in {"daily_partial", "access_restricted"} or (
            failure and (not row["last_success_utc"] or failure > row["last_success_utc"])
        ):
            return "Check failed or partial"
        return "Operational" if row["last_success_utc"] else "Awaiting success"
    if row.get("route_review", {}).get("permission_required"):
        return "Needs permission"
    if row["pending_recruiter"]:
        return "Needs review"
    if row["status"] == "no_public_listings":
        return "No public listings"
    return "Manual"


@st.fragment(run_every=REFRESH_SECONDS)
def recruiter_progress(run_id):
    run = next((row for row in get("/runs") if row["id"] == run_id), None)
    if not run or run["status"] not in ("queued", "running"):
        st.session_state.pop("recruiter_run", None)
        if run:
            st.session_state["recruiter_result"] = run
        st.rerun()
    done = run["completed"] + run["failed_or_partial"]
    st.progress(
        min(1.0, done / max(1, run["sources"])),
        text=f"Search #{run_id} · {run['status'].capitalize()} · {done} of {run['sources']} checked",
    )


def recruiter_directory(rows, names):
    scope, search = st.columns([2, 1], vertical_alignment="bottom")
    market = SOURCE_MARKETS[scope.radio("Recruiter market", list(SOURCE_MARKETS), horizontal=True)]
    rows = sorted(
        (
            row
            for row in rows
            if row["recruiter"]
            and row["status"] != "excluded"
            and (market == "all" or (market == "greece") == (row["market"] == "GR"))
        ),
        key=lambda row: (row["market"] != "GR", row["name"].casefold()),
    )
    if search.button("Search this market", icon=":material/search:", type="primary", width="stretch"):
        result = request("POST", "/onboarding/recruiters/search", params={"market": market})
        if result["run_id"] is None:
            st.info("No active recruiter sources in this market.")
        else:
            st.session_state["recruiter_run"] = result["run_id"]
    if run_id := st.session_state.get("recruiter_run"):
        recruiter_progress(run_id)
    if run := st.session_state.pop("recruiter_result", None):
        st.info(
            f"Search #{run['id']} · {run['status'].capitalize()} · "
            f"{run['completed']} successful · {run['failed_or_partial']} failed or partial"
        )
    counts = [recruiter_state(row) for row in rows]
    highlights(
        [
            ("Configured", sum(row["enabled"] for row in rows)),
            ("Shared feeds", counts.count("Shared")),
            ("Manual", counts.count("Manual")),
            ("Pending access", counts.count("Needs review") + counts.count("Needs permission")),
        ]
    )
    st.caption(
        f"{len(rows)} entries · {counts.count('Operational')} operational. Search runs all approved active "
        "feeds in this market. Only Greece-based jobs qualify."
    )
    find, status = st.columns([2, 1])
    term = find.text_input("Find a recruiter", placeholder="Recruiter name").strip().casefold()
    state = status.selectbox("Collection status", ["All", *sorted(set(counts))])
    rows = [
        row
        for row in rows
        if term in row["name"].casefold() and (state == "All" or state == recruiter_state(row))
    ]
    if not rows:
        st.info("No recruiters match these filters.")
        return
    matches = get("/onboarding/matches")
    records = []
    for row in rows:
        url = row["public_board"] or row["candidate_careers_url"] or row["website_url"]
        when = row["last_success_utc"]
        records.append(
            {
                "Recruiter": row["name"],
                "Market": "Greece" if row["market"] == "GR" else "International / untagged",
                "Status": recruiter_state(row),
                "Matches · 72h": sum(row["id"] in job["source_ids"] for job in matches)
                if row["enabled"]
                else None,
                "Page": url if url and website_host(url) else None,
                "Last success": local_time(when, SETTINGS.timezone) if when else None,
                "Shared with": names.get(row["shared_source"]),
            }
        )
    st.caption("Select a row for matches, access notes and available job alert links.")
    selection = st.dataframe(
        records,
        hide_index=True,
        width="stretch",
        on_select="rerun",
        selection_mode="single-row",
        column_config={"Page": st.column_config.LinkColumn("Page", display_text="Open ↗")},
        key=f"directory-{market}-{state}-{term}",
    )
    if selection.selection.rows and selection.selection.rows[0] < len(rows):
        source_details(rows[selection.selection.rows[0]], names)


def advertiser_queue(rows, names):
    if rows and "advertiser" not in rows[0]:
        st.info("Restart the local API to load the advertiser review queue.")
        return
    ready = sum(bool(row.get("advertiser_ready")) for row in rows)
    if ready and st.button(f"Validate {ready} individually approved accounts"):
        run = request("POST", "/onboarding/advertisers/validate")
        if run["run_id"]:
            st.success(f"Search #{run['run_id']} will check {run['selected']} approved accounts.")
        else:
            st.info("No more approved accounts are due for a check.")
    approved_accounts_view(rows, names, SETTINGS.timezone)
    if st.button(
        "Refresh from job boards",
        help="Search enabled Jobfind, CareerNet and Marine CareerNet boards. Account checks stay separate.",
    ):
        result = request("POST", "/onboarding/advertisers/check")
        if result["run_id"] is None:
            st.info("No directory boards are enabled.")
        else:
            st.success(f"Search #{result['run_id']} covers {result['selected']} job boards.")
    pending = [row for row in rows if row.get("advertiser")]
    if not pending:
        st.info("No advertiser accounts awaiting approval.")
        return
    labels = {
        "observed": "Seen on latest check",
        "not_seen": "Earlier evidence only",
        "conflict": "Check identity",
    }

    def evidence(lead):
        return labels.get(lead["observation"].get("state"), "Saved evidence")

    a, b, c = st.columns(3)
    a.metric("Awaiting approval", len(pending))
    b.metric("Maritime", sum(row["advertiser"]["sector"] == "maritime" for row in pending))
    c.metric("Possible overlaps", sum(bool(row["advertiser"]["possible_overlap"]) for row in pending))
    st.caption(
        "These accounts were found in public directories. An absent account may reappear. "
        "Only an individually approved account can be tested on the next full search."
    )
    a, b, c = st.columns(3)
    term = a.text_input("Find an advertiser", key="advertiser-name").casefold().strip()
    sectors = sorted({row["advertiser"]["sector"] for row in pending})
    sector = b.selectbox(
        "Sector", ["all", *sectors], format_func=str.capitalize, key="advertiser-sector"
    )
    boards = sorted({row["advertiser"]["board"] for row in pending})
    board = c.selectbox(
        "Directory", ["all", *boards], format_func=lambda k: "All" if k == "all" else names.get(k, k)
    )
    sort = st.selectbox(
        "Review order", ["Most profile matches", "Maritime first", "Most vacancies", "Recently seen"]
    )
    overlap = st.checkbox("Only show possible overlaps")
    choices = []
    for row in pending:
        lead = row["advertiser"]
        if (
            (sector == "all" or sector == lead["sector"])
            and (board == "all" or board == lead["board"])
            and (not overlap or lead["possible_overlap"])
            and term in f"{row['name']} {lead['employer']}".casefold()
        ):
            choices.append(row)
    if not choices:
        st.info("No advertisers match these filters.")
        return
    choices.sort(
        key=lambda r: (
            r["advertiser"]["sector"] != "maritime" if sort == "Maritime first" else False,
            r["advertiser"]["observation"].get("state") != "observed"
            if sort == "Recently seen"
            else False,
            -r["advertiser"].get("vacancies", 0) if sort == "Most vacancies" else 0,
            -r["advertiser"].get("matches", 0),
            -r["advertiser"].get("vacancies", 0),
            r["advertiser"]["observation"].get("state") != "observed",
            r["advertiser"]["employer"].casefold(),
        )
    )
    records = []
    for row in choices:
        lead = row["advertiser"]
        records.append(
            {
                "Advertiser": lead["employer"],
                "Matches": lead.get("matches", 0),
                "Vacancies": lead.get("vacancies", 0),
                "Sector": lead["sector"].capitalize(),
                "Directory": names.get(lead["board"], lead["board"]),
                "Evidence": evidence(lead),
                "Compare with": names.get(lead["possible_overlap"]),
            }
        )
    st.caption(
        f"{len(records)} accounts · Select rows to compare. Counts use past Greek vacancies "
        "under the same employer name across public publishers. Each account needs its own confirmation."
    )
    # Reset a row selection when the queue changes, including after an approval.
    queue_key = sha256(",".join(r["id"] for r in choices).encode()).hexdigest()[:16]
    selection = st.dataframe(
        records,
        hide_index=True,
        width="stretch",
        on_select="rerun",
        selection_mode="multi-row",
        key=f"advertisers-{queue_key}",
    )
    selected = [choices[i] for i in selection.selection.rows if 0 <= i < len(choices)]
    if not selected:
        return
    st.write(
        "ECIA will check the employer filter and listing total on each public search. "
        "For Jobfind it will also check the advertiser on each job page."
    )
    with st.form(f"approve-advertisers-{queue_key}"):
        confirmed = []
        for row in selected:
            lead = row["advertiser"]
            if advertiser_details(row, names, evidence) and st.checkbox(
                "I verified this advertiser, its URL and the public access terms.",
                key=f"confirm-{row['id']}-{lead['url']}",
            ):
                confirmed.append(
                    {
                        "source_id": row["id"],
                        "url": lead["url"],
                        "evidence_url": lead["listing"],
                        "confirmed": True,
                    }
                )
        if st.form_submit_button(
            "Approve this account for validation"
            if len(selected) == 1
            else "Approve individually checked accounts"
        ):
            if not confirmed:
                st.error("Confirm the review before approving this account.")
            else:
                if len(selected) == 1:
                    item = confirmed[0]
                    request("PUT", f"/onboarding/{item.pop('source_id')}/feed", json=item)
                else:
                    request("POST", "/onboarding/advertisers/approve", json=confirmed)
                st.session_state["approved_advertiser"] = len(confirmed)
                st.rerun()


def advertiser_details(row, names, evidence):
    lead = row["advertiser"]
    st.html(f"<h3>{escape(lead['employer'])}</h3>")
    observation = lead["observation"]
    seen = observation.get("last_seen_utc")
    last_seen = local_date(seen).strftime("%d %b %Y") if seen else lead["observed_on_utc"]
    st.caption(f"{evidence(lead)} · Last observed {last_seen}")
    if other := lead["possible_overlap"]:
        st.warning(f"Check existing coverage under {names.get(other, other)} before approving.")
    left, right = st.columns(2)
    left.link_button("Open directory", lead["listing"], key=f"directory-{row['id']}")
    right.link_button("Open advertiser account", lead["url"], key=f"account-{row['id']}")
    st.code(lead["search_url"], language=None)
    if observation.get("state") == "conflict":
        st.warning("The directory name or account changed. Resolve the identity before approval.")
        return False
    return True


def source_onboarding(directory=False):
    rows = get("/onboarding")
    names = {row["id"]: row["name"] for row in rows}
    if directory:
        if rows and "recruiter" not in rows[0]:
            st.info("Restart the local API to load the recruiter directory.")
            return
        recruiter_directory(rows, names)
        return
    publishers = [row for row in rows if row["vacancy_publisher"]]
    pending = [row for row in publishers if not row["enabled"]]
    view = st.radio(
        "View",
        (PENDING_RECRUITERS, PENDING_PUBLISHERS, PENDING_ADVERTISERS, "Matching jobs", "Full registry"),
        horizontal=True,
        key="onboarding_view",
    )
    if view == PENDING_ADVERTISERS:
        if approved := st.session_state.pop("approved_advertiser", None):
            st.success(
                f"Accounts approved · {approved}. Validate now or let the next full search check them."
            )
        advertiser_queue(rows, names)
        return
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
        greece.metric("Greece · Pending", greek)
        international.metric("International / untagged · Pending", len(rows) - greek)
    else:
        if view == PENDING_PUBLISHERS:
            rows = pending
        a, b, c = st.columns(3)
        a.metric("Publishers", len(publishers))
        b.metric("Configured", len(publishers) - len(pending))
        c.metric("Outside search", len(pending))
        if st.button("Search now", type="primary"):
            run = request("POST", "/search")
            st.success(f"Search {run['run_id']} requested.")
    left, middle, right = st.columns(3)
    term = left.text_input("Find a registry entry", key="registry-name").casefold()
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
    fields = (
        "name",
        "market",
        "status",
        "website_url",
        "candidate_careers_url",
        "next_action",
        "retry_utc",
    )
    table([{key: row.get(key) for key in fields} for row in rows], key="onboarding-table")
    choices = {row["id"]: row for row in rows}
    source_id = st.selectbox(
        "Review registry entry", list(choices), format_func=lambda key: choices[key]["name"], index=None
    )
    if not source_id:
        return
    source_details(choices[source_id], names)


def source_details(selected, names):
    source_id = selected["id"]
    st.html(f"<h3>{escape(selected['name'])}</h3>")
    st.caption(selected.get("collection_scope") or selected["next_action"])
    if review := selected.get("route_review"):
        st.caption(f"Access reviewed on {review['reviewed_on']}")
        if website_host(review["evidence"]):
            st.link_button("Review source", review["evidence"])
        if (alert := review.get("alert_url")) and website_host(alert):
            st.link_button("View alert options", alert)
            st.caption("To import an alert you already receive, use Settings → Job alerts.")
    if shared := selected["shared_source"]:
        st.caption(f"Showing jobs from the shared source · {names.get(shared, shared)}")
    st.subheader("Matching jobs from this source")
    related = list(onboarding_jobs(names, selected["shared_source"] or source_id))
    if related:
        table(related, key="onboarding-source-matches")
    else:
        st.info("No active Greece-based profile matches from this source in the past 72 hours.")
    details = get(f"/onboarding/{source_id}")
    if details["history"]:
        with st.expander("Check history"):
            table(details["history"], key="onboarding-history")
    if selected["enabled"]:
        return
    with st.expander("Review access and collection settings"):
        route_settings(selected)


def route_settings(selected):
    source_id = selected["id"]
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
        "Check Settings → Advanced → Source onboarding for configured searches."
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
        platform, period = st.columns([3, 1])
        source_id = platform.selectbox(
            "Recruitment platform", list(feeds), format_func=lambda key: feeds[key]["platform"]
        )
        days = posting_period(period, f"platform-period-{source_id}")
        st.link_button("Open the publisher's job board", feeds[source_id]["public_jobs_url"])
        st.caption("Active Greece-based vacancies that match your profile.")
        jobs = get("/vacancies", params={"source_id": source_id, "days": days})
        if jobs:
            table(jobs, key="platform-jobs")
        else:
            st.info(
                f"No matching Greece-based postings from this publisher were found in the past {days} days."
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


def collection_history():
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


LINKEDIN_SEARCHES = {
    "Fleet management": '"Fleet Technical Manager" OR "Technical Fleet Manager" OR "Technical Director"',
    "Ship management": '"Technical Superintendent" OR "Superintendent Engineer" OR "Marine Superintendent"',
    "Shipbuilding and refits": '"Newbuilding Manager" OR "Drydock" OR "Retrofit" OR "Naval Architect"',
    "Maritime safety": '"HSQE" OR "HSEQ" OR "Designated Person Ashore" OR "QHSE"',
    "Engineering leadership": '"Head of Engineering" OR "Engineering Director" OR "Technical Manager"',
    "Greek technical leadership": '"Τεχνικός Διευθυντής" OR "Τεχνική Διευθύντρια" OR "Υπεύθυνος Συντήρησης" OR "Διευθυντής Τεχνικών Έργων"',
    "Energy and environment": '"Energy Engineering Manager" OR "Environmental Manager" OR "Decarbonisation" OR "Sustainability Director"',
    "Aerospace and defence": '"Satellite" OR "Aerospace Programme Manager" OR "Defence Programme Director" OR "Space Systems Engineer"',
    "AI and robotics": '"Head of AI" OR "AI Product Manager" OR "Computer Vision" OR "Head of Robotics"',
}


def yahoo_import():
    from app.mail import YAHOO_ALERT_FOLDER, yahoo_alerts

    st.markdown(
        f"Create a **{YAHOO_ALERT_FOLDER}** folder in Yahoo Mail and move your LinkedIn job alerts there. "
        "Generate a [Yahoo app password](https://help.yahoo.com/kb/account/sln15241.html) for ECIA. "
        "Keep your main password private."
    )
    st.caption(
        "Yahoo app passwords can access your mailbox. ECIA reads only the latest 10 messages in this "
        "folder without changing their read status. ECIA does not save the password. "
        "Use Paste text if you prefer to share one alert."
    )
    with st.form("yahoo-alert-import", clear_on_submit=True):
        address = st.text_input("Yahoo email address", max_chars=254)
        password = st.text_input("Yahoo app password", type="password", max_chars=128)
        submit = st.form_submit_button("Import from Yahoo Mail", type="primary")
    if not submit:
        return []
    try:
        with st.spinner("Reading the LinkedIn Jobs folder…"):
            messages = yahoo_alerts(SETTINGS, address, password)
    except ValueError as exc:
        st.error(str(exc))
        return []
    if not messages:
        st.info("No messages under 3 MiB were found in LinkedIn Jobs.")
    return [("files", (f"alert-{n}.eml", raw)) for n, raw in enumerate(messages)]


@st.fragment(run_every=REFRESH_SECONDS)
def yahoo_progress(run_id):
    row = next((row for row in get("/runs") if row["id"] == run_id), None)
    if not row or row["status"] not in {"queued", "running"}:
        st.session_state.pop("yahoo_run", None)
        st.rerun()
    st.info(f"Yahoo check #{run_id} · {row['status']}")


def linkedin_alerts():
    from app.reporting import export_table

    local = SETTINGS.environment == "local" and API_URL == "http://127.0.0.1:8000"
    automatic = local and SETTINGS.linkedin_auto_import
    if automatic:
        st.subheader("LinkedIn alerts from Yahoo Mail")
        st.caption(
            "Each search checks the LinkedIn Jobs folder for new emails. Yahoo messages stay unchanged."
        )
        if st.button(
            "Check Yahoo now", icon=":material/sync:", disabled=bool(st.session_state.get("yahoo_run"))
        ):
            result = request("POST", "/mail/linkedin/sync")
            st.session_state["yahoo_run"] = result["run_id"]
            st.rerun()
        if run_id := st.session_state.get("yahoo_run"):
            yahoo_progress(run_id)
        else:
            linkedin_summary(get("/runs"))
    st.subheader("Search LinkedIn for jobs in Greece")
    focus, open_jobs = st.columns([2, 1], vertical_alignment="bottom")
    group = focus.selectbox("Search focus", list(LINKEDIN_SEARCHES))
    query = LINKEDIN_SEARCHES[group]
    url = "https://www.linkedin.com/jobs/search/?" + urlencode({"keywords": query, "location": "Greece"})
    open_jobs.link_button(
        "View jobs on LinkedIn", url, icon=":material/open_in_new:", type="primary", width="stretch"
    )
    st.caption(
        "View jobs on LinkedIn opens the search in your browser. Matching email alerts appear below."
    )
    with st.expander("Search terms and daily alert setup"):
        st.code(query, language=None, wrap_lines=True)
        st.write(
            "Check that the location is Greece, turn on job alerts and choose daily email. "
            "Filter alerts into LinkedIn Jobs in Yahoo Mail, or import a file or pasted text. "
            "ECIA never signs in or visits LinkedIn automatically."
        )
    st.subheader("Manual import" if automatic else "Import LinkedIn alerts")
    modes = ["Email files", "Paste text"]
    if local and not automatic:
        modes.append("Yahoo Mail")
    mode = st.radio("Alert format", modes, horizontal=True)
    if mode == "Yahoo Mail":
        files = yahoo_import()
    elif mode == "Email files":
        uploads = st.file_uploader(
            "Select up to 10 LinkedIn alerts, 3 MiB each",
            type=["eml", "txt"],
            accept_multiple_files=True,
        )
        files = [("files", (f.name, f.getvalue())) for f in uploads]
    else:
        body = st.text_area(
            "Paste the title, employer, location and direct job link for each role",
            placeholder="Technical Director\nExample Marine\nAthens, Greece\nhttps://www.linkedin.com/jobs/view/1234567890",
            height=135,
        )
        files = [("files", ("alert.txt", body.encode("utf-8")))] if body.strip() else []
    submit = bool(files) if mode == "Yahoo Mail" else st.button("Import and match", disabled=not files)
    if submit:
        result = request("POST", "/mail/linkedin", files=files)
        st.write(
            f"{linkedin_import_counts(result)} · "
            f"{result['outside_greece']} outside or unclear for Greece · "
            f"{result['outside_focus']} outside your role criteria"
        )
        if result["empty_files"]:
            st.warning(
                f"{result['empty_files']} alerts had no readable job cards. "
                "Try Paste text with each field on a separate line and a direct LinkedIn job link."
            )
    history = st.toggle("View older alerts instead", key="linkedin-history")
    rows = get("/mail/linkedin", params={"history": True} if history else {})
    if not rows:
        st.info(
            "No older alerts to show." if history else "No matching LinkedIn leads in the past 72 hours."
        )
        return
    st.subheader(f"{'Older alerts' if history else 'Recent LinkedIn leads'} · {len(rows)}")
    st.caption(
        "Older alerts are for reference only. They are excluded from All roles."
        if history
        else "Leads stay here for up to 72 hours from the earliest alert or first import. "
        "An older posting age in the alert shortens that window."
    )
    st.caption(
        "Alert and import dates are in Athens time. Neither confirms the original posting date "
        "or whether applications are still open."
    )
    display = [
        {
            "Position": row["position"],
            "Company": row["company"],
            "LinkedIn": row["linkedin_url"],
            "Location": row["location"],
            "Alert sent": local_date(row.get("alert_utc")),
            "Imported": local_date(row["imported_utc"]),
            "CV evidence": row["cv_evidence"],
            "Work skills in title": ", ".join(row["title_work_skills"]) or "Check duties",
        }
        for row in rows
    ]
    st.dataframe(
        display,
        hide_index=True,
        width="stretch",
        column_config={"LinkedIn": st.column_config.LinkColumn("LinkedIn", display_text="Open job")},
    )
    choices = {row["id"]: row for row in rows}
    selected = st.selectbox(
        "Review lead",
        list(choices),
        format_func=lambda i: (
            f"{choices[i]['company']} · {choices[i]['position']} · {choices[i]['location']}"
        ),
    )
    row = choices[selected]
    st.text(row["reason"])
    if row["cv_status"] != "read":
        st.caption("Select a readable CV in Settings to compare work skills.")
    else:
        st.caption("A title alone cannot confirm duties, years of experience or credentials.")
    st.link_button("Review on LinkedIn", row["linkedin_url"])
    close_linkedin_button(selected)
    if row["compare_url"]:
        st.text(
            f"A recently verified listing has the same employer and title · {row['compare_location']}"
        )
        if row["compare_work_skills"]:
            st.text("CV work skills on that listing · " + ", ".join(row["compare_work_skills"]))
        st.link_button("Compare with the separate listing", row["compare_url"])
    st.download_button(
        "Download leads as CSV", export_table(rows, "csv"), "linkedin-leads.csv", "text/csv"
    )


def alert_import():
    if st.button("LinkedIn alerts", icon=":material/work_outline:"):
        navigate("Opportunities", opportunity_view="LinkedIn")
    st.caption("Import an authorised email as a lead. Check availability separately.")
    file = st.file_uploader("Import a local EML", type="eml")
    if file and st.button("Import job alert"):
        st.success(request("POST", "/mail/eml", files={"file": (file.name, file.getvalue())}))


def configuration():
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


def opportunities():
    section = st.radio(
        "Opportunities view",
        [
            "All roles",
            "Daily brief",
            "Watchlist",
            "Hiring radar",
            *(["AI discovery"] if SETTINGS.environment == "local" else []),
            "Undated",
            "LinkedIn",
            *SECTORS,
            "AI platforms",
        ],
        key="opportunity_view",
        horizontal=True,
        label_visibility="collapsed",
    )
    if section == "All roles":
        vacancy_explorer()
    elif section == "Daily brief":
        brief_view(get, request)
    elif section == "Hiring radar":
        from dashboard.radar import radar_view

        radar_view(get, request)
    elif section == "AI discovery":
        insights_view(get, request, navigate, SETTINGS.timezone)
    elif section == "Watchlist":
        watch_view(get, request)
    elif section == "Undated":
        vacancy_explorer(undated=True)
    elif section == "LinkedIn":
        linkedin_alerts()
    elif section == "AI platforms":
        ai_platforms()
    else:
        sector_intelligence(SECTORS[section])


def settings_page():
    view = st.radio(
        "Settings section",
        ("General", "Profile & documents", "Job alerts", "Advanced"),
        key="settings_view",
        horizontal=True,
        label_visibility="collapsed",
    )
    if view == "Profile & documents":
        candidate_profile()
    elif view == "Job alerts":
        alert_import()
    elif view == "Advanced":
        tools = {
            "Source coverage": source_coverage,
            "Source performance": lambda: performance_view(get, request),
            "Publisher expansion": lambda: expansion_view(get, request),
            "Publisher discovery": lambda: discovery_view(get, request),
            "Source onboarding": source_onboarding,
            "Employer registry": employer_registry,
            "Collection history": collection_history,
            "Configuration": configuration,
        }
        selected = st.selectbox("Advanced tool", list(tools), key="advanced_tool")
        tools[selected]()
    else:
        st.subheader("Search preferences")
        st.write("Work location · Greece")
        st.write(f"Report timezone · {SETTINGS.timezone}")
        st.write(f"Notifications · {'On' if SETTINGS.notification_enabled else 'Off'}")
        st.caption("Edit your profile and CV under Profile & documents. Manage sources in Advanced.")


if next_page := st.session_state.pop("next_page", None):
    st.session_state["current_page"] = next_page
if st.session_state.get("current_page", "Overview") not in PAGES:
    st.session_state["current_page"] = "Overview"
with st.sidebar:
    st.html(
        '<div class="ecia-brand"><div class="ecia-logo" aria-hidden="true"><i></i><i></i><i></i></div>'
        "<div><strong>ECIA</strong><small>Career intelligence</small></div></div>"
        '<div class="ecia-nav-title">Workspace</div>'
    )
    page = st.radio(
        "Executive intelligence",
        list(PAGES),
        format_func=PAGES.__getitem__,
        label_visibility="collapsed",
        key="current_page",
    )
    if SETTINGS.environment == "local":
        st.html(
            '<div class="ecia-local"><i></i>Local workspace<small>Greece · '
            f"{escape(SETTINGS.timezone)}</small></div>"
        )
if page != "Overview":
    st.session_state.pop("shortlist-snapshot", None)
    st.session_state.pop("focus-page", None)
    st.title(page)
try:
    if page == "Overview":
        executive_overview()
    elif page == "Opportunities":
        opportunities()
    elif page == "Recruiters":
        source_onboarding(directory=True)
    elif page == "Applications":
        applications()
    else:
        settings_page()
except httpx.RequestError:
    st.error("The ECIA API is unavailable. Start the local API on port 8000.")
except yaml.YAMLError:
    st.error("The YAML could not be parsed.")
