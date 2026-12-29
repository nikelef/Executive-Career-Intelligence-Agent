"""Local advisory discovery. Never register or fetch a publisher from a model response."""

import streamlit as st

from dashboard.briefing import watch_button
from dashboard.publishers import local_time


def feedback_controls(request, job_id, choice, context):
    with st.container(horizontal=True):
        for value, label in (
            ("interested", "Interested"),
            ("pass", "Pass"),
            ("clear", "Clear feedback"),
        ):
            if value == "clear" and not choice:
                continue
            if st.button(
                label,
                key=f"opinion-{context}-{job_id}-{value}",
                type="primary" if choice == value else "secondary",
                disabled=choice == value,
            ):
                request("PUT", f"/insights/feedback/{job_id}", json={"choice": value})
                st.rerun()
    st.caption(
        "Feedback guides discovery suggestions only. Your application status and score stay unchanged."
    )


def review_view(get, request, zone):
    a, b, c = st.columns([1.2, 1, 1], vertical_alignment="bottom")
    days = a.selectbox("Posting window", [7, 3, 30], format_func=lambda d: f"{d} days")
    data = get("/insights", params={"days": days})
    if not data["enabled"]:
        st.info("Enable local CV review and local discovery in the local settings to use this view.")
        return
    if b.button(
        "Review next batch", icon=":material/psychology:", disabled=data["busy"], width="stretch"
    ):
        reply = request("POST", "/insights/review", params={"days": days})
        st.info(
            "A local review is in progress."
            if reply["status"] == "busy"
            else "Review requested. Refresh to see progress."
        )
    c.button("Refresh results", icon=":material/refresh:", width="stretch")
    st.caption(
        f"{data['model']} · Up to {data['limit']} new reviews per batch. Search now uses {data['days']} days. "
        "Only current Greece-based listings outside your matches with a shared technical field are considered."
    )
    if data["busy"]:
        st.info("Local reviews are running. You can continue using ECIA.")
    if last := data["last"]:
        st.caption(
            f"Last discovery batch · {last['model']} · {local_time(last['started'], zone)} · "
            f"{last['days']} days · {last['status']} · {last['candidates']} candidates · "
            f"{last['reviewed']} reviewed · {last['suggested']} suggested · {last['failed']} invalid responses"
        )
        if last["status"] in ("interrupted", "partial", "unavailable"):
            st.warning(
                "Some reviews did not finish. Check local Ollama and retry the batch. Saved results are retained."
            )
    rows = data["rows"]
    left, middle, right = st.columns(3)
    left.metric("Outside normal matches", data["eligible"])
    middle.metric("Reviewed in this window", data["reviewed"])
    right.metric("Worth checking", len(rows))
    if not rows:
        st.info("No supported suggestions yet. Try another batch or a wider posting window.")
        return
    fields = ["All fields", *sorted({r["field"] for r in rows})]
    a, b = st.columns(2, vertical_alignment="bottom")
    field = a.selectbox("Technical field", fields)
    show = b.toggle("Include passed roles")
    rows = [
        r
        for r in rows
        if (field == fields[0] or r["field"] == field) and (show or r["choice"] != "pass")
    ]
    if not rows:
        st.info("No suggestions match these filters.")
        return
    st.dataframe(
        [
            {
                "Position": r["title"],
                "Company": r["company"],
                "Field": r["field"],
                "Evidence": "Work history" if r["group"] == "work" else "Project",
                "Posted": local_time(r["published"], zone).split(" · ")[0],
            }
            for r in rows
        ],
        hide_index=True,
        width="stretch",
    )
    row = st.selectbox(
        "Inspect a suggestion", rows, format_func=lambda r: f"{r['company']} · {r['title']} · #{r['id']}"
    )
    st.subheader(row["field"])
    if row["preferred"]:
        st.caption("Your feedback favours this field.")
    origin = "Work history" if row["group"] == "work" else "Independent project"
    st.text(f"{origin} · {row['skill']}")
    st.caption("Supporting text from the vacancy")
    st.text(row["line"])
    st.caption(
        f"{row['verification'].replace('_', ' ').capitalize()} · Check qualifications, seniority and availability."
    )
    for check in row["checks"][:3]:
        st.text(check)
    st.link_button("Open original listing", row["url"])
    feedback_controls(request, row["id"], row["choice"], "second")


