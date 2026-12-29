"""Personal daily brief and company watchlist views."""

from collections import defaultdict
from html import escape

import streamlit as st

from app.source_websites import website_host
from app.vacancies import canonical
from dashboard.publishers import local_time


def watch_button(request, company_id, watched, context):
    label = "Stop watching" if watched else "Watch company"
    if st.button(
        label,
        key=f"watch-{context}-{company_id}",
        icon=":material/bookmark:" if watched else ":material/bookmark_add:",
    ):
        if watched:
            request("DELETE", f"/watchlist/{company_id}")
        else:
            request("POST", "/watchlist", json={"employer_ids": [company_id]})
        st.rerun()


def watch_view(get, request):
    data = get("/watchlist")
    companies = {row["id"]: row for row in data["companies"]}
    watches = [row for row in companies.values() if row["added_utc"]]
    title, action = st.columns([3, 1], vertical_alignment="center")
    title.subheader(f"Company watchlist · {len(watches)}")
    action.button(
        "Open daily brief",
        on_click=st.session_state.update,
        args=({"opportunity_view": "Daily brief"},),
        width="stretch",
    )
    st.caption(
        "Follow Greek job activity from selected employers, including roles outside your profile. "
        "Watching a company changes the order of the brief only. It grants no collection access."
    )

    def label(key):
        row = companies[key]
        return f"{row['name']} · {row['sector'] or 'Other'} · {row['matches']} matches"

    choices = [i for i in companies if not companies[i]["added_utc"]]
    recommended = [i for i in data["suggested"] if i in choices]
    if choices:
        st.markdown("**Add companies**")
        st.caption(
            "Suggestions use the most profile matches first seen in the last 30 days. Search the registry to choose any other employer."
        )
        if recommended:
            st.button(
                f"Select {len(recommended)} suggestions",
                key="suggest-watches",
                on_click=st.session_state.update,
                args=({"watch-add": recommended},),
            )
        selected = st.multiselect("Search by company name", choices, format_func=label, key="watch-add")
        if st.button("Watch selected companies", type="primary", disabled=not selected):
            request("POST", "/watchlist", json={"employer_ids": selected})
            st.rerun()
    if not watches:
        st.info("Your watchlist is empty. The daily brief will still show profile matches.")
        return
    st.markdown("**Watching**")
    st.dataframe(
        [
            {
                "Company": row["name"],
                "Sector": row["sector"],
                "Matches · 30 days": row["matches"],
                "Last match": local_time(row["latest_utc"], data["timezone"]),
                "Watching since": local_time(row["added_utc"], data["timezone"]),
            }
            for row in watches
        ],
        hide_index=True,
        width="stretch",
    )
    drop = st.selectbox(
        "Manage a watched company", [r["id"] for r in watches], format_func=label, index=None
    )
    if drop is not None:
        watch_button(request, drop, True, "manage")


def publication_list(items):
    urls = defaultdict(list)
    for item in items:
        if website_host(item.get("url") or ""):
            urls[canonical(item["url"])].append(item)
    return list(urls.values())


def publication_html(items, zone):
    lines = []
    for group in publication_list(items):
        first = group[0]
        names = " · ".join(
            dict.fromkeys("LinkedIn email lead" if r["email"] else r["publisher"] for r in group)
        )
        latest = max(str(i["last_utc"]) for i in group)
        lines.append(
            f'<li><a href="{escape(first["url"])}" target="_blank" rel="noopener noreferrer">{escape(names)}</a>'
            f" · Last seen {escape(local_time(latest, zone))}</li>"
        )
    return "<ul>" + "".join(lines) + "</ul>" if lines else ""


def card(row, zone, *, expandable=False):
    events = [s.capitalize() for s in row["events"]]
    if row["due_soon"]:
        events.insert(0, "Closing soon")
    tags = ["Watching"] if row["watched"] else []
    if not row["active"]:
        tags.append("Closed")
    if row["email"]:
        tags.append("Email lead · unverified")
    else:
        tags.append(row["verification"].replace("_", " ").capitalize())
    if not row["profile_match"]:
        tags.append("Outside profile")
    elif row["tier"]:
        tags.append(row["tier"].replace("_", " ").capitalize())
    title = escape(row["position"])
    if row.get("url") and website_host(row["url"]):
        title = f'<a href="{escape(row["url"])}" target="_blank" rel="noopener noreferrer">{title} ↗</a>'
    note = " · ".join(filter(None, [row["company"], row["location"]]))
    times = []
    if row["closing_utc"]:
        times.append("Deadline " + local_time(row["closing_utc"], zone))
    if row["changed_utc"]:
        times.append("Recorded " + local_time(row["changed_utc"], zone))
    if row["published_utc"]:
        times.append("Posted " + local_time(row["published_utc"], zone))
    if row["reposts"]:
        times.append(f"Reposts on record · {row['reposts']}")
    if row["possible_email_copy"]:
        times.append("Possible email copy · Check identity")
    count = len(publication_list(row["links"]))
    listings = ""
    if count > 1:
        if expandable:
            listings = (
                f"<details><summary>Compare {count} listings</summary>"
                f"{publication_html(row['links'], zone)}</details>"
            )
        else:
            times.append(f"{count} listing links")
    return (
        f'<article class="brief-entry"><div>{escape(" · ".join(events))}</div>'
        f"<strong>{title}</strong><p>{escape(note)}</p><span>{escape(' · '.join(tags))}</span>"
        f"<small>{escape(' · '.join(times))}</small>{listings}</article>"
    )


