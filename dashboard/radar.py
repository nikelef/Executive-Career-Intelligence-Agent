"""Hiring radar views. The only network action is the explicit approved-feed refresh."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st

from app.intelligence import EVENTS
from app.radar_sources import CHANNELS, SECTORS
from app.reporting import export_table
from dashboard.briefing import watch_button
from dashboard.publishers import local_time

LABELS = {
    "maritime": "Maritime",
    "aerospace": "Aerospace & defence",
    "industrial": "Industrial",
    "energy": "Energy & environment",
    "general": "Other",
}
EVENT_LABELS = {
    "project_award": "Project or funding award",
    "contract_update": "Existing contract change",
    "partnership_intent": "Memorandum of understanding",
    "executive_change": "Leadership change",
    "industrial_facility": "Industrial facility",
    "new_operations": "New operations",
}


def label(key):
    return LABELS.get(key, EVENT_LABELS.get(key, key.replace("_", " ").capitalize()))


def feed_panel(data, request):
    feeds = data["feeds"]
    with st.expander(
        f"Announcement feeds · {sum(f['operational'] for f in feeds)} of {len(feeds)} operational"
    ):
        if feeds:
            st.dataframe(
                [
                    {
                        "Publisher": f["name"],
                        "Access": "Approved" if f["allowed"] else "Unavailable",
                        "Last check": local_time(f["checked_utc"], data["timezone"]),
                        "Run": f["latest_run"],
                        "Result": "Collected"
                        if f["outcome"] == "successful_with_no_vacancies"
                        else label(f["outcome"] or "no attempt"),
                        "Read": f["items"],
                        "New signals": f["added"],
                    }
                    for f in feeds
                ],
                hide_index=True,
                width="stretch",
            )
        st.caption(
            "Refresh reads only eligible announcement feeds. New signals are counted before the Greek relevance check. Run a vacancy search from Overview to update posting counts."
        )
        refresh, check = st.columns(2)
        check.button(
            "Reload results",
            icon=":material/refresh:",
            help="Read saved results without starting another search.",
        )
        if refresh.button(
            "Refresh announcements", icon=":material/sync:", disabled=not any(f["ready"] for f in feeds)
        ):
            result = request("POST", "/radar/refresh")
            if result["run_id"]:
                st.success(
                    f"Search #{result['run_id']} covers {result['selected']} feeds. Choose Reload results to see progress."
                )
            else:
                st.info("No approved feeds are ready for a check.")


def announcement_table(rows, zone):
    st.dataframe(
        [
            {
                "Published": local_time(e["published_utc"], zone).split(" · ")[0],
                "Event": label(e["event"]),
                "Headline": e["headline"],
                "Company": e["company"] or "Unassigned",
                "Attribution": e["attribution"],
                "Publisher": e["publisher"],
                "Greece": e["market"],
                "Source": e["url"],
            }
            for e in rows
        ],
        hide_index=True,
        width="stretch",
        column_config={
            "Source": st.column_config.LinkColumn(display_text="Read"),
            "Headline": st.column_config.TextColumn(width="large"),
        },
    )


def evidence(row, zone, request):
    with st.container(border=True):
        a, b = st.columns([3, 1])
        a.text(row["company"])
        a.caption(" · ".join(f"{key} +{value}" for key, value in row["points"].items()))
        with b:
            watch_button(request, row["employer_id"], row["watched"], "radar")
        st.write(row["follow_up"])
        if row["announcements"]:
            st.markdown("**Company announcements · 30 days**")
            announcement_table(row["announcements"], zone)
        if row["listings"] or row["baseline"]:
            st.markdown("**Dated Greek vacancy evidence**")
            st.caption(
                f"{row['comparable']} of {row['recent']} current postings came from publishers also present in the previous period. "
                "Historical postings can include closed roles. Confirm availability at the original listing."
            )
            st.dataframe(
                [
                    {
                        "Period": period,
                        "Posted": local_time(p["published_utc"], zone).split(" · ")[0],
                        "Role": p["title"],
                        "Profile match": "Yes" if p["match"] else "—",
                        "Publisher": p["publisher"],
                        "Status": label(p["status"]),
                        "Verification": label(p["verification"]),
                        "Source": p["url"],
                    }
                    for period, items in (("Current", row["listings"]), ("Previous", row["baseline"]))
                    for p in items
                ],
                hide_index=True,
                width="stretch",
                column_config={"Source": st.column_config.LinkColumn(display_text="Open")},
            )


def company_view(data, request):
    a, b, c = st.columns([1.25, 1.05, 1])
    scope = a.selectbox(
        "Show employers",
        [
            "Priority sectors & relevant activity",
            "All employers",
            "Watched",
            "Rising",
            "Clusters",
            "Executive postings",
            "With announcements",
        ],
        key="radar-filter",
    )
    sector = b.selectbox("Sector", ["all", *SECTORS], format_func=label, key="radar-sector")
    query = c.text_input("Find a company", key="radar-find").casefold().strip()
    rows = [
        r
        for r in data["rows"]
        if (sector == "all" or r["sector"] == sector)
        and query in r["company"].casefold()
        and {
            "Priority sectors & relevant activity": r["focus"],
            "All employers": True,
            "Watched": r["watched"],
            "Rising": r["momentum"] == "Rising",
            "Clusters": r["momentum"] == "Cluster",
            "Executive postings": r["executive"],
            "With announcements": r["announcements"],
        }[scope]
    ]
    st.caption(
        "The default includes priority sectors, watched companies, profile matches, executive posts and linked announcements."
    )
    if not rows:
        st.info(
            "No employers meet these filters. Try All employers or check Announcements for unassigned developments."
        )
        return
    records = [
        {
            "Employer": r["company"],
            "Score": r["score"],
            "Sector": label(r["sector"]),
            "Activity": r["momentum"],
            "Current": r["recent"],
            "Previous": r["previous"],
            "Matches": r["matches"],
            "Executive": r["executive"],
            "News": len(r["announcements"]),
            "Watching": "Yes" if r["watched"] else "—",
        }
        for r in rows
    ]
    st.dataframe(
        records,
        hide_index=True,
        width="stretch",
        column_config={
            "Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100, format="%d")
        },
    )
    st.download_button(
        "Download employer priorities",
        export_table(
            [
                {
                    **item,
                    "Days": data["days"],
                    "Through UTC": data["as_of_utc"],
                    "Score breakdown": " · ".join(f"{k} +{v}" for k, v in r["points"].items()),
                    "Announcement URLs": " ".join(e["url"] for e in r["announcements"]),
                    "Current listings": " ".join(p["url"] for p in r["listings"]),
                    "Suggested action": r["follow_up"],
                }
                for item, r in zip(records, rows, strict=True)
            ],
            "csv",
        ),
        file_name="ecia-hiring-radar.csv",
        on_click="ignore",
    )
    indexed = {r["employer_id"]: r for r in rows}
    selected = st.selectbox(
        "Inspect company evidence",
        list(indexed),
        format_func=lambda i: f"{indexed[i]['company']} · {indexed[i]['score']}/100",
        key="radar-company",
    )
    evidence(indexed[selected], data["timezone"], request)


def company_picker(get, key):
    companies = {c["id"]: c for c in get("/watchlist")["companies"]}
    return st.selectbox(
        "Registry company",
        list(companies),
        format_func=lambda i: (
            f"{companies[i]['name']} · {label(companies[i]['sector'] or 'general')} · #{i}"
        ),
        index=None,
        key=key,
    )


def news_view(data, get, request):
    rows = data["announcements"]
    if not rows:
        st.info("No dated announcements with a Greek connection in the last 30 days.")
        return
    a, b = st.columns(2)
    kind = a.selectbox("Event type", ["all", *sorted({r["event"] for r in rows})], format_func=label)
    sector = b.selectbox("Announcement sector", ["all", *SECTORS], format_func=label)
    rows = [
        r
        for r in rows
        if (kind == "all" or r["event"] == kind) and (sector == "all" or r["sector"] == sector)
    ]
    if not rows:
        st.info("No matching announcements.")
        return
    st.caption(
        "Last 30 calendar days. A Greek publisher alone does not establish a Greek project location. Check the original announcement and the companies involved."
    )
    announcement_table(rows, data["timezone"])
    by_id = {r["id"]: r for r in rows}
    selected = st.selectbox(
        "Review announcement",
        list(by_id),
        format_func=lambda i: by_id[i]["headline"][:125],
        key="radar-news",
    )
    item = by_id[selected]
    st.text(item["headline"])
    st.link_button("Open original announcement", item["url"])
    st.write(item["follow_up"])
    if not data["local"]:
        return
    if item["manual"]:
        if st.checkbox("Remove this local citation", key=f"remove-note-{selected}") and st.button(
            "Confirm removal"
        ):
            request("DELETE", f"/radar/announcements/{selected}")
            st.rerun()
    elif item["attribution"] != "Publisher attribution":
        with st.form(f"radar-link-{selected}"):
            st.caption(
                "Link a company only after checking the original publication. This updates local attribution without changing the source record."
            )
            eid = company_picker(get, f"radar-review-{selected}")
            confirm = st.checkbox("I checked this employer’s connection to the announcement.")
            if st.form_submit_button("Save company link"):
                if not eid or not confirm:
                    st.warning("Choose a company and confirm its connection first.")
                else:
                    request("PUT", f"/radar/announcements/{selected}/company", json={"employer_id": eid})
                    st.rerun()
        if item["reviewed"] and st.button("Clear reviewed link"):
            request("PUT", f"/radar/announcements/{selected}/company", json={"employer_id": None})
            st.rerun()


def citation_form(data, get, request):
    st.caption(
        "Save a public headline you have reviewed. ECIA stores this citation locally without fetching the URL or granting collection permission. Do not enter private details."
    )
    today = datetime.now(ZoneInfo(data["timezone"])).date()
    with st.form("radar-citation"):
        eid = company_picker(get, "citation-company")
        channel = st.selectbox("Publication type", CHANNELS)
        headline = st.text_input("Public headline", max_chars=500)
        url = st.text_input("Public article URL", max_chars=2048)
        col1, col2, col3 = st.columns(3)
        published = col1.date_input(
            "Publication date", max_value=today, min_value=today - timedelta(days=29), value=today
        )
        sector = col2.selectbox("Company sector", SECTORS, format_func=label)
        kind = col3.selectbox("Development", list(EVENTS), format_func=label)
        confirmed = st.checkbox("I checked the publication, named company, date and Greek relevance.")
        if st.form_submit_button("Save local citation", type="primary"):
            if not all([eid, headline.strip(), url.strip(), confirmed]):
                st.warning("Complete and confirm the citation before saving.")
                return
            request(
                "POST",
                "/radar/announcements",
                json={
                    "employer_id": eid,
                    "headline": headline.strip(),
                    "url": url.strip(),
                    "published": published.isoformat(),
                    "channel": channel,
                    "sector": sector,
                    "event": kind,
                    "confirmed": True,
                },
            )
            st.session_state["radar-saved"] = True
            st.rerun()


def radar_view(get, request):
    a, b = st.columns([3, 1])
    a.subheader("Hiring radar")
    a.caption("Where to look next in Greece. A hiring signal does not confirm a job opening.")
    days = b.selectbox(
        "Posting comparison", [7, 14, 30], format_func=lambda d: f"{d} days", key="radar-days"
    )
    data = get("/radar", params={"days": days})
    zone = data["timezone"]
    rows = data["rows"]
    metrics = [
        ("Employers", len(rows)),
        ("Rising", sum(r["momentum"] == "Rising" for r in rows)),
        ("Clusters", sum(r["momentum"] == "Cluster" for r in rows)),
        ("Announcements · 30 days", len(data["announcements"])),
    ]
    for col, (name, count) in zip(st.columns(4), metrics, strict=True):
        col.metric(name, count)

    def stamp(key):
        return local_time(data[key], zone).split(" · ")[0]

    st.caption(
        f"All employers · {days} days from {stamp('from_utc')} vs. {days} days from {stamp('previous_utc')} · Through {local_time(data['as_of_utc'], zone)} · {zone}"
    )
    with st.expander("How priorities are calculated"):
        st.write(
            "The score sets a reading order. Rising means at least two more dated postings and at least 50% growth, using publishers also present in the previous period. A cluster has at least three postings but lacks comparable evidence of growth. Coverage can change between periods."
        )
        st.write(
            "Posting growth earns 30 points or a cluster earns 14. A linked announcement earns 25, reduced to 15 for possible matches or manual citations. Multiple feeds add 5. Profile matches add 15, executive postings 10, watching 10 and a priority sector 5."
        )
        st.caption(
            "Counts use published dates, including today so far. The comparison leaves out undated jobs, known reposts and email alerts. It does not change vacancy scores."
        )
    feed_panel(data, request)
    if st.session_state.pop("radar-saved", False):
        st.success("Citation saved. See Announcements to review it.")
    options = ["Companies", "Announcements"] + (["Add citation"] if data["local"] else [])
    view = st.radio("Radar view", options, horizontal=True, key="radar-view")
    if view == "Companies":
        company_view(data, request)
    elif view == "Announcements":
        news_view(data, get, request)
    else:
        citation_form(data, get, request)