def source_view(get, navigate):
    data = get("/insights/sources")
    kind = st.radio("Source type", ["Potential employers", "Current publishers"], horizontal=True)
    leads = kind == "Potential employers"
    rows = data["leads" if leads else "publishers"]
    st.caption(
        "Ordered by recent AI evidence and recorded matches. AI reviews cover the last 30 days. "
        + (
            "Employer history includes older listings. Possible duplicates are omitted. Confirm identity before adding a source."
            if leads
            else "Publisher activity uses 30 days. AI evidence is attributed to the primary publisher only."
        )
    )
    if st.toggle("Only sources with AI evidence", key=f"evidence-{leads}"):
        rows = [r for r in rows if r["examples"]]
    if not rows:
        st.info("No sources meet these conditions.")
        return
    st.dataframe(
        [
            {
                "Name": r["name"],
                "AI examples": len(r["examples"]),
                "Matches": r["matches"],
                **(
                    {"Listings": r["listings"], "Sector": r["sector"], "Found via": r["origin"]}
                    if leads
                    else {
                        "Listings": r["distinct"],
                        "Overlap %": r["overlap"],
                        "Reliability %": r["reliability"],
                    }
                ),
            }
            for r in rows
        ],
        hide_index=True,
        width="stretch",
    )
    row = st.selectbox("Inspect a source", rows, format_func=lambda r: r["name"])
    if leads:
        st.caption(f"{row['next_step']} · {row['status'].replace('_', ' ')}")
    if not row["examples"]:
        st.caption("This lead comes from listing history. No recent AI evidence is available.")
    for ex in row["examples"]:
        with st.expander(f"{ex['title']} · {ex['field']}"):
            st.caption(ex["basis"])
            st.text(ex["evidence"])
            if ex["url"]:
                st.link_button("Open original listing", ex["url"], key=f"source-role-{ex['id']}")
    target = "Publisher discovery" if leads else "Source performance"
    if st.button(f"Open {target}", icon=":material/arrow_forward:"):
        navigate("Settings", settings_view="Advanced", advanced_tool=target)


def outlook_view(get, request, zone):
    rows = get("/insights/outlook")
    st.caption(
        "Topics to monitor over the next 14 days. ECIA compares two 14-day posting windows and checks "
        "30 days of attributed announcements. These are hypotheses. No opening or hiring date is confirmed."
    )
    if not rows:
        st.info("No company has enough evidence for a specific hiring hypothesis.")
        return
    st.dataframe(
        [
            {
                "Company": r["company"],
                "Evidence": r["basis"],
                "Previous": r["previous"],
                "Recent": r["recent"],
                "Fields": ", ".join(t["name"] for t in r["topics"]),
            }
            for r in rows
        ],
        hide_index=True,
        width="stretch",
    )
    row = st.selectbox("Inspect hiring outlook", rows, format_func=lambda r: r["company"])
    for topic in row["topics"]:
        st.subheader(topic["name"])
        st.write(f"Roles to watch include {topic['roles']}.")
        st.caption(
            f"{topic['postings']} relevant postings supporting this field · {row['comparable']} company postings from comparable sources"
        )
    st.write(row["follow_up"])
    watch_button(request, row["employer_id"], row["watched"], "outlook")
    with st.expander("Posting history"):
        for job in row["listings"]:
            st.link_button(job["title"], job["url"], key=f"outlook-job-{job['id']}")
            st.caption(
                f"{local_time(job['published_utc'], zone)} · {job['publisher']} · {job.get('field', 'Other')}"
            )
    if row["announcements"]:
        with st.expander("Separate announcement evidence"):
            for item in row["announcements"]:
                st.link_button(item["headline"], item["url"], key=f"outlook-news-{item['id']}")
                st.caption(
                    f"{local_time(item['published_utc'], zone)} · {item['attribution']} · {item['market']}"
                )


def feedback_view(get, request):
    data = get("/insights/feedback")
    st.caption(
        "Mark roles in Second chance or Vacancy evidence. Interested and shortlisted applications also count "
        "unless you override them. An employer rejection never counts as a dislike."
    )
    if not data["entries"]:
        st.info(
            "Two more positive than negative decisions in the same field will highlight similar suggestions."
        )
        return
    st.dataframe(
        [
            {
                "Field": r["topic"],
                "Interested": r["positive"],
                "Passed": r["negative"],
                "Suggestion": r["suggestion"],
            }
            for r in data["trends"]
        ],
        hide_index=True,
        width="stretch",
    )
    row = st.selectbox(
        "Review feedback",
        data["entries"],
        format_func=lambda r: f"{r['title']} · {r['company']} · #{r['id']}",
    )
    if not row["explicit"]:
        st.caption(
            "This preference comes from Applications. Clearing an override restores that preference."
        )
    feedback_controls(request, row["id"], row["choice"] if row["explicit"] else None, "history")


def insights_view(get, request, navigate, zone):
    st.subheader("AI discovery")
    tab = st.radio(
        "Discovery view",
        ["Second chance", "Source leads", "Hiring outlook", "My feedback"],
        horizontal=True,
    )
    if tab == "Second chance":
        review_view(get, request, zone)
    elif tab == "Source leads":
        source_view(get, navigate)
    elif tab == "Hiring outlook":
        outlook_view(get, request, zone)
    else:
        feedback_view(get, request)