def mobile_brief(data, rows):
    zone = data["timezone"]
    header = escape(
        f"{local_time(data['from_utc'], zone)} to {local_time(data['as_of_utc'], zone)} · {zone}"
    )
    body = "".join(card(r, zone) + publication_html(r["links"], zone) for r in rows)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="referrer" content="no-referrer"><title>ECIA · Daily brief</title>
    <style>body{{margin:1.6rem auto;max-width:44rem;padding:0 1rem;color:#122e40;
    font:16px/1.5 system-ui;overflow-wrap:anywhere}}a{{color:#006e67}}article{{border-top:1px solid #bfd2d6;padding-top:1rem}}
    strong{{font-size:1.14rem}}p{{margin:0}}ul,small{{font-size:.85rem;color:#526879}}
    small{{display:block}}div{{font-weight:600;color:#00574e}}</style></head>
    <body><h1>ECIA · Daily brief</h1><p>{header}</p><p>{len(rows)} roles · Check each listing before relying on its status.</p>
    {body}</body></html>"""


def brief_view(get, request):
    if snapshot := st.session_state.pop("brief-read", None):
        request("PUT", "/brief/reviewed", json={"through_utc": snapshot})
        st.success("Brief marked as reviewed. Later updates will still appear.")
    title, manage = st.columns([3, 1.3], vertical_alignment="center")
    title.subheader("Daily brief")
    manage.button(
        "Company watchlist",
        icon=":material/bookmarks:",
        width="stretch",
        on_click=st.session_state.update,
        args=({"opportunity_view": "Watchlist"},),
    )
    periods = {"Since last review": "unread", "Today": "today", "Past 7 days": "week"}
    window = periods[st.radio("Period", list(periods), key="brief-period", horizontal=True)]
    data = get("/brief", params={"window": window})
    rows = data["rows"]
    zone = data["timezone"]
    st.caption(
        f"{local_time(data['from_utc'], zone)} to {local_time(data['as_of_utc'], zone)} · {zone} · "
        f"{data['watch_count']} companies watched"
    )
    if window == "unread" and not data["last_review_utc"]:
        st.caption("Your first brief covers the past 72 hours. Mark it reviewed to save your place.")
    for column, label, value in zip(
        st.columns(4),
        ["New roles", "Reposted", "Watched roles", "Closing soon"],
        [
            sum("new" in r["events"] for r in rows),
            sum("reposted" in r["events"] for r in rows),
            sum(r["watched"] for r in rows),
            sum(r["due_soon"] for r in rows),
        ],
        strict=True,
    ):
        column.metric(label, value)
    st.caption(
        "From saved Greek vacancies and eligible alerts. Deadlines within 72 hours stay visible. "
        "New means first found in this period. Reposts and extra links keep their original history."
    )
    if not rows:
        st.info("No changes or upcoming deadlines for this period.")
        return
    focus = st.radio(
        "Show",
        ["All", "Profile matches", "Watched", "Closing soon", "Multiple listings", "Reposted"],
        key="brief-filter",
        horizontal=True,
    )
    visible = [
        r
        for r in rows
        if {
            "All": True,
            "Profile matches": r["profile_match"],
            "Watched": r["watched"],
            "Closing soon": r["due_soon"],
            "Multiple listings": len(publication_list(r["links"])) > 1,
            "Reposted": "reposted" in r["events"],
        }[focus]
    ]
    if not visible:
        st.info("No roles match this filter.")
        return
    a, b = st.columns(2)
    a.download_button(
        "Download brief for mobile",
        mobile_brief(data, visible),
        file_name=f"ecia-brief-{data['date']}.html",
        mime="text/html",
        on_click="ignore",
    )
    if window == "unread" and focus == "All" and any(r["events"] for r in visible):
        b.button(
            "Mark brief reviewed",
            icon=":material/done_all:",
            on_click=st.session_state.update,
            args=({"brief-read": data["as_of_utc"]},),
        )
    st.html("".join(card(row, zone, expandable=True) for row in visible))
    by_id = {r["id"]: r for r in visible}
    selected = st.selectbox(
        "Compare listings and manage company",
        list(by_id),
        format_func=lambda key: f"{by_id[key]['company']} · {by_id[key]['position']} · #{key}",
    )
    chosen = by_id[selected]
    if chosen["links"]:
        st.html(publication_html(chosen["links"], zone))
    watch_button(request, chosen["employer_id"], chosen["watched"], "brief")
